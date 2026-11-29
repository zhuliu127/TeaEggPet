# -*- coding: utf-8 -*-
"""情绪引擎 + 日记服务的基本行为测试（不联网、不依赖真实模型）。"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from pet.companion.diary import DiaryService
from pet.companion.emotion import BASELINE, DIMS, EmotionEngine


class _FakeCfg:
    def __init__(self) -> None:
        self.dir = None
        self._d: dict = {}

    def get(self, k, d=None):
        return self._d.get(k, d)

    def set(self, k, v):
        self._d[k] = v

    def save(self):
        pass


class _FakeStore:
    def __init__(self, tmp: Path) -> None:
        self.root = tmp / "companion"
        self.root.mkdir(parents=True, exist_ok=True)
        self.cfg = _FakeCfg()

    def get(self, k, d=None):
        return self.cfg.get(k, d)

    def set(self, k, v):
        self.cfg.set(k, v)

    def read_json(self, p, fb=None):
        try:
            return json.loads(Path(p).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return fb

    def write_json(self, p, v):
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        Path(p).write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")


def test_emotion_blank_is_baseline(tmp_path):
    eng = EmotionEngine(_FakeStore(tmp_path))
    snap = eng.snapshot()
    assert set(snap["state"]) == set(DIMS)
    assert all(abs(snap["state"][d] - BASELINE) < 1e-6 for d in DIMS)
    assert snap["simulated"] is True


def test_emotion_praise_raises_valence(tmp_path):
    eng = EmotionEngine(_FakeStore(tmp_path))
    before = eng.snapshot()["state"]["valence"]
    res = eng.ingest("你今天好可爱，喜欢你", "谢谢你呀")
    after = eng.snapshot()["state"]["valence"]
    assert after > before
    assert res["labels"]  # 识别到了情绪词


def test_emotion_reject_lowers_valence(tmp_path):
    eng = EmotionEngine(_FakeStore(tmp_path))
    before = eng.snapshot()["state"]["valence"]
    eng.ingest("你好烦，走开", "")
    assert eng.snapshot()["state"]["valence"] < before


def test_emotion_persists(tmp_path):
    store = _FakeStore(tmp_path)
    eng = EmotionEngine(store)
    eng.ingest("喜欢你，好乖", "")
    eng2 = EmotionEngine(store)  # 重新读取同一目录
    assert eng2.snapshot()["state"]["valence"] > BASELINE


def test_emotion_bump_headpat(tmp_path):
    eng = EmotionEngine(_FakeStore(tmp_path))
    before = eng.snapshot()["state"]["affinity"]
    eng.bump("headpat", 1.0)
    assert eng.snapshot()["state"]["affinity"] > before


def test_diary_write_fallback_and_file(tmp_path):
    store = _FakeStore(tmp_path)
    eng = EmotionEngine(store)
    svc = DiaryService(store, eng)
    rec = svc.write()
    assert rec["date"] == svc.today_key()
    assert rec["body"]
    assert rec["simulated"] is True
    assert svc.has(svc.today_key())
    # 文件确实落盘
    assert (store.root / "diary" / f"{svc.today_key()}.json").is_file()


def test_diary_catch_up_fills_gap(tmp_path):
    store = _FakeStore(tmp_path)
    eng = EmotionEngine(store)
    svc = DiaryService(store, eng)
    four_days_ago = (date.today() - timedelta(days=4)).isoformat()
    svc.write(four_days_ago, force=True)
    n = svc.catch_up()
    # 应补 3 天（前三天），今天留给定时器
    assert n == 3
    dates = {d["date"] for d in svc.list_all()}
    for i in range(1, 4):
        assert (date.today() - timedelta(days=i)).isoformat() in dates


def test_diary_no_duplicate_on_rewrite(tmp_path):
    store = _FakeStore(tmp_path)
    svc = DiaryService(store, EmotionEngine(store))
    svc.write()
    again = svc.write()  # 不 force，已存在 -> 直接返回旧的
    assert again is not None
    assert len(svc.list_all()) == 1


@pytest.mark.parametrize("due", ["22:00", "07:30"])
def test_diary_due_time(tmp_path, due):
    store = _FakeStore(tmp_path)
    store.set("companion_diary_time", due)
    svc = DiaryService(store, EmotionEngine(store))
    assert svc.due_time() == due
