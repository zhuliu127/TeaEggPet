# -*- coding: utf-8 -*-
"""情绪引擎（借鉴 lulu23316/dsh-mood 的六维状态机思路，适配本桌宠的 Python 侧）。

不是模型真实感受，是模拟情绪：只影响说话语气和日记基调，不影响事实、安全与权限。
所有落盘记录都带 ``simulated: True``。

设计要点
--------
* 六维状态（0~100，基线 55）：valence 愉快 / arousal 唤醒 / dominance 掌控 /
  engagement 投入 / stress 压力 / affinity 亲近。
* 事件驱动：从「用户说的话 + AI 回复」里识别情绪事件（吃醋、撒娇、心软……），
  每个事件给六维一个小增量；同一条消息里多个事件累加。
* 惯性 + 按时间戳指数衰减：越久没互动越往基线回落（stress 落得最快）。
* 情绪词：对话触发优先（13 个）；匹配不到时按数值兜底（9 个）。
* 落盘：``<companion>/emotion/state.json``（当前六维 + 最近记录），最多留 2000 条。

对外接口
--------
``EmotionEngine(store)``:
  ``snapshot()``              -> dict（六维 + label + ts）
  ``ingest(user_text, reply)``-> dict（这次识别到的事件与增量；没识别到返回空事件）
  ``decay_now()``             -> 把当前状态按 now 衰减（读前/写前调用）
  ``bump(kind, weight)``      -> 手动事件（摸摸/投喂等互动）
  ``label()`` / ``describe()``-> 情绪词 / 给日记用的一句话
"""

from __future__ import annotations

import logging
import math
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DIMS = ("valence", "arousal", "dominance", "engagement", "stress", "affinity")
BASELINE = 55.0
MAX_RECORDS = 2000

# ---- 情绪词（对话触发优先，13 个）----
# key -> (中文名, 六维增量)
DIALOGUE_MOODS: dict[str, tuple[str, dict[str, float]]] = {
    "jealous":  ("吃醋", {"valence": -6, "affinity": 4, "arousal": 6, "stress": 5}),
    "coquetry": ("撒娇", {"valence": 8, "affinity": 7, "dominance": -4, "arousal": 4}),
    "melted":   ("心软", {"valence": 8, "stress": -6, "affinity": 6, "dominance": -3}),
    "aggrieved":("委屈", {"valence": -8, "stress": 7, "affinity": 3, "engagement": -3}),
    "anxious":  ("提着心", {"stress": 9, "arousal": 5, "valence": -4}),
    "proud":    ("得意", {"valence": 8, "dominance": 6, "arousal": 3}),
    "awkward":  ("别扭", {"valence": -4, "dominance": -3, "stress": 4, "affinity": -2}),
    "serious":  ("认真", {"dominance": 4, "engagement": 6, "arousal": 2}),
    "hooked":   ("上头", {"arousal": 9, "engagement": 8, "valence": 4}),
    "curious":  ("好奇", {"engagement": 7, "arousal": 5, "valence": 3}),
    "alert":    ("警觉", {"arousal": 6, "stress": 5, "dominance": 3}),
    "content":  ("满足", {"valence": 7, "stress": -5, "engagement": 2}),
    "slacking": ("摸鱼", {"engagement": -6, "valence": 5, "stress": -4, "arousal": -3}),
}

# ---- 数值兜底情绪词（9 个，按状态选区）----
VALUE_MOODS: list[tuple[str, str, dict[str, tuple[float, float]]]] = [
    # (key, 中文名, 触发条件: 维度 -> (low, high) 任一满足即算)
    ("chatterbox", "话匣子开了", {"engagement": (72, 101), "valence": (65, 101)}),
    ("bristle",    "炸毛",       {"stress": (70, 101), "arousal": (70, 101)}),
    ("calm",       "冷静",       {"stress": (0, 35), "arousal": (0, 40)}),
    ("down",       "低落",       {"valence": (0, 33)}),
    ("focused",    "专注",       {"engagement": (72, 101), "dominance": (60, 101)}),
    ("clingy",     "黏人",       {"affinity": (75, 101)}),
    ("bubble",     "吐泡泡",     {"valence": (60, 101), "arousal": (0, 40)}),
    ("steady",     "平稳",       {}),  # 兜底到底的默认
    ("daze",       "发呆",       {"engagement": (0, 30), "arousal": (0, 35)}),
]

# ---- 事件识别词表 ----
_PRAISE_WORDS = ("乖", "好乖", "好棒", "真棒", "厉害", "喜欢你", "爱你", "想你",
                 "可爱", "好看", "好美", "谢谢", "辛苦", "抱抱", "亲亲", "摸摸",
                 "好贴心", "真好", "么么", "么么哒", "爱你哟")
_REJECT_WORDS = ("别的鱼", "别的猫", "别的人", "其他鱼", "其他人", "不喜欢你",
                 "讨厌", "走开", "别烦我", "滚", "好烦", "烦死", "无聊", "哼")
