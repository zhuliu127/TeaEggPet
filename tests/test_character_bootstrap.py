# -*- coding: utf-8 -*-
"""首次启动默认角色素材自举的单元测试。

不联网、不真下载：只验证纯探测逻辑、清单解析与"缺素材→走下载分支"的接线。
"""
import json
from pathlib import Path

import pytest

from pet import character_bootstrap as cb


_MIN_REGISTRY = {
    "schema": 1,
    "packs": [
        {
            "id": "shenshen",
            "name": "shenshen",
            "variant": "base",
            "version": "2.0.0",
            "canvas": [640, 360],
            "pipeline": "white-v6",
            "format": "lossless-frame-v1",
            "app_min": "4.4.0",
            "parts": [
                {
                    "name": "core",
                    "bytes": 100,
                    "unpacked_bytes": 100,
                    "sha256": "0" * 64,
                    "urls": ["https://github.com/MerZlin/dsh-pet-indesktop/releases/download/assets-v1/core.zip"],
                }
            ],
        }
    ],
}


def test_bundled_registry_exists_and_parses():
    """仓库根的 packs-index.json 能被打包并解析出 shenshen。"""
    path = cb._bundled_registry_path()
    assert path is not None and path.is_file()
    data = cb.load_registry_data()
    pack = cb._find_pack(data, "shenshen")
    assert pack is not None
    assert pack.id == "shenshen"
    assert len(pack.parts) >= 1


def test_default_character_ready_false_when_missing(tmp_path, monkeypatch):
    """角色目录指向空临时目录时，探测应返回 False（不崩溃）。"""
    monkeypatch.setattr(cb, "default_character_ready", cb.default_character_ready)
    from pet import catalog
    monkeypatch.setattr(catalog, "resolve_character_video_dir",
                        lambda cid: tmp_path / cid / "videos")
    assert cb.default_character_ready("shenshen") is False


def test_default_character_ready_true_with_webm(tmp_path, monkeypatch):
    """目录里有 webm 时探测返回 True。"""
    from pet import catalog
    vdir = tmp_path / "shenshen" / "videos"
    vdir.mkdir(parents=True)
    (vdir / "idle_1.webm").write_bytes(b"x")
    monkeypatch.setattr(catalog, "resolve_character_video_dir", lambda cid: vdir)
    assert cb.default_character_ready("shenshen") is True


def test_ensure_short_circuits_when_ready(monkeypatch):
    """已就绪时 ensure 直接返回 True，绝不触发下载。"""
    monkeypatch.setattr(cb, "default_character_ready", lambda cid: True)

    def _boom(*a, **k):
        raise AssertionError("已就绪时不应下载")

    monkeypatch.setattr(cb, "load_registry_data", _boom)
    assert cb.ensure_default_character("shenshen") is True


def test_ensure_downloads_when_missing(tmp_path, monkeypatch):
    """缺素材时：解析清单 → 逐分件 download_part/install_part → set_active。"""
    from pet import pack_download as pd
    from pet import character_pack as cp
    from pet import catalog

    ready_state = {"ready": False}
    monkeypatch.setattr(cb, "default_character_ready",
                        lambda cid: ready_state["ready"])
    monkeypatch.setattr(cb, "load_registry_data", lambda: _MIN_REGISTRY)
    monkeypatch.setattr(catalog, "user_characters_dir", lambda: tmp_path)

    calls = {"download": 0, "install": 0, "active": 0}

    def _fake_download(part, target_dir, *, progress=None, **kw):
        calls["download"] += 1
        if progress:
            progress(50, 100)
            progress(100, 100)
        p = Path(target_dir) / f"{part.name}.zip"
        p.write_bytes(b"zip")
        return p

    def _fake_install(archive, target_dir, **kw):
        calls["install"] += 1
        ready_state["ready"] = True  # 安装后"就绪"

    monkeypatch.setattr(pd, "download_part", _fake_download)
    monkeypatch.setattr(pd, "install_part", _fake_install)
    monkeypatch.setattr(cp, "set_active", lambda d: calls.__setitem__("active", 1) or True)

    progress_events = []
    ok = cb.ensure_default_character(
        "shenshen", on_progress=lambda d, t, s: progress_events.append((d, t, s)))
    assert ok is True
    assert calls["download"] == 1
    assert calls["install"] == 1
    assert calls["active"] == 1
    assert progress_events  # 至少有回调
