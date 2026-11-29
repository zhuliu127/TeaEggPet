# -*- coding: utf-8 -*-
"""日记本窗口：以「日记本翻页」的形式展示她写的日记。

* 一本小本的样式：米黄纸面、装订线、页码，可拖动、置顶、点关闭销毁。
* 可以「上一页 / 下一页」翻看前后日期的日记（时间正序排）。
* 也接受「翻到今天」/跳转某一天：``show_day(key)``。
* 数据全部来自 ``DiaryService.list_all()``（一天一篇，本地 JSON）。

对外接口
--------
``DiaryBookWindow(diaries, index=None, *, on_closed=None)``
  diaries: ``list[dict]`` 日记记录（每项含 date/body/title/mood/...），时间正序。
  index:   打开时定位到第几篇（默认最后一篇 = 最近的一篇）。
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

log = logging.getLogger(__name__)

_WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

_PAPER_PATH = Path(__file__).resolve().parent / "assets" / "diary_paper.png"
_PAPER_CACHE: QPixmap | None = None


def _paper_pixmap() -> QPixmap | None:
    """整页米黄纸纹理（AI 生成，缩到卡片尺寸）；缺失返回 None 由纯色兜底。"""
    global _PAPER_CACHE
    if _PAPER_CACHE is not None:
        return _PAPER_CACHE or None
    try:
        pm = QPixmap(str(_PAPER_PATH))
        _PAPER_CACHE = pm if not pm.isNull() else QPixmap()
    except Exception:  # noqa: BLE001
        _PAPER_CACHE = QPixmap()
    return _PAPER_CACHE or None


class _PaperCard(QFrame):
    """把整页纸纹理圆角裁剪后当作背景画出来（无纹理则退成纯米黄）。"""

    _RADIUS = 16.0

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5),
                            self._RADIUS, self._RADIUS)
        painter.setClipPath(path)
        pm = _paper_pixmap()
        if pm is not None:
            painter.drawPixmap(self.rect(), pm)
        else:
            painter.fillRect(rect, QColor("#fbf6e9"))
        painter.setClipping(False)
        # 描边
        pen = painter.pen()
        pen.setColor(QColor("#e4d9be"))
        pen.setWidthF(1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.end()


def _pretty_date(key: str) -> str:
    """2026-11-29 → 2026年11月29日 周六。解析不了就原样返回。"""
    try:
        d = datetime.strptime(str(key), "%Y-%m-%d").date()
    except Exception:  # noqa: BLE001
        return str(key)
    return f"{d.year}年{d.month}月{d.day}日 {_WEEKDAYS[d.weekday()]}"


class DiaryBookWindow(QWidget):
    """日记本卡片（无边框、可拖动、置顶、可翻页）。"""

    def __init__(self, diaries: list[dict], index: int | None = None, *,
                 on_closed: Callable[[QWidget], None] | None = None,
                 width: int = 380, height: int = 460) -> None:
        super().__init__(None)
        self._on_closed = on_closed
        self._drag_from: QPoint | None = None
        self._diaries = [d for d in (diaries or []) if isinstance(d, dict)]
        if index is None:
            index = len(self._diaries) - 1
        self._index = max(0, min(index, len(self._diaries) - 1)) if self._diaries else 0

        self.setObjectName("companionDiaryBook")
        self.setWindowTitle("她的日记")
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(width, height)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        # —— 本子封面（一体的纸面卡片）——
        card = _PaperCard(self)
        card.setObjectName("companionDiaryCard")
        card.setStyleSheet(
            "QLabel#diaryBookTitle { color: #4a3b26; font-size: 16px; font-weight: 600; }"
            "QLabel#diaryBookDate { color: #8a7350; font-size: 12px; }"
            "QLabel#diaryBookMood { color: #9a7b46; font-size: 11px; }"
            "QLabel#diaryBookBadge { color: #b08a3e; font-size: 12px; font-weight: 600;"
            " background: #f3e7c9; border: 1px solid #e6d3a3; border-radius: 8px; padding: 1px 8px; }"
            "QTextEdit#diaryBookBody { background: transparent; border: none; color: #4a3b26;"
            " font-size: 13px; }"
            "QPushButton { min-height: 28px; padding: 0 12px; border: 1px solid #e0d3b2;"
            " border-radius: 8px; background: #f7efd9; color: #5a4a30; font-size: 13px; }"
            "QPushButton:hover { background: #f1e5c6; }"
            "QPushButton:disabled { color: #bcae90; background: #f4efdf; }"
            "QPushButton#diaryBookClose { background: #6b5a3a; color: #fff7e6; border-color: #6b5a3a; }"
        )
        outer.addWidget(card)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(6)

        # 顶部：标题 + 心情徽章
        top = QHBoxLayout()
        self._title = QLabel("她的日记", card)
        self._title.setObjectName("diaryBookTitle")
        top.addWidget(self._title)
        top.addStretch(1)
        self._badge = QLabel("", card)
        self._badge.setObjectName("diaryBookBadge")
        top.addWidget(self._badge)
        lay.addLayout(top)

        self._date = QLabel("", card)
        self._date.setObjectName("diaryBookDate")
        lay.addWidget(self._date)

        self._mood = QLabel("", card)
        self._mood.setObjectName("diaryBookMood")
        lay.addWidget(self._mood)

        # 一条淡淡的「装订线」
        line = QFrame(card)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color: #e6dab8;")
        lay.addWidget(line)

        # 正文（只读、可滚动、无边框）
        self._body = QTextEdit(card)
        self._body.setObjectName("diaryBookBody")
        self._body.setReadOnly(True)
        self._body.setFrameStyle(QFrame.Shape.NoFrame)
        f = QFont()
        f.setPointSize(10)
        f.setFamilies(["Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "sans-serif"])
        self._body.setFont(f)
        self._body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._body.setStyleSheet(
            "QTextEdit#diaryBookBody { background: transparent; border: none; color: #4a3b26; }"
            "QScrollBar:vertical { width: 6px; background: transparent; }"
            "QScrollBar::handle:vertical { background: #e0d3b2; border-radius: 3px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
        )
        lay.addWidget(self._body, 1)

        # 底部：翻页 + 页码 + 关闭
        bottom = QHBoxLayout()
        self._prev = QPushButton("◀ 前一页", card)
        self._prev.clicked.connect(self._go_prev)
        self._next = QPushButton("后一页 ▶", card)
        self._next.clicked.connect(self._go_next)
        bottom.addWidget(self._prev)
        bottom.addWidget(self._next)
        bottom.addStretch(1)
        self._pager = QLabel("", card)
        self._pager.setObjectName("diaryBookDate")
        bottom.addWidget(self._pager)
        close = QPushButton("关闭", card)
        close.setObjectName("diaryBookClose")
        close.clicked.connect(self.close)
        bottom.addWidget(close)
        lay.addLayout(bottom)

        self.adjustSize()
        self._render()

    # ---------------------------------------------------------------- 渲染
    def _empty_view(self) -> None:
        self._title.setText("她的日记本")
        self._date.setText("")
        self._mood.setText("")
        self._badge.setText("")
        self._body.setPlainText("还没有写日记呢～ 到晚上我写完，或者你在设置里点「写今天的日记」，这里就有啦。")
        self._pager.setText("0 / 0")
        self._prev.setEnabled(False)
        self._next.setEnabled(False)

    def _render(self) -> None:
        if not self._diaries:
            self._empty_view()
            return
        rec = self._diaries[self._index]
        key = str(rec.get("date") or "")
        title = str(rec.get("title") or "").strip() or "她的日记"
        self._title.setText(title if title.endswith("的日记") else "她的日记")
        self._date.setText(_pretty_date(key))
        mood = str(rec.get("mood") or "").strip()
        self._mood.setText(f"那天的心情：{mood}" if mood else "")
        # 「今天」徽章
        if key == date.today().isoformat():
            self._badge.setText("今天")
            self._badge.setVisible(True)
        else:
            self._badge.setVisible(False)
        body = str(rec.get("body") or "").strip() or "（这一篇还没写正文）"
        self._body.setPlainText(body)
        # 置顶正文到最上面
        self._body.moveCursor(self._body.textCursor().MoveOperation.Start)
        self._pager.setText(f"{self._index + 1} / {len(self._diaries)}")
        self._prev.setEnabled(self._index > 0)
        self._next.setEnabled(self._index < len(self._diaries) - 1)
        log.debug("日记翻到 %s（%d/%d）", key, self._index + 1, len(self._diaries))

    # ---------------------------------------------------------------- 翻页
    def _go_prev(self) -> None:
        if self._index > 0:
            self._index -= 1
            self._render()

    def _go_next(self) -> None:
        if self._index < len(self._diaries) - 1:
            self._index += 1
            self._render()

    def show_day(self, key: str) -> None:
        """翻到指定某天（找不到就保持当前页）。"""
        for i, d in enumerate(self._diaries):
            if str(d.get("date")) == str(key):
                self._index = i
                self._render()
                return
        # 找不到就按日期插到正确位置也没意义（数据本身是实时的），保持现状

    # ---------------------------------------------------------------- 交互
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_from = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_from is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_from)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._drag_from = None

    def closeEvent(self, event) -> None:  # noqa: N802
        if callable(self._on_closed):
            try:
                self._on_closed(self)
            except Exception:  # noqa: BLE001
                log.debug("日记本关闭回调失败", exc_info=True)
        super().closeEvent(event)


def place_near_anchor(window: QWidget, anchor_widget=None) -> None:
    """把窗口摆到桌宠附近（贴着它上方），并夹在屏幕内。"""
    screen = None
    if anchor_widget is not None:
        getter = getattr(anchor_widget, "screen", None)
        if callable(getter):
            try:
                screen = getter()
            except Exception:  # noqa: BLE001
                screen = None
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is None:
        return
    area = screen.availableGeometry()
    if anchor_widget is not None and hasattr(anchor_widget, "x"):
        try:
            ax = anchor_widget.x() + anchor_widget.width() // 2
            ay = anchor_widget.y()
        except Exception:  # noqa: BLE001
            ax, ay = area.center().x(), area.center().y()
    else:
        ax, ay = area.center().x(), area.center().y()
    x = max(area.left() + 8, min(ax - window.width() // 2, area.right() - window.width() - 8))
    y = max(area.top() + 8, min(ay - window.height() - 12, area.bottom() - window.height() - 8))
    window.move(x, y)