_JEALOUS_WORDS = ("别的鱼", "其他鱼", "别的猫", "别的小姐姐", "别的女孩", "前任",
                  "别的女人", "别人家的")
_SOFT_WORDS = ("辛苦了", "累不累", "早点休息", "别太累", "心疼", "好好吃饭",
               "照顾好自己", "注意身体", "别熬夜", "乖啦", "不哭", "抱抱你")
_QUESTION_WORDS = ("吗？", "吗?", "为什么", "咋", "怎么", "啥", "什么", "在哪",
                   "在干嘛", "在干什么", "是不是", "能不能", "会不会", "多少")
_EXCITE_MARKS = ("！", "!", "哇", "太棒", "好耶", "冲", "哈哈哈", "啊啊", "牛")
_SLACK_WORDS = ("摸鱼", "划水", "摆烂", "偷懒", "不想上班", "打游戏", "追剧", "躺平")


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _app_data_dir() -> Path:
    import os

    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "dsh-pet-standalone" / "companion"


class EmotionEngine:
    """六维情绪状态机。线程自由度有限：所有写入都走 ``_lock``。"""

    def __init__(self, store=None) -> None:
        import threading

        self._store = store
        self._lock = threading.RLock()
        self._dir = (store.root / "emotion") if store is not None else _app_data_dir() / "emotion"
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.debug("创建情绪目录失败", exc_info=True)
        self._state_path = self._dir / "state.json"
        self._state: dict[str, float] = self._blank()
        self._ts: float = time.time()
        self._records: list[dict[str, Any]] = []
        self._load()

    # ---------------------------------------------------------------- 持久化
    @staticmethod
    def _blank() -> dict[str, float]:
        return {d: BASELINE for d in DIMS}

    def _load(self) -> None:
        try:
            import json

            with open(self._state_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            st = data.get("state") or {}
            for d in DIMS:
                try:
                    self._state[d] = _clamp(float(st.get(d, BASELINE)))
                except (TypeError, ValueError):
                    self._state[d] = BASELINE
            self._ts = float(data.get("ts") or time.time())
            self._records = list(data.get("records") or [])[-MAX_RECORDS:]
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        try:
            import json

            payload = {
                "schema_version": SCHEMA_VERSION,
                "simulated": True,
                "ts": self._ts,
                "state": {d: round(self._state[d], 2) for d in DIMS},
                "records": self._records[-MAX_RECORDS:],
            }
            tmp = self._state_path.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            tmp.replace(self._state_path)
        except OSError:
            log.debug("保存情绪状态失败", exc_info=True)

    # ---------------------------------------------------------------- 衰减
    def _decay_half_life(self, dim: str) -> float:
        # stress 落得最快（45 分钟），其余 6 小时
        return (45 * 60.0) if dim == "stress" else (6 * 3600.0)

    def decay_now(self, now: float | None = None) -> None:
        with self._lock:
            now = now if now is not None else time.time()
            dt = max(0.0, now - self._ts)
            if dt <= 0:
                return
            for d in DIMS:
                hl = self._decay_half_life(d)
                factor = math.exp(-dt * math.log(2) / hl)
                self._state[d] = _clamp(BASELINE + (self._state[d] - BASELINE) * factor)
            self._ts = now

    # ---------------------------------------------------------------- 事件识别
    def _detect_events(self, user_text: str, reply: str) -> list[dict[str, Any]]:
        """从一轮对话里识别情绪事件。只「说人话」，不预测，不写用户原文。"""
        events: list[dict[str, Any]] = []
        u = str(user_text or "")
        r = str(reply or "")
        ul = u.lower()

        def add(key: str, weight: float = 1.0, note: str = "") -> None:
            events.append({"key": key, "weight": weight, "note": note})

        if any(w in u for w in _JEALOUS_WORDS):
            add("jealous", 1.0, "用户提到别的鱼/别人")
        if any(w in u for w in _PRAISE_WORDS):
            add("proud", 0.9, "用户夸了/表达喜欢")
            add("coquetry", 0.6, "用户宠爱")
        if any(w in u for w in _REJECT_WORDS):
            add("aggrieved", 1.0, "用户凶了/说别的话")
        if any(w in u for w in _SOFT_WORDS):
            add("melted", 0.9, "用户关心体贴")
        if any(w in u for w in _QUESTION_WORDS) or u.strip().endswith(("？", "?")):
            add("curious", 0.5, "用户在问问题")
        if any(w in u for w in _EXCITE_MARKS):
            add("hooked", 0.7, "用户很兴奋")
        if any(w in u for w in _SLACK_WORDS):
            add("slacking", 0.8, "用户在摸鱼/放松")

        # AI 回复侧：她认真答、或显得警觉/满足
        if any(w in r for w in ("认真", "严格来说", "其实", "需要提醒", "注意")):
            add("serious", 0.4, "她答得认真")
        if not events:
            # 只说了一句平淡的话：轻微 engagement 波动（不算情绪事件，doc 里说明）
            pass
        return events

    def _apply_events(self, events: list[dict[str, Any]], source: str) -> dict[str, float]:
        delta: dict[str, float] = {d: 0.0 for d in DIMS}
        labels: list[str] = []
        for ev in events:
            meta = DIALOGUE_MOODS.get(ev["key"])
            if not meta:
                continue
            _cn, dims = meta
            w = float(ev.get("weight", 1.0))
            for d, v in dims.items():
                delta[d] += v * w
            labels.append(_cn)
        if any(abs(v) > 1e-9 for v in delta.values()):
            for d in DIMS:
                self._state[d] = _clamp(self._state[d] + delta[d])
            self._records.append({
                "ts": time.time(),
                "source": source,
                "labels": labels,
                "delta": {d: round(delta[d], 2) for d in DIMS},
                "simulated": True,
            })
            if len(self._records) > MAX_RECORDS:
                self._records = self._records[-MAX_RECORDS:]
        return {d: round(delta[d], 2) for d in DIMS if abs(delta[d]) > 1e-9}

    # ---------------------------------------------------------------- 对外
    def ingest(self, user_text: str, reply: str = "") -> dict[str, Any]:
        """消化一轮对话，更新情绪。返回本次识别到的事件摘要。"""
        with self._lock:
            self.decay_now()
            events = self._detect_events(user_text, reply)
            delta = self._apply_events(events, source="chat")
            self._ts = time.time()
            if events:
                self._save()
            return {
                "events": [e["key"] for e in events],
                "labels": [DIALOGUE_MOODS[e["key"]][0] for e in events if e["key"] in DIALOGUE_MOODS],
                "delta": delta,
                "state": {d: round(self._state[d], 1) for d in DIMS},
            }

    def bump(self, kind: str, weight: float = 1.0) -> dict[str, Any]:
        """手动互动事件：headpat 摸摸 / feed 投喂 / tease 逗她。"""
        mapping = {
            "headpat": ("melted", {"valence": 5, "affinity": 6, "stress": -4}),
            "feed":    ("content", {"valence": 6, "stress": -5, "arousal": 2}),
            "tease":   ("awkward", {"arousal": 5, "valence": 3, "affinity": 2, "stress": 2}),
        }
        if kind not in mapping:
            return {}
        cn, dims = mapping[kind]
        with self._lock:
            self.decay_now()
            delta = {d: 0.0 for d in DIMS}
            for d, v in dims.items():
                delta[d] += v * weight
                self._state[d] = _clamp(self._state[d] + v * weight)
            self._records.append({
                "ts": time.time(), "source": "interact",
                "labels": [cn], "delta": {d: round(delta[d], 2) for d in DIMS},
                "simulated": True,
            })
            self._ts = time.time()
            self._save()
            return {"label": cn, "state": {d: round(self._state[d], 1) for d in DIMS}}

    def label(self) -> str:
        """当前情绪词：对话触发的最近一条优先，否则数值兜底。"""
        with self._lock:
            self.decay_now()
            # 最近 10 分钟内有对话触发情绪则用它
            now = time.time()
            for rec in reversed(self._records[-8:]):
                if rec.get("source") == "chat" and now - float(rec.get("ts", 0)) < 600:
                    labs = rec.get("labels") or []
                    if labs:
                        return labs[-1]
            st = self._state
            for _key, cn, cond in VALUE_MOODS:
                if not cond:
                    continue
                for dim, (lo, hi) in cond.items():
                    if lo <= st.get(dim, BASELINE) <= hi:
                        return cn
            return "平稳"

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self.decay_now()
            return {
                "ts": self._ts,
                "simulated": True,
                "label": self.label(),
                "state": {d: round(self._state[d], 1) for d in DIMS},
            }

    def describe(self) -> str:
        """给日记/语气注入用的一句话描述。"""
        s = self.snapshot()
        st = s["state"]
        mood = s["label"]
        bits = []
        if st["valence"] >= 65:
            bits.append("心情不错")
        elif st["valence"] <= 38:
            bits.append("有点低落")
        if st["stress"] >= 65:
            bits.append("心里有点紧")
        elif st["stress"] <= 35:
            bits.append("挺放松")
        if st["affinity"] >= 70:
            bits.append("和你很亲近")
        if st["engagement"] <= 33:
            bits.append("有点走神")
        detail = "、".join(bits) if bits else "状态平稳"
        return f"此刻心情是「{mood}」，{detail}"

    def tone_hint(self) -> str:
        """给对话语气注入用（可选）：≤3 行，只谈语气不谈事实。"""
        s = self.snapshot()
        st = s["state"]
        mood = s["label"]
        lines = [f"你此刻的心情是「{mood}」（模拟情绪，只影响语气，不影响事实判断）。"]
        if st["stress"] >= 65:
            lines.append("说话可以简短、安静一点，别太雀跃。")
        elif st["valence"] >= 70 and st["arousal"] >= 60:
            lines.append("可以活泼、带点小兴奋。")
        elif st["affinity"] >= 70:
            lines.append("可以更黏人、更软一点。")
        return "\n".join(lines[:3])
