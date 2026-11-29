# -*- coding: utf-8 -*-
"""每日日记（借鉴 dsh-mood 的「到点自写、错过补写、一天一篇」思路）。

* 一天一篇，存 ``<companion>/diary/YYYY-MM-DD.json``；
  - 正文内容按**当天的每日日程**（做了什么、去哪、穿什么）和**当天情绪**
    （情绪引擎的六维快照 / 当天情绪词）来写，第一人称、口语、简短。
* 到点自动写（默认 22:00）；**错过的天数**（没开程序那天）在下次打开时补写。
* 日记正文有幻觉过滤：出现明显不该有的词（如「作为AI」「无法」「系统」等）
  就换一句兜底，不交半成品。

对外接口
--------
``DiaryService(store, emotion)``:
  ``today_key()``                 -> 'YYYY-MM-DD'
  ``has(key)`` / ``read(key)``    -> 是否已写 / 读某天日记
  ``write(key=None, force=False)``-> 生成某天日记（写出并返回 dict）
  ``catch_up()``                  -> 补写至今缺的所有天（返回补写条数）
  ``list_all()``                  -> 全部日记（时间正序）
  ``due_time()``                  -> 'HH:MM'
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

# 出现这些词就认为日记跑偏（把 AI 身份/工具感/失败感带进来了），换兜底句
_BAD_WORDS = ("作为AI", "作为 AI", "人工智能", "语言模型", "我无法", "我不能", "系统提示",
              "根据日程", "抱歉", "作为一个", "assistant", "model")

# 一天最多补写多少天（防止很久没开机一次补一堆）
MAX_CATCH_UP_DAYS = 14


def _today_key() -> str:
    return date.today().isoformat()


def _day_from_key(key: str) -> date:
    return datetime.strptime(key, "%Y-%m-%d").date()


class DiaryService:
    def __init__(self, store, emotion=None) -> None:
        self._store = store
        self._emotion = emotion
        base = (store.root / "diary") if store is not None else Path(".")
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.debug("创建日记目录失败", exc_info=True)
        self._dir: Path = base

    # ---------------------------------------------------------------- 存取
    def _path(self, key: str) -> Path:
        return self._dir / f"{key}.json"

    def today_key(self) -> str:
        return _today_key()

    def has(self, key: str) -> bool:
        return self._path(key).is_file()

    def read(self, key: str) -> dict[str, Any] | None:
        try:
            return self._store.read_json(self._path(key), None)
        except Exception:  # noqa: BLE001
            return None

    def list_all(self) -> list[dict[str, Any]]:
        out = []
        try:
            for p in sorted(self._dir.glob("*.json")):
                try:
                    data = self._store.read_json(p, None)
                    if isinstance(data, dict) and data.get("date"):
                        out.append(data)
                except Exception:  # noqa: BLE001
                    continue
        except OSError:
            pass
        out.sort(key=lambda d: d.get("date", ""))
        return out

    def due_time(self) -> str:
        t = str(self._store.get("companion_diary_time", "22:00") or "22:00").strip()
        if not re.match(r"^\d{1,2}:\d{2}$", t):
            return "22:00"
        return t

    # ---------------------------------------------------------------- 生成
    def _day_schedule_text(self, key: str) -> str:
        """把某天日程压成几行事实，喂给模型写日记。"""
        try:
            from . import schedule as schedule_mod

            day = schedule_mod.read_day(self._store, key)
        except Exception:  # noqa: BLE001
            day = None
        if not day:
            return ""
        lines = []
        title = str(day.get("title") or "").strip()
        day_type = str((day.get("dayType") or {}).get("name") or "").strip()
        if title:
            lines.append(f"这一天：{title}" + (f"（{day_type}）" if day_type else ""))
        acts = []
        for it in day.get("items") or []:
            act = str(it.get("activity") or "").strip()
            if not act or "睡" in act:
                continue
            piece = act
            scene = str(it.get("scene") or "").strip()
            if scene:
                piece += f"（在{scene}）"
            acts.append(piece)
        if acts:
            lines.append("做了：" + "；".join(acts[:8]))
        worn = list(dict.fromkeys(str(it.get("outfit") or "").strip()
                                  for it in (day.get("items") or []) if it.get("outfit")))
        worn = [w for w in worn if w]
        if worn:
            lines.append("穿了：" + "、".join(worn[:4]))
        mood = str(day.get("mood") or "").strip()
        if mood:
            lines.append(f"那天日程的基调：{mood}")
        return "\n".join(lines)

    def _emotion_text(self) -> str:
        if self._emotion is None:
            return ""
        try:
            return self._emotion.describe()
        except Exception:  # noqa: BLE001
            return ""

    def _fallback_body(self, key: str, sched: str) -> str:
        """模型不可用时的兜底日记（不能半成品，简短但像话）。"""
        label = "平平稳稳"
        if self._emotion is not None:
            try:
                label = self._emotion.snapshot().get("label") or label
            except Exception:  # noqa: BLE001
                pass
        head = f"{key} 这一天，心情是「{label}」。"
        if sched:
            first = sched.splitlines()
            acts = next((l for l in first if l.startswith("做了：")), "")
            if acts:
                return head + acts.replace("做了：", "忙了些事：", 1)[:60] + "。今天也平平淡淡地过去了，希望你在身边的时候多一点。"
        return head + "今天没什么特别的事，安安静静的，有点想有人陪我说说话。"

    def write(self, key: str | None = None, force: bool = False) -> dict[str, Any] | None:
        key = key or _today_key()
        if self.has(key) and not force:
            return self.read(key)
        sched = self._day_schedule_text(key)
        emo = self._emotion_text()
        body = ""
        source = "llm"
        title = f"{key} 的日记"
        # 触发模型写（失败退兜底）
        try:
            from . import llm as llm_mod

            cfg = self._store.cfg
            if llm_mod.is_ready(cfg):
                persona = ""
                try:
                    from . import schedule as schedule_mod
                    persona = schedule_mod.persona_text(self._store)
                except Exception:  # noqa: BLE001
                    pass
                sys = (
                    "你在写一篇只给自己看的日记。用第一人称、口语、简短（120~200字），"
                    "不要分点、不要标题、不要「作为AI」这类话，不要编造日程里没有的大事。"
                    "基调贴合当天心情，不要用力过猛。"
                )
                user = (
                    f"今天是 {key}。\n"
                    f"【你这一天的情况】\n{sched or '（今天没有特别的安排，比较清闲）'}\n"
                    f"【你此刻的心情】{emo or '平稳'}\n"
                    "请写今天的日记："
                )
                msg = [{"role": "system", "content": sys + (f"\n{persona}" if persona else "")},
                       {"role": "user", "content": user}]
                try:
                    text = llm_mod.ask(cfg, msg, max_tokens=400, temperature=0.85, timeout=60)
                    text = " ".join(str(text or "").split())
                    if text and not any(b in text for b in _BAD_WORDS) and len(text) >= 30:
                        body = text
                    else:
                        source = "fallback"
                except Exception:  # noqa: BLE001
                    source = "fallback"
        except Exception:  # noqa: BLE001
            source = "fallback"
        if not body:
            body = self._fallback_body(key, sched)
            source = "fallback"
        rec = {
            "schema_version": SCHEMA_VERSION,
            "simulated": True,
            "date": key,
            "title": title,
            "body": body,
            "mood": (self._emotion.snapshot().get("label") if self._emotion else ""),
            "emotion": (self._emotion.snapshot() if self._emotion else {}),
            "schedule": sched,
            "source": source,
            "written_at": time.time(),
        }
        try:
            self._store.write_json(self._path(key), rec)
        except Exception:
            log.debug("写日记失败", exc_info=True)
        return rec

    # ---------------------------------------------------------------- 补写
    def catch_up(self) -> int:
        """补写：从「最后一个已写的日记日 + 1」到今天。返回补写条数。"""
        if not bool(self._store.get("companion_diary_enabled", True)):
            return 0
        existing = {d.get("date") for d in self.list_all()}
        today = _day_from_key(_today_key())
        # 找最近一篇已写的
        if existing:
            try:
                last = max(_day_from_key(k) for k in existing if k)
            except ValueError:
                last = today - timedelta(days=1)
        else:
            # 从没写过：最多补最近 MAX_CATCH_UP_DAYS 天
            last = today - timedelta(days=MAX_CATCH_UP_DAYS + 1)
        missed = []
        d = last + timedelta(days=1)
        # 只补「昨天及以前」错过的整天；今天看是否到点，由定时器负责
        while d < today:
            if d.isoformat() not in existing:
                missed.append(d)
            d += timedelta(days=1)
        # 限制一次别补太多
        missed = missed[-MAX_CATCH_UP_DAYS:]
        n = 0
        for d in missed:
            try:
                self.write(d.isoformat(), force=False)
                n += 1
            except Exception:  # noqa: BLE001
                log.debug("补写日记 %s 失败", d, exc_info=True)
        if n:
            log.info("补写了 %d 天错过的日记", n)
        return n

    def maybe_write_today(self) -> dict[str, Any] | None:
        """到点就写今天（已写则跳过）。供定时器调用。"""
        if not bool(self._store.get("companion_diary_enabled", True)):
            return None
        if self.has(_today_key()):
            return None
        return self.write(_today_key())
