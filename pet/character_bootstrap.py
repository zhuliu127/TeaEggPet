# -*- coding: utf-8 -*-
"""首次启动时的**默认角色素材自举**。

背景：精简版（slim）安装包为了缩小体积，不再内置角色动画素材
（``assets/characters/<id>/videos`` 那 400+ MB）。角色素材改为按需下载。
但如果用户**全新安装**（本地一个角色包都没有），启动时主窗会因找不到默认
角色的 webm 而抛 ``FileNotFoundError``，并在最外层弹一个原始技术错误框
——对小白极不友好。本模块补上这块：启动前检测默认角色是否可用，不可用
就自动从官方清单下载整套分件、安装并激活，装好后再继续启动。

设计要点：
- **纯函数可单测**：:func:`default_character_ready` 只做文件系统探测。
- 下载复用 :mod:`pet.pack_download` 的分件 Range 续传 + sha256 校验。
- 清单优先读**内置** ``packs-index.json``（打包进 _internal），网络不通也能
  拿到下载地址；内置缺失再依次尝试 jsdelivr/github 镜像。
- 全程经 ``on_progress(done_bytes, total_bytes, text)`` 回调汇报，GUI 侧可
  显示进度；本模块不碰 Qt。
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

#: 官方清单候选（内置优先，其余为网络兜底，与 character_packs_page 保持一致口径）
_NET_REGISTRY_URLS = (
    "https://cdn.jsdelivr.net/gh/MerZlin/dsh-pet-indesktop@main/packs-index.json",
    "https://fastly.jsdelivr.net/gh/MerZlin/dsh-pet-indesktop@main/packs-index.json",
    "https://github.com/MerZlin/dsh-pet-indesktop/releases/download/assets-v1/packs-index.json",
)


def _bundled_registry_path() -> Path | None:
    """打包/开发树里的 ``packs-index.json``（与 ``pet`` 包同级）。"""
    for base in (Path(__file__).resolve().parent.parent,):
        candidate = base / "packs-index.json"
        if candidate.is_file():
            return candidate
    # PyInstaller onedir：数据文件可能落在 _internal 根
    try:
        import sys
        if getattr(sys, "frozen", False):
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                candidate = Path(meipass) / "packs-index.json"
                if candidate.is_file():
                    return candidate
    except Exception:  # noqa: BLE001
        pass
    return None


def load_registry_data() -> dict:
    """读取角色包清单数据：内置优先，其次网络镜像。全失败抛异常。"""
    bundled = _bundled_registry_path()
    if bundled is not None:
        try:
            return json.loads(bundled.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 坏了继续网络兜底
            logger.warning("内置 packs-index.json 解析失败，转网络兜底", exc_info=True)

    import urllib.request
    last_err: Exception | None = None
    for url in _NET_REGISTRY_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "TeaEggPet/asset-bootstrap"})
            with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            logger.warning("清单地址不可达: %s (%s)", url, exc)
    raise RuntimeError(f"无法获取角色包清单：{last_err}")


def default_character_ready(character_id: str) -> bool:
    """默认角色是否已有可用素材（不联网，只探测本地）。"""
    try:
        from . import catalog
        resolved = catalog.resolve_character_video_dir(character_id)
    except Exception:  # noqa: BLE001
        return False
    try:
        if not resolved.is_dir():
            return False
        # 目录里至少有一段 webm/gif 才算可用（空目录/占位目录不算）
        for _ in resolved.rglob("*.webm"):
            return True
        for _ in resolved.rglob("*.gif"):
            return True
        return False
    except OSError:
        return False


def _find_pack(data: dict, character_id: str):
    from . import pack_download as pd
    packs = pd.parse_registry(data)
    for pack in packs:
        if pack.id == character_id:
            return pack
    # 没有精确匹配就退回第一个（只有一个官方基础角色时足够）
    return packs[0] if packs else None


def ensure_default_character(character_id: str, *, on_progress=None, cancel=None) -> bool:
    """确保默认角色素材可用；缺失则自动下载安装并激活。成功返回 True。

    ``on_progress(done_bytes, total_bytes, text)``；``cancel()`` 返回 True 时中止。
    """
    if default_character_ready(character_id):
        return True

    from . import catalog
    from . import character_pack as cp
    from . import pack_download as pd

    try:
        data = load_registry_data()
        pack = _find_pack(data, character_id)
    except Exception as exc:  # noqa: BLE001
        logger.error("角色清单不可用：%s", exc)
        return False
    if pack is None:
        logger.error("清单里没有可用角色包")
        return False

    target_root = catalog.user_characters_dir() / pack.id
    target_root.mkdir(parents=True, exist_ok=True)
    version_dir = target_root / pack.folder_name()

    total = sum(int(p.bytes or 0) for p in pack.parts) or 1
    done = 0
    for idx, part in enumerate(pack.parts):
        if cancel is not None and cancel():
            logger.info("角色自举被取消")
            return False
        text = f"下载角色素材 {idx + 1}/{len(pack.parts)}（{part.name}）"
        if on_progress:
            on_progress(done, total, text)

        def _part_progress(got, tot, _base=done):
            if on_progress:
                on_progress(_base + int(got), total, text)

        try:
            archive = pd.download_part(part, target_root, progress=_part_progress)
            pd.install_part(archive, target_root)
            try:
                Path(archive).unlink()
            except OSError:
                pass
        except Exception as exc:  # noqa: BLE001
            logger.error("下载分件 %s 失败：%s", part.name, exc)
            return False
        done += int(part.bytes or 0)

    # 安装完成后尝试激活（写入 active.json 指针），失败也不致命：
    # resolve_character_video_dir 会退回「外部 videos」或「版本目录」发现链。
    try:
        cp.set_active(version_dir)
    except Exception:  # noqa: BLE001
        logger.warning("激活角色包失败（继续按发现链解析）", exc_info=True)

    ok = default_character_ready(character_id)
    if on_progress:
        on_progress(total, total, "角色素材已就绪" if ok else "角色素材安装后仍不可用")
    return ok
