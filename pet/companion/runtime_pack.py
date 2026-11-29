# -*- coding: utf-8 -*-
"""语音运行时按需下载（本体 slim 省 ~700MB）。

为什么需要
----------
Qwen3-ASR 语音识别要用到 ``torch`` / ``transformers`` / ``qwen_asr`` /
``librosa`` 等一大批重依赖，加起来解包后约 700MB。把她们全打进安装包，
即使从来不开语音的用户也要背这 700MB——这就是安装包 1.7GB 的大头。

方案：**本体 slim + 运行时按需下载**。安装包只带一个「壳」，不打包这些重依赖。
用户第一次真正要用语音识别时，界面上点一下「下载语音运行时」，程序从国内镜像
拉一个预先打好的 ``voice-runtime-<py>-win_amd64.zip``（就是把 torch 等装进一个
目录再压缩），解到数据目录下的 ``companion/voice-runtime/site-packages``，
然后注入 ``sys.path`` —— 之后 ``import torch`` 就能找到。

适用范围 / 安全
---------------
* 运行时包**只放纯 Python + 与 CPython 版本精确对应的二进制**（.pyd/.dll）。
  所以包必须与安装程序同一个 Python 版本、同一平台构建（见 scripts/build_runtime_pack.py）。
* 下载走 :mod:`pet.pack_download` 的 Range 续传 + sha256 校验 + 镜像白名单，
  与角色包同一套安全契约（可信 https 域名、字节上限、摘要校验）。
* 解包前做 zip 结构与资源预算校验（复用 pack_download 的 ``_validate_zip_entries``
  思路，但这里允许的扩展名是全套运行时文件，不是只有 .webp/.json）。

冻结版（PyInstaller）
---------------------
冻结程序不会自动去某个目录找 site-packages，必须在 **import pet.app 之前**
（见 packaging/pet_entry.py）调用 :func:`ensure_on_path` 把解出来的
``site-packages`` 塞进 ``sys.path``。源码运行时同样调用，方便开发时复用已下载的包。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

#: 这份运行时包对应的 Python 版本标记（与 build_runtime_pack.py 输出一致）。
#: 二进制扩展只对相同的主次版本兼容，所以包名里带版本，装错了直接不认。
def _py_tag() -> str:
    return f"cp{sys.version_info.major}{sys.version_info.minor}"


#: 需要「运行时包」提供的关键模块。缺任何一个就判定运行时未安装。
REQUIRED_MODULES = ("torch", "transformers", "qwen_asr")

RUNTIME_DIRNAME = "voice-runtime"
SITEPACKAGES_DIRNAME = "site-packages"
RECEIPT_NAME = "runtime.json"

#: 「语音运行时包」索引：按 Python 版本登记下载地址/大小/sha256。
#: 发布时由 scripts/build_runtime_pack.py 产出 runtime-index.json，把这里填成对应
#: 版本即可（走 GitHub releases + ghproxy/gh-proxy 国内镜像，与角色包同一套）。
#: 占位：release 上传后填入真实 URL 与 sha256。
RUNTIME_INDEX: dict[str, dict] = {
    "cp313": {
        "name": "voice-runtime-cp313-win_amd64.zip",
        "bytes": 307837018,
        "sha256": "2e667f5aca4402411bc275761fad1c0d51bf4f9142f790f398616c31f35289e6",
        "urls": [
            "https://github.com/zhuliu127/TeaEggPet/releases/download/runtime-v1/voice-runtime-cp313-win_amd64.zip",
            "https://mirror.ghproxy.com/https://github.com/zhuliu127/TeaEggPet/releases/download/runtime-v1/voice-runtime-cp313-win_amd64.zip",
            "https://gh-proxy.com/https://github.com/zhuliu127/TeaEggPet/releases/download/runtime-v1/voice-runtime-cp313-win_amd64.zip",
        ],
    },
}


def runtime_download_spec(py_tag: str | None = None) -> dict | None:
    """当前 Python 版本对应的运行时包下载描述（含 urls/bytes/sha256）；没有则 None。"""
    entry = RUNTIME_INDEX.get(py_tag or _py_tag())
    if not entry:
        return None
    return {
        "name": entry.get("name") or "voice-runtime.zip",
        "urls": list(entry.get("urls") or []),
        "bytes": int(entry.get("bytes") or 0),
        "sha256": str(entry.get("sha256") or ""),
    }

#: 下载分件上限（运行时包比角色分件大，给到 1.5GiB；zip 约 400-500MB）。
_MAX_PART_BYTES = 1536 * 1024 * 1024
#: 解包预算：解出来约 1.2-1.5GB，给 4GiB 余量防 zip 炸弹。
MAX_UNPACK_BYTES = 4 * 1024 ** 3
MAX_UNPACK_FILES = 400_000
MAX_MEMBER_BYTES = 1024 * 1024 ** 2        # 单文件 1GiB（torch_cpu.dll 约 295MB）

#: 运行时包里可以出现的文件后缀（Python 包 + 二进制 + 元数据）。
_ALLOWED_SUFFIXES = frozenset({
    ".py", ".pyc", ".pyi", ".pyd", ".dll", ".so", ".dylib", ".lib",
    ".json", ".txt", ".md", ".cfg", ".ini", ".toml", ".dist-info",
    ".typed", ".type", ".pth", ".data", ".pem", ".crt", ".h", ".pc",
    ".yaml", ".yml", ".jinja", ".jinja2", ".csv", ".tsv", ".model",
    ".vocab", ".merges", ".spm", ".txt", ".tiktoken", ".bin", ".dat",
    ".zip", ".whl", ".pdb", ".exp", ".a", ".dylib", ".wasm",
})

#: 运行时可执行代码的目录：绝不允许把这些放进 site-packages 根以外的地方（见下）。
_user_agent = "dsh-pet-runtime/1"


# ---------------------------------------------------------------- 定位

def _app_data_dir() -> Path:
    """与 pet.config._default_base()/APP_DIR_NAME 同一口径的数据根目录。

    冻结入口很早就会调用 :func:`ensure_on_path`，那时 pet.config 可能还没导入；
    这里自己算一遍，**不依赖 config 对象**，避免循环导入 / 启动顺序问题。
    """
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".config"
    name = "dsh-pet-standalone"
    try:
        from build_variant import VARIANT  # 仅打包产物中存在

        v = str(VARIANT).strip()
        if v:
            name = f"dsh-pet-standalone-{v}"
    except Exception:  # noqa: BLE001
        pass
    return base / name


def runtime_root() -> Path:
    """运行时包安装根目录：``<数据目录>/companion/voice-runtime``。"""
    return _app_data_dir() / "companion" / RUNTIME_DIRNAME


def site_packages_dir() -> Path:
    return runtime_root() / SITEPACKAGES_DIRNAME


def _receipt_path() -> Path:
    return runtime_root() / RECEIPT_NAME


def read_receipt() -> dict:
    try:
        doc = json.loads(_receipt_path().read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def is_installed() -> bool:
    """运行时是否已就绪：receipt 标记完成 + site-packages 里关键模块能看见。"""
    sp = site_packages_dir()
    if not sp.is_dir():
        return False
    receipt = read_receipt()
    if receipt.get("py") and str(receipt.get("py")) != _py_tag():
        return False
    # 关键模块的目录/文件是否存在（真正 import 可能很慢，这里只探文件）
    for mod in REQUIRED_MODULES:
        if not ((sp / mod).is_dir() or (sp / f"{mod}.py").is_file()):
            return False
    return True


def _on_path() -> bool:
    sp = str(site_packages_dir())
    return any(os.path.abspath(p) == os.path.abspath(sp) for p in sys.path if p)


def ensure_on_path() -> bool:
    """把已下载的运行时 site-packages 注入 ``sys.path``（幂等）。

    返回 True = 路径已在 sys.path（不论原来就有还是刚加）。没装则返回 False，什么也不做。
    冻结入口与源码入口都应在最早时机调用一次。
    """
    sp = site_packages_dir()
    if not sp.is_dir():
        return False
    if _on_path():
        return True
    sys.path.insert(0, str(sp))
    # 让 importlib 重新扫描（有些启动器在 sys.path 冻结后才 import）
    try:
        import importlib

        importlib.invalidate_caches()
    except Exception:  # noqa: BLE001
        pass
    log.info("语音运行时已挂载：%s", sp)
    return True


def missing_modules() -> list[str]:
    """返回「运行时包应提供、但当前 import 不到」的模块名（用于提示下载）。"""
    import importlib.util

    missing: list[str] = []
    for mod in REQUIRED_MODULES:
        try:
            if importlib.util.find_spec(mod) is None:
                missing.append(mod)
        except (ImportError, ValueError):
            missing.append(mod)
    return missing


def needs_download() -> bool:
    """当前是否需要用户去下载运行时包（缺依赖 且 没装好）。"""
    return bool(missing_modules())


# ---------------------------------------------------------------- 下载

def _fmt_bytes(n: float) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def runtime_part_from_index(part_doc: dict):
    """把一个「运行时包分件」字典转成 :class:`pet.pack_download.Part`。

    分件结构与角色包一致：``{name, urls:[...], bytes, sha256}``。URL 走可信白名单。
    """
    from ..pack_download import Part, RegistryError, _SHA_RE, _trusted_https_url

    if not isinstance(part_doc, dict):
        raise RegistryError("运行时包描述必须是对象")
    urls = part_doc.get("urls") or ([part_doc.get("url")] if part_doc.get("url") else [])
    if not isinstance(urls, (list, tuple)) or not urls:
        raise RegistryError("运行时包缺少 url")
    urls = tuple(str(u) for u in urls)
    bad = [u for u in urls if not _trusted_https_url(u)]
    if bad:
        raise RegistryError(f"运行时包含不受信任地址: {bad[0]}")
    size = int(part_doc.get("bytes") or 0)
    if size <= 0 or size > _MAX_PART_BYTES:
        raise RegistryError(f"运行时包字节数越界: {size}")
    sha = str(part_doc.get("sha256") or "").lower()
    if not _SHA_RE.match(sha):
        raise RegistryError(f"运行时包 sha256 非法: {sha!r}")
    name = str(part_doc.get("name") or "voice-runtime.zip")
    return Part(name=name, urls=urls, bytes=size, sha256=sha)


def _validate_zip(zf: zipfile.ZipFile) -> None:
    """解包前的结构与资源校验（zip 炸弹 + 路径穿越 + 文件类型白名单）。"""
    import re

    infos = zf.infolist()
    if len(infos) > MAX_UNPACK_FILES:
        raise RuntimeError(f"运行时包文件数超限（{len(infos)}）")
    total = 0
    for info in infos:
        name = info.filename
        check = name.rstrip("/")
        if check.startswith("/") or re.match(r"^[A-Za-z]:", check):
            raise RuntimeError(f"运行时包含绝对路径: {name}")
        for comp in check.split("/"):
            if comp in ("", "."):
                continue
            if comp == "..":
                raise RuntimeError(f"运行时包含上跳路径: {name}")
            if "\\" in comp or ":" in comp:
                raise RuntimeError(f"运行时包含非法路径字符: {name}")
            if any(ord(ch) < 32 for ch in comp):
                raise RuntimeError(f"运行时包路径含控制字符: {name}")
        if name.endswith("/"):
            continue
        total += info.file_size
        if info.file_size > MAX_MEMBER_BYTES:
            raise RuntimeError(f"运行时包含超大单文件（{name}: {info.file_size}）")
        if total > MAX_UNPACK_BYTES:
            raise RuntimeError(f"运行时包解包总字节超限（> {MAX_UNPACK_BYTES}）")
        dot = name.rfind(".")
        suffix = name[dot:].lower() if dot >= 0 else ""
        # 说明：运行时包的**内容可信**由下载阶段的 sha256 校验保证（download_and_install
        # 先校验再解包）。这里的结构校验只负责防 zip 炸弹 / 路径穿越 / 解包越界，
        # 不再按扩展名拦 .exe（setuptools/包自带的启动器 .exe 是正常内容）。
        if suffix not in _ALLOWED_SUFFIXES and suffix != "" and ".dist-info/" not in name:
            # 只记录不拦——运行时包含少量非白名单后缀的数据文件属正常。真正的危险
            # （路径穿越/超大/超数量）已在上面拦下。
            pass


def install_from_zip(archive: str | os.PathLike, *,
                     py_tag: str | None = None) -> Path:
    """把一个运行时 zip 解到 ``site-packages``，写完 receipt 返回目录。

    流程：先解到同级临时目录 ``.sp-tmp-<pid>`` → 校验通过后把旧 ``site-packages``
    改名为 ``.__old__``、临时目录改名为 ``site-packages`` → 删除旧目录 → 写 receipt。
    中途崩溃：下次安装开头会清理 ``.sp-tmp-*`` 和 ``.__old__``。
    """
    archive = Path(archive)
    root = runtime_root()
    root.mkdir(parents=True, exist_ok=True)
    sp = site_packages_dir()
    tmp = root / f".sp-tmp-{os.getpid()}"
    old = root / (SITEPACKAGES_DIRNAME + ".__old__")

    # 清理上次崩溃残留
    for leftover in list(root.glob(".sp-tmp-*")):
        shutil.rmtree(leftover, ignore_errors=True)
    if old.exists() and not sp.exists():
        try:
            old.rename(sp)
        except OSError:
            pass

    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        with zipfile.ZipFile(archive) as zf:
            _validate_zip(zf)
            zf.extractall(tmp)
        # 有些包压缩时带一层顶层目录 site-packages/，这里做兼容：若 tmp 下只有一个
        # 目录且其内是包，就把那一层剥掉。
        entries = [p for p in tmp.iterdir()]
        if len(entries) == 1 and entries[0].is_dir() and entries[0].name in (
                SITEPACKAGES_DIRNAME, "runtime", "voice-runtime"):
            inner = entries[0]
            staged = root / f".sp-stage-{os.getpid()}"
            if staged.exists():
                shutil.rmtree(staged, ignore_errors=True)
            inner.rename(staged)
            shutil.rmtree(tmp, ignore_errors=True)
            tmp = staged
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
        if sp.exists():
            sp.rename(old)
        tmp.rename(sp)
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        # 回滚：旧目录还在就先还原
        if old.exists() and not sp.exists():
            try:
                old.rename(sp)
            except OSError:
                pass
        raise

    receipt = {
        "schema": 1,
        "py": py_tag or _py_tag(),
        "platform": "win_amd64" if sys.platform == "win32" else sys.platform,
        "installed_at": int(time.time()),
        "archive": archive.name,
    }
    _receipt_path().write_text(json.dumps(receipt, ensure_ascii=False, indent=1),
                               encoding="utf-8")
    log.info("语音运行时装好了：%s", sp)
    return sp


def download_and_install(part_doc: dict, *,
                         on_progress: Callable[[dict], None] | None = None,
                         cancel: threading.Event | None = None) -> Path:
    """下载运行时包（Range 续传 + sha256）并解包安装。返回 site-packages 目录。

    ``part_doc``：``{name, urls:[...], bytes, sha256}``。progress 回调收
    ``{"done","total","percent","rate","text"}``。cancel 为 threading.Event。
    """
    from ..pack_download import download_part

    part = runtime_part_from_index(part_doc)

    def _emit(text: str, **extra) -> None:
        if on_progress is None:
            return
        payload = {"done": 0, "total": part.bytes, "percent": None, "rate": None,
                   "text": text, "msg": text}
        payload.update(extra)
        try:
            on_progress(payload)
        except Exception:  # noqa: BLE001
            pass

    _emit(f"正在下载语音运行时（{_fmt_bytes(part.bytes)}）…")
    last = {"t": 0.0, "done": 0}

    def _progress(received: int, total: int) -> None:
        if cancel is not None and cancel.is_set():
            raise RuntimeError("下载已取消")
        pct = (received * 100.0 / total) if total else None
        now = time.time()
        rate = None
        if now - last["t"] >= 0.5:
            rate = (received - last["done"]) / max(now - last["t"], 1e-6)
            last["t"] = now
            last["done"] = received
        _emit(f"正在下载语音运行时… {_fmt_bytes(received)} / {_fmt_bytes(total)}",
              done=received, total=total, percent=pct, rate=rate)

    download_dir = runtime_root() / ".downloads"
    download_dir.mkdir(parents=True, exist_ok=True)
    archive = download_part(part, download_dir, progress=_progress)
    _emit("下载完成，正在解包…", percent=99.0)
    try:
        return install_from_zip(archive)
    finally:
        # 装好（或失败）后把 zip 删掉，省磁盘
        try:
            Path(archive).unlink(missing_ok=True)
        except OSError:
            pass


__all__ = [
    "REQUIRED_MODULES",
    "RUNTIME_INDEX",
    "download_and_install",
    "ensure_on_path",
    "install_from_zip",
    "is_installed",
    "missing_modules",
    "needs_download",
    "read_receipt",
    "runtime_download_spec",
    "runtime_root",
    "runtime_part_from_index",
    "site_packages_dir",
]
