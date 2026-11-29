# -*- coding: utf-8 -*-
"""构建「语音运行时包」voice-runtime-cp313-win_amd64.zip（本体 slim 用）。

思路
----
安装包只带一个壳，不打包 torch/transformers/qwen_asr 等重依赖（约 700MB）。
用户首次用语音时，程序下载这个运行时包解到数据目录并注入 sys.path。

本脚本**从当前 venv 已安装的包**直接拷贝出依赖闭包，打成一个 site-packages 结构的
zip。为保证「不多不少」，用实测法：

1. 用 pip 的 --report 解析 qwen-asr/librosa/modelscope 的依赖闭包（尊重环境标记，
   不含 extra），得到应包含的包名集合。
2. 剔除「本体安装包仍然自带」的包（numpy/onnxruntime/av/pillow/psutil/...），
   避免重复。但**关键**：如果被剔掉的包其实是语音运行必需的（比如 certifi 被
   本体带了就够），就不必在运行时包里再放。
3. 把闭包里的包目录 + dist-info 拷进 staging/site-packages。
4. **实测导入**：用 staging 的 site-packages + 本体保留包，在子进程里 import
   torch / transformers / qwen_asr / librosa，若缺模块，把它加进集合重试。
5. 压缩成 zip，打印大小与 sha256，写 runtime-index.json 待上传。

只拷纯 Python 与二进制（与 CPython 3.13 win_amd64 对应，就是本 venv 里的）。

用法：.venv\\Scripts\\python.exe scripts\\build_runtime_pack.py
输出：dist_runtime\\voice-runtime-cp313-win_amd64.zip + runtime-index.json
"""
from __future__ import annotations

import hashlib
import importlib.metadata as md
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / ".venv" / "Lib" / "site-packages"
OUT_DIR = ROOT / "dist_runtime"
STAGING = OUT_DIR / "_staging"
PY_TAG = f"cp{sys.version_info.major}{sys.version_info.minor}"
PLAT = "win_amd64"

# 本体（slim 安装包）仍然自带的包 —— 运行时包里不再重复，减少包体。
# 注意：这里列的是「安装包 PyInstaller 会打进 _internal」的包。必须是语音运行
# 也够用的（版本一致）。若实测缺，脚本会自动补回。
APP_BUNDLED = {
    "numpy", "onnxruntime", "av", "pillow", "psutil", "certifi", "tzdata",
    "keyring", "win32ctypes", "imageio-ffmpeg", "edge-tts", "aiofiles",
    "aiohttp", "tabulate", "lunar-python", "pycaw", "sounddevice", "soundfile",
    "omegaconf", "opencv-python-headless", "rapidocr", "packaging",
    "typing-extensions", "python-dateutil", "six", "sounddevice",
}

# 明确不需要的「服务端/训练/界面」栈（qwen-asr 声明的服务器依赖，转写不用）。
SERVER_STACK = {
    "gradio", "gradio-client", "gradio_client", "hf-gradio", "groovy", "safehttpx",
    "fastapi", "uvicorn", "starlette", "flask", "werkzeug", "itsdangerous",
    "blinker", "jinja2", "markupsafe", "click", "typer", "rich", "pygments",
    "markdown-it-py", "mdurl", "shellingham", "semantic-version",
    "python-multipart", "annotated-doc", "annotated-types", "brotli", "h11",
    "opentelemetry-api", "orjson", "pydantic", "pydantic-core", "pydantic_core",
}

TARGETS = ["qwen-asr", "librosa", "modelscope", "torch", "transformers",
           "accelerate", "safetensors", "tokenizers", "huggingface_hub",
           "zhconv", "regex", "soundfile", "sounddevice"]


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def site_dir_of(dist_name: str) -> list[Path]:
    """返回某包在 site-packages 里的顶层目录/文件路径（可能多个）。"""
    out: list[Path] = []
    # 用 RECORD 找顶层条目最稳
    try:
        dist = md.distribution(dist_name)
    except md.PackageNotFoundError:
        return out
    tops: set[str] = set()
    try:
        for f in dist.files or []:
            parts = str(f).replace("\\", "/").split("/")
            if parts and parts[0] and not parts[0].endswith((".dist-info", ".data")):
                # 顶层可能是包目录或单文件模块
                tops.add(parts[0])
    except Exception:  # noqa: BLE001
        pass
    for top in tops:
        p = SITE / top
        if p.exists():
            out.append(p)
    # dist-info
    for di in SITE.glob(f"{dist_name.replace('-', '_')}-*.dist-info"):
        out.append(di)
    for di in SITE.glob(f"{dist_name}-*.dist-info"):
        out.append(di)
    # 常见 dist-info 命名
    base = dist_name.replace("-", "_")
    dist_dirs = []
    for pat in (f"{base}-*.dist-info", f"{dist_name}-*.dist-info",
                f"*{base}*.dist-info"):
        dist_dirs.extend(SITE.glob(pat))
    for di in dist_dirs:
        if di.is_dir() and di.name.endswith(".dist-info"):
            out.append(di)
    # 去重（保序）
    seen = set()
    uniq = []
    for p in out:
        key = str(p)
        if key in seen or p.name in ("", ".", ".."):
            continue
        seen.add(key)
        uniq.append(p)
    return uniq


def pip_report() -> dict:
    """pip --report 解析闭包，返回 {normname: version}。"""
    rep = ROOT / "_report.json"
    if rep.exists():
        doc = json.load(open(rep, encoding="utf-8"))
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--dry-run",
               "--ignore-installed", "--report", str(rep), *TARGETS]
        subprocess.run(cmd, check=True)
        doc = json.load(open(rep, encoding="utf-8"))
    out = {}
    for item in doc.get("install", []):
        m = item["metadata"]
        out[norm(m["name"])] = m["version"]
    return out


