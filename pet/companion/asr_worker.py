# -*- coding: utf-8 -*-
"""语音识别（Qwen3-ASR）的**常驻子进程工作端**。

源码态：``python -m pet.companion.asr_worker``；冻结态：``<exe> --asr-worker``
（路由登记在 ``pet/__main__.py`` 与 ``packaging/pet_entry.py``，照 ``--ocr-worker``
的先例，必须在 ``import pet.app`` 之前分流，且**不 import PySide**）。

## 为什么一定要放进独立进程（本问题的根因）

torch 在同一个进程里**只能被初始化一次**：首次 ``import torch`` 一旦失败（例如语音
运行时包刚下完、还没解压完 / DLL 半截 / 首次 import 中途抛错），之后再 ``import
torch`` 都会直接抛::

    ImportError: `torch` can only be initialized once per process, so this module
    cannot be imported again: neither via `importlib.reload(torch)`, nor by
    re-importing after a failed `import torch`.

也就是说**主进程里一次失败就永久废掉**，reload 也没用。把加载放进独立进程后，进程
死了重启一个就是全新进程、全新的 torch 初始化——彻底绕开这个限制，这也是「偶尔不能
自动加载」能靠「手动加载」按钮救回来的底层原因（按钮 = 重启工作进程 + 重载）。

## 协议（行式 JSON，逐行一问一答）

宿主 → 本进程（stdin，UTF-8，每行一个 JSON）::

    {"cmd": "ping"}
    {"cmd": "load", "model_path": "...", "device": "cpu", "compute": "int8"}
    {"cmd": "transcribe", "sr": 48000, "audio_b64": "<float32 单声道 PCM 的 base64>"}
    {"cmd": "unload"}
    {"cmd": "quit"}

本进程 → 宿主（stdout，UTF-8，每行一个 JSON）::

    {"ok": true, "cmd": "ping", "pid": 1234}
    {"ok": true, "cmd": "load", "model_path": "..."}
    {"ok": false, "cmd": "load", "error": "人话原因", "kind": "unavailable|load_failed"}
    {"ok": true, "cmd": "transcribe", "text": "识别到的文字"}
    {"ok": false, "cmd": "transcribe", "error": "..."}

stdout 只留协议那一行（经 :func:`reserve_stdout` 改道，见 ``ocr_worker``）；日志一律
走 stderr。
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import traceback

__all__ = ["main", "serve", "reserve_stdout"]

_STDERR_PREFIX = "dsh-asr-worker: "
_STARTED = time.monotonic()


def _emit(record: dict) -> None:
    """往 fd 2 写一条结构化日志（windowed 冻结包里 sys.stderr 可能为 None）。"""
    try:
        line = _STDERR_PREFIX + json.dumps(
            {"ms": int((time.monotonic() - _STARTED) * 1000), **record},
            ensure_ascii=False,
        ) + "\n"
        data = line.encode("utf-8")
        while data:
            data = data[os.write(2, data):]
    except Exception:  # noqa: BLE001
        pass


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def reserve_stdout() -> int:
    """把 stdin 的读端、真实 stdout 挪到私有 fd；fd1 改道 stderr（协议通道保持干净）。"""
    saved = os.dup(1)
    os.dup2(2, 1)
    return saved


# --------------------------------------------------------------- 引擎（进程内）
_engine = None
_engine_key = ""  # f"{model_path}|{device}"
_cuda_available = None


def _stub_nagisa_if_needed() -> None:
    """与 asr.py 一致：顶掉 nagisa，避免中文路径下崩（见 asr._stub_nagisa_if_needed）。"""
    try:
        from . import asr as _asr

        _asr._stub_nagisa_if_needed()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


def _do_load(model_path: str, device: str = "cpu", compute: str = "int8") -> dict:
    global _engine, _engine_key, _cuda_available
    device = (device or "cpu").strip().lower()
    if device != "cpu" and _cuda_available is False:
        device = "cpu"
    key = f"{model_path}|{device}"
    if _engine is not None and _engine_key == key:
        return {"ok": True, "cmd": "load", "model_path": model_path, "cached": True}

    _stub_nagisa_if_needed()
    try:
        import torch  # noqa: F401
        from qwen_asr import Qwen3ASRModel  # type: ignore
    except ModuleNotFoundError as exc:
        return {"ok": False, "cmd": "load", "kind": "unavailable",
                "error": "语音运行时还没装好（缺少 %s）。请到「设置 → 语音助手」点"
                         "「下载语音运行时」，装好后重试。" % exc}
    except Exception as exc:  # noqa: BLE001  （含 torch 二次初始化错误）
        return {"ok": False, "cmd": "load", "kind": "load_failed",
                "error": "加载 torch/qwen_asr 失败：%s" % (str(exc).strip() or type(exc).__name__)}

    # 释放旧引擎再建新的
    if _engine is not None:
        try:
            del _engine
        except Exception:  # noqa: BLE001
            pass
        _engine = None
        import gc as _gc
        _gc.collect()

    def _make(dev: str):
        import torch as _t
        if dev == "cuda":
            return Qwen3ASRModel.from_pretrained(
                model_path, dtype=_t.float16, device_map="cuda:0",
                max_inference_batch_size=8, max_new_tokens=256,
            )
        return Qwen3ASRModel.from_pretrained(
            model_path, dtype=_t.float32, device_map="cpu",
            max_inference_batch_size=8, max_new_tokens=256,
        )

    engine = None
    if device != "cpu":
        try:
            engine = _make("cuda")
            _cuda_available = True
        except Exception as exc:  # noqa: BLE001
            _cuda_available = False
            _emit({"note": "cuda 加载失败回退 cpu：%s" % exc})
            engine = None
    if engine is None:
        try:
            engine = _make("cpu")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "cmd": "load", "kind": "load_failed",
                    "error": "模型加载失败：%s" % (str(exc).strip() or type(exc).__name__)}
    _engine = engine
    _engine_key = key
    _emit({"stage": "loaded", "model_path": model_path, "device": device})
    return {"ok": True, "cmd": "load", "model_path": model_path}


def _do_transcribe(audio_b64: str, sr: int = 16000) -> dict:
    global _engine
    if _engine is None:
        return {"ok": False, "cmd": "transcribe", "kind": "not_loaded",
                "error": "识别模型还没加载"}
    try:
        import numpy as _np
        raw = base64.b64decode(audio_b64 or "")
        audio = _np.frombuffer(raw, dtype=_np.float32).reshape(-1)
        results = _engine.transcribe(audio=(audio, int(sr or 16000)), language="Chinese")
        text = ""
        if results:
            text = (getattr(results[0], "text", "") or "").strip()
        return {"ok": True, "cmd": "transcribe", "text": text}
    except Exception as exc:  # noqa: BLE001
        _emit({"stage": "transcribe-error", "err": traceback.format_exc(limit=4)})
        return {"ok": False, "cmd": "transcribe", "kind": "recognize_failed",
                "error": "识别失败：%s" % (str(exc).strip() or type(exc).__name__)}


def _handle(line: str) -> dict | None:
    """处理一行请求；返回响应 dict（quit 返回 None 表示应退出）。"""
    try:
        req = json.loads(line)
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "请求不是合法 JSON"}
    cmd = str(req.get("cmd") or "")
    if cmd == "ping":
        return {"ok": True, "cmd": "ping", "pid": os.getpid(),
                "loaded": _engine is not None}
    if cmd == "load":
        return _do_load(str(req.get("model_path") or ""),
                        str(req.get("device") or "cpu"),
                        str(req.get("compute") or "int8"))
    if cmd == "transcribe":
        return _do_transcribe(str(req.get("audio_b64") or ""), int(req.get("sr") or 16000))
    if cmd == "unload":
        return {"ok": True, "cmd": "unload"}
    if cmd == "quit":
        return None
    return {"ok": False, "error": "未知命令：%s" % cmd}


def serve(in_stream, out_fd: int) -> int:
    """主循环：逐行读请求、逐行写响应。quit / EOF 退出。"""
    for line in in_stream:
        text = line.decode("utf-8", "replace").strip() if isinstance(line, (bytes, bytearray)) else str(line).strip()
        if not text:
            continue
        resp = _handle(text)
        if resp is None:
            break
        try:
            payload = json.dumps(resp, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
            _write_all(out_fd, payload)
        except OSError:
            break
    return 0


def _stdin_stream():
    stream = getattr(sys, "stdin", None)
    buf = getattr(stream, "buffer", None)
    if buf is not None:
        return buf
    return os.fdopen(0, "rb", buffering=0, closefd=False)


def main(argv=None) -> int:
    out_fd = reserve_stdout()
    try:
        _emit({"stage": "start", "py": sys.version.split()[0]})
        return serve(_stdin_stream(), out_fd)
    except Exception as exc:  # noqa: BLE001
        _emit({"error": "asr 工作进程内部错误：%s" % exc})
        try:
            err = json.dumps({"ok": False, "error": str(exc) or type(exc).__name__},
                             ensure_ascii=False).encode("utf-8") + b"\n"
            _write_all(out_fd, err)
        except Exception:  # noqa: BLE001
            pass
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
