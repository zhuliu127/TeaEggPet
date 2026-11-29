# -*- coding: utf-8 -*-
"""语音识别的**常驻子进程客户端**：把 Qwen3-ASR 放进独立进程跑。

为什么必须独立进程（见 ``asr_worker`` 的说明）：torch 同一进程只能初始化一次，首次
``import torch`` 失败后主进程永久废掉。放到子进程后，**重启进程 = 全新 torch**，这也
让「手动加载」按钮有救：按钮 = 重启工作进程 + 重新 load。

对外接口（供 ``voice_assistant`` 用）::

    client = AsrClient()
    r = client.load(model_path, device="cpu", compute="int8")  # -> {"ok":bool,"error":...}
    r = client.transcribe(audio_float32, sr)                    # -> {"ok":bool,"text"/"error":...}
    client.alive()
    client.stop()

任何一次调用失败都会自动重启进程再重试一次（一次就好，避免死循环）。
"""

from __future__ import annotations

import base64
import json
import logging
import subprocess
import sys
import threading
import time
from typing import Any, Optional

log = logging.getLogger(__name__)

#: 内部子命令（冻结态 exe 用）。
ASR_WORKER_FLAG = "--asr-worker"
#: 源码态模块。
WORKER_MODULE = "pet.companion.asr_worker"

_LOAD_TIMEOUT = 600.0   # 首次加载 4.5GB 模型 + 可能联网，给足 10 分钟
_TRANSCRIBE_TIMEOUT = 180.0
_PING_TIMEOUT = 10.0


def worker_command() -> list[str]:
    """启动工作端的命令行（源码态 -m，冻结态本 exe 子命令）。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, ASR_WORKER_FLAG]
    return [sys.executable, "-m", WORKER_MODULE]


class AsrClient:
    """管理常驻 ASR 工作进程。线程安全（内部一把锁串行化请求）。"""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.RLock()
        self._loaded = False
        self._model_path = ""
        self._device = "cpu"
        self._compute = "int8"

    # ------------------------------------------------------------------ 进程管理
    def _spawn(self) -> subprocess.Popen:
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            worker_command(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            **kwargs,
        )
        return proc

    def _ensure_proc(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        # 旧进程若还残着，先收尸
        self._kill_proc()
        self._proc = self._spawn()
        self._loaded = False
        log.info("已启动 ASR 工作进程 pid=%s", self._proc.pid)
        return self._proc

    def _kill_proc(self) -> None:
        proc = self._proc
        self._proc = None
        self._loaded = False
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    self._send_raw(proc, {"cmd": "quit"}, timeout=2.0)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                        proc.wait(timeout=3)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass

    def stop(self) -> None:
        with self._lock:
            self._kill_proc()

    def alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    # ------------------------------------------------------------------ 收发
    def _send_raw(self, proc: subprocess.Popen, req: dict, *, timeout: float) -> dict:
        line = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
        proc.stdin.write(line)
        proc.stdin.flush()
        # 用一个线程读一行，支持超时（读阻塞时能放弃）
        result: dict = {}

        def _read() -> None:
            try:
                raw = proc.stdout.readline()
                if not raw:
                    result["_eof"] = True
                    return
                result.update(json.loads(raw.decode("utf-8", "replace")))
            except Exception as exc:  # noqa: BLE001
                result["_err"] = str(exc)

        t = threading.Thread(target=_read, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            raise TimeoutError("ASR 工作进程响应超时（%.0fs）" % timeout)
        if result.get("_eof"):
            raise RuntimeError("ASR 工作进程已退出（EOF）")
        if "_err" in result:
            raise RuntimeError("读 ASR 工作进程响应失败：%s" % result["_err"])
        return result

    def _request(self, req: dict, *, timeout: float) -> dict:
        """发一条请求；进程异常时重启并重试一次。"""
        with self._lock:
            for attempt in (1, 2):
                proc = self._ensure_proc()
                try:
                    return self._send_raw(proc, req, timeout=timeout)
                except Exception as exc:  # noqa: BLE001
                    log.warning("ASR 工作进程请求失败（第 %d 次）：%s", attempt, exc)
                    self._kill_proc()
                    if attempt == 2:
                        raise
            return {"ok": False, "error": "ASR 工作进程不可用"}

    # ------------------------------------------------------------------ 高层接口
    def load(self, model_path: str, device: str = "cpu", compute: str = "int8") -> dict:
        model_path = str(model_path or "").strip()
        self._model_path = model_path
        self._device = device
        self._compute = compute
        resp = self._request(
            {"cmd": "load", "model_path": model_path, "device": device, "compute": compute},
            timeout=_LOAD_TIMEOUT,
        )
        self._loaded = bool(resp.get("ok"))
        return resp

    def transcribe(self, audio, sr: int) -> dict:
        import numpy as _np

        arr = _np.asarray(audio, dtype=_np.float32).reshape(-1)
        b64 = base64.b64encode(arr.tobytes()).decode("ascii")
        resp = self._request(
            {"cmd": "transcribe", "audio_b64": b64, "sr": int(sr)},
            timeout=_TRANSCRIBE_TIMEOUT,
        )
        # 若报「模型还没加载」，自动补一次 load 再试
        if not resp.get("ok") and resp.get("kind") == "not_loaded" and self._model_path:
            self.load(self._model_path, self._device, self._compute)
            resp = self._request(
                {"cmd": "transcribe", "audio_b64": b64, "sr": int(sr)},
                timeout=_TRANSCRIBE_TIMEOUT,
            )
        return resp

    def ping(self) -> dict:
        try:
            return self._request({"cmd": "ping"}, timeout=_PING_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}


__all__ = ["AsrClient", "ASR_WORKER_FLAG", "WORKER_MODULE", "worker_command"]