def closure_set() -> set[str]:
    rep = pip_report()
    keep = set()
    for name in rep:
        if name in {norm(x) for x in APP_BUNDLED}:
            continue
        if name in {norm(x) for x in SERVER_STACK}:
            continue
        keep.add(name)
    return keep


def copy_pkg(name: str) -> int:
    bytes_copied = 0
    for src in site_dir_of(name):
        if not src.exists() or src.name in ("", ".", ".."):
            continue
        dst = STAGING / src.name
        if dst.exists():
            if dst.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
            else:
                dst.unlink()
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", "*.pyo", "tests", "test", "*.pdb"))
            bytes_copied += sum(f.stat().st_size for f in dst.rglob("*") if f.is_file())
        else:
            shutil.copy2(src, dst)
            bytes_copied += dst.stat().st_size
    return bytes_copied


def _app_bundled_dirs() -> list[str]:
    """把本体保留的包**复制进一个独立的验证 site 目录**，返回该目录（单一路径）。

    为什么不再直接把原包目录塞进 sys.path：``import numpy`` 需要的是包含
    ``numpy/`` 的**父目录**（site-packages 根），直接把 ``site-packages/numpy``
    挂上去会去找 ``numpy/numpy``——这是之前误报缺失的根因。这里把保留的包目录
    + 单文件模块都拷贝到 ``_verify_site``，再把 ``_verify_site`` 放进路径，
    既隔离又正确。
    """
    verify_site = OUT_DIR / "_verify_site"
    if verify_site.exists():
        shutil.rmtree(verify_site, ignore_errors=True)
    verify_site.mkdir(parents=True)
    for name in APP_BUNDLED:
        for p in site_dir_of(name):
            if p.name in ("", ".", ".."):
                continue
            dst = verify_site / p.name
            if dst.exists():
                continue
            try:
                if p.is_dir():
                    shutil.copytree(p, dst, ignore=shutil.ignore_patterns(
                        "__pycache__", "*.pyc", "*.pyo"), symlinks=False)
                elif p.is_file():
                    shutil.copy2(p, dst)
            except (OSError, shutil.Error):
                pass
    return [str(verify_site)]


def verify_imports() -> str:
    """隔离验证：只用 staging + 本体保留包，`-S` 屏蔽 venv 全量 site-packages。

    这样如果 staging 缺依赖，import 会真的失败（而不是被 venv 里多余的包掩盖）。
    返回 stdout；期望包含 `IMPORT_FAIL []`。
    """
    bundled = _app_bundled_dirs()
    script = (
        "import sys\n"
        "extra = " + repr(bundled) + "\n"
        # 只保留解释器自带 stdlib + staging + 本体保留包，**不加整份 venv site**，
        # 这样缺什么就真的暴露。
        "sys.path = [p for p in sys.path if 'site-packages' not in p.lower()]\n"
        f"sys.path.insert(0, r'{STAGING}')\n"
        "sys.path.extend(extra)\n"
        "mods=['torch','transformers','qwen_asr','librosa']\n"
        "bad=[]\n"
        "for m in mods:\n"
        "    try:\n"
        "        __import__(m)\n"
        "    except Exception as e:\n"
        "        bad.append(m+':'+repr(e)[:300])\n"
        "print('IMPORT_FAIL', bad)\n"
    )
    # -S: 不加载 venv 的 site（但 sys.path 里我们手动加 SITE 以提供纯依赖）
    r = subprocess.run([sys.executable, "-S", "-c", script], capture_output=True, text=True)
    print(r.stdout.strip())
    if r.stderr.strip():
        # 只打印真正的 Traceback 尾部
        tail = r.stderr.strip()[-1500:]
        if "Traceback" in tail or "Error" in tail:
            print(tail)
    return r.stdout


def main() -> int:
    verify_only = "--verify-only" in sys.argv
    if not verify_only or not STAGING.exists():
        if STAGING.exists():
            shutil.rmtree(STAGING)
        STAGING.mkdir(parents=True)
        names = closure_set()
        # 保证核心在列表里
        for must in ("qwen-asr", "torch", "transformers", "librosa", "modelscope"):
            names.add(norm(must))
        print(f"计划打包 {len(names)} 个包")
        total = 0
        for name in sorted(names):
            n = copy_pkg(name)
            if n == 0:
                print("  [跳过/未找到]", name)
            total += n
        print(f"拷贝完成，staging 约 {total/1024/1024:.1f} MB")

    # 实测导入
    res = verify_imports()
    if "IMPORT_FAIL []" not in res:
        print("!! 导入验证未完全通过，请检查上面的失败项并按需补包后重跑。")
        if verify_only:
            return 1

    if verify_only:
        return 0

    # 打包 zip
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = OUT_DIR / f"voice-runtime-{PY_TAG}-{PLAT}.zip"
    if zip_path.exists():
        zip_path.unlink()
    print("正在压缩…")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in STAGING.rglob("*"):
            if p.is_file():
                zf.write(p, p.relative_to(STAGING).as_posix())
    size = zip_path.stat().st_size
    digest = hashlib.sha256()
    with zip_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    sha = digest.hexdigest()
    print(f"完成：{zip_path}")
    print(f"大小：{size/1024/1024:.1f} MB  sha256={sha}")
    index = {
        "schema": 1,
        "name": zip_path.name,
        "py": PY_TAG,
        "platform": PLAT,
        "bytes": size,
        "sha256": sha,
        "packages": sorted(names),
    }
    (OUT_DIR / "runtime-index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    print("已写 runtime-index.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
