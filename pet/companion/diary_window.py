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

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QParallelAnimationGroup,
    QPropertyAnimation,
    QRectF,
    Qt,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
    QRegion,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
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

_ASSETS = Path(__file__).resolve().parent / "assets"
_PAPER_PATH = _ASSETS / "diary_paper.png"
_STICKER_DIR = _ASSETS / "stickers"
_PAPER_CACHE: QPixmap | None = None
_STICKER_CACHE: dict[str, QPixmap | None] = {}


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


def _sticker(name: str) -> QPixmap | None:
    """加载一张透明贴纸（带缓存）；缺失返回 None。"""
    if name in _STICKER_CACHE:
        return _STICKER_CACHE[name]
    pm: QPixmap | None = None
    try:
        p = _STICKER_DIR / f"{name}_t.png"
        cand = QPixmap(str(p)) if p.exists() else QPixmap()
        pm = cand if not cand.isNull() else None
    except Exception:  # noqa: BLE001
        pm = None
    _STICKER_CACHE[name] = pm
    return pm


class _PaperCard(QFrame):
    """把整页纸纹理圆角裁剪后当作背景画出来（无纹理则退成纯米黄），
    并在纸面上点缀几张 AI 生成的贴纸（鲸鱼 logo、蓝色大肥鱼、气泡小物）。"""

    _RADIUS = 16.0

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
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
        # —— 纸面上的装饰贴纸 ——
        self._paint_stickers(painter, rect)
        painter.setClipping(False)
        # 描边
        pen = painter.pen()
        pen.setColor(QColor("#e4d9be"))
        pen.setWidthF(1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.end()

    def _paint_stickers(self, painter: QPainter, rect: QRectF) -> None:
        w, h = rect.width(), rect.height()
        painter.save()

        def draw(name, cx, cy, box, opacity):
            pix = _sticker(name)
            if pix is None:
                return
            painter.setOpacity(opacity)
            pw, ph = pix.width(), pix.height()
            scale = min(box / pw, box / ph) if pw and ph else 0
            tw, th = int(pw * scale), int(ph * scale)
            if tw <= 0 or th <= 0:
                painter.setOpacity(1.0)
                return
            pm2 = pix.scaled(tw, th, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(int(cx - tw / 2), int(cy - th / 2), pm2)
            painter.setOpacity(1.0)

        # 右上角：鲸鱼 logo（贴着纸边）
        draw("whale_logo", w - 42, 54, 84, 0.92)
        # 右下角：气泡小物集合，淡淡的
        draw("bubble_deco", w - 50, h - 96, 84, 0.5)
        painter.restore()


class _StickerOverlay(QWidget):
    """覆盖在纸面内容之上、只画贴纸的透明层（不吃鼠标事件）。

    内容控件（标题/正文/按钮）会盖住纸面 paintEvent 里的像素，所以把
    「浮在最上层」的那两张贴纸放到这个透明覆盖层里画。
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()
        painter.save()

        def draw(name, cx, cy, box, opacity):
            pix = _sticker(name)
            if pix is None:
                return
            painter.setOpacity(opacity)
            pw, ph = pix.width(), pix.height()
            scale = min(box / pw, box / ph) if pw and ph else 0
            tw, th = int(pw * scale), int(ph * scale)
            if tw <= 0 or th <= 0:
                painter.setOpacity(1.0)
                return
            pm2 = pix.scaled(tw, th, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(int(cx - tw / 2), int(cy - th / 2), pm2)
            painter.setOpacity(1.0)

        # 左下角：蓝色大肥鱼娘，浮在纸面上（正文是透明底，透出来）
        draw("fish_girl", 58, h - 104, 104, 0.98)
        painter.restore()
        painter.end()


class _FlipHost(QWidget):
    """翻页用的圆角剪裁容器（透明、不吃鼠标事件）。

    关键点：给**容器自己** ``setMask`` 成圆角后，Qt 会把它的**所有子控件**
    （两层整页快照）也一并按这个圆角剪裁。快照层在容器内左右滑动时，无论滑到
    哪一帧，超出圆角的部分都会被裁掉 —— 这样翻页全程四角都稳稳是圆的，不会
    因为子控件滑到边缘而露出直角。

    容器本身不画任何东西，只负责「剪成圆角」。
    """

    def __init__(self, parent: QWidget, radius: float = 16.0) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._radius = radius

    def _rounded_region(self) -> QRegion:
        r = self._radius
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), r, r)
        return QRegion(path.toFillPolygon().toPolygon())

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        # 自身的圆角遮罩会连带裁剪所有子控件（两层快照），四角永远圆
        self.setMask(self._rounded_region())


class _FlipLayer(QWidget):
    """翻页用的一层整页快照（透明、不吃鼠标事件）。

    自己 ``paintEvent`` 把快照按**控件 rect 1:1 铺满**画出来，不依赖
    ``QLabel.setScaledContents``。这样无论快照位图的 dpr / 尺寸如何，它在翻页
    位移过程中始终 1:1 落在自己的几何范围内，绝不会「一翻页整页先缩小」。
    圆角由父级 ``_FlipHost`` 的遮罩统一裁剪，这里只管把整页画好。
    """

    def __init__(self, parent: QWidget, radius: float = 16.0) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pix: QPixmap | None = None
        self._radius = radius

    def set_snapshot(self, pix: QPixmap | None) -> None:
        self._pix = pix
        self.update()

    def clear_snapshot(self) -> None:
        self._pix = None
        self.update()

    def paintEvent(self, event):  # noqa: N802
        if self._pix is None or self._pix.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # 位图逻辑尺寸 == 控件逻辑尺寸，1:1 铺满；圆角交给父级 _FlipHost 遮罩裁剪
        painter.drawPixmap(self.rect(), self._pix)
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

        # —— 浮在最上层的贴纸覆盖层（蓝色大肥鱼娘）——
        self._sticker_overlay = _StickerOverlay(card)
        self._sticker_overlay.setGeometry(card.rect())
        self._sticker_overlay.raise_()

        # —— 翻页动效：一个圆角剪裁容器，内放两层整页快照（旧页滑出 + 新页滑入）——
        # 容器自己 setMask 成圆角，会把内部两层快照一起裁成圆角，翻页全程四角圆。
        self._flip_host = _FlipHost(card, _PaperCard._RADIUS)
        self._flip_host.setGeometry(0, 0, width, height)
        self._flip_host.hide()
        self._flip_layer = _FlipLayer(self._flip_host, _PaperCard._RADIUS)
        self._flip_layer.setGeometry(0, 0, width, height)
        self._flip_layer.hide()
        self._flip_layer_in = _FlipLayer(self._flip_host, _PaperCard._RADIUS)
        self._flip_layer_in.setGeometry(0, 0, width, height)
        self._flip_layer_in.hide()
        self._flip_anim: QParallelAnimationGroup | None = None

        self.adjustSize()
        self._render()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        try:
            card = self._sticker_overlay.parentWidget()
            if card is not None:
                self._sticker_overlay.setGeometry(card.rect())
                self._sticker_overlay.raise_()
        except Exception:  # noqa: BLE001
            pass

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
            self._turn(self._index - 1, direction=-1)

    def _go_next(self) -> None:
        if self._index < len(self._diaries) - 1:
            self._turn(self._index + 1, direction=1)

    def _grab_rounded(self, card: QWidget, radius: float) -> QPixmap:
        """给卡片拍一张整页快照，并把四角裁成圆角（与纸面圆角一致）。

        直接 ``card.grab()`` 得到的是矩形位图，翻页时四角会露出 90°。

        关键：输出的位图统一把 ``devicePixelRatio`` 归一为 **1.0**（逻辑像素尺寸）。
        Qt 在 HiDPI 下 ``grab()`` 会得到设备像素位图并带 dpr>1，如果把它塞进靠
        ``setScaledContents`` 拉伸的 QLabel，dpr 与控件尺寸会互相打架，快照会被
        「缩小」到角落里 —— 这正是翻页一开始整页突然变小的原因。这里把位图直接
        画成逻辑尺寸、dpr=1，之后无论怎么移动/绘制都是 1:1，不会再缩放。
        """
        src = card.grab()
        if src.isNull():
            return src
        dpr = src.devicePixelRatio() or 1.0
        lw = max(1, int(round(card.width())))    # 逻辑宽
        lh = max(1, int(round(card.height())))   # 逻辑高
        out = QPixmap(lw, lh)
        out.fill(Qt.GlobalColor.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        path = QPainterPath()
        r = radius
        path.addRoundedRect(QRectF(0, 0, lw, lh), r, r)
        painter.setClipPath(path, Qt.ClipOperation.ReplaceClip)
        # 把设备像素位图缩放到逻辑尺寸画上去（不同 dpr 下都得到同样的整页）
        painter.drawPixmap(0, 0, lw, lh, src)
        painter.end()
        out.setDevicePixelRatio(1.0)
        return out

    def _turn(self, new_index: int, *, direction: int) -> None:
        """翻到 new_index；整页像电子书那样横向滑动切换。

        direction: -1 = 往前翻(旧页向右滑出、新页从左滑入)，+1 = 往后翻(反向)。
        把「旧页整页快照」和「新页整页快照」各自放进一层，同时做位移动画，
        所以看起来是**整页在翻**，而不是只有文字在动。
        """
        if new_index == self._index:
            return
        # 抓旧页前先确保快照层/容器是隐藏的（避免把上一次的残影截进去）
        self._flip_layer.hide()
        self._flip_layer_in.hide()
        self._flip_host.hide()
        card = self._sticker_overlay.parentWidget()  # 真正的纸面卡片
        if card is None:
            self._index = new_index
            self._render()
            return
        # 1) 截旧页整页（圆角裁剪，翻页时四角也是圆的）
        old_pix = self._grab_rounded(card, _PaperCard._RADIUS)
        # 2) 渲染新页并截新页整页
        self._index = new_index
        self._render()
        card = self._sticker_overlay.parentWidget()  # 重新取（render 不会重建 card）
        new_pix = (
            self._grab_rounded(card, _PaperCard._RADIUS) if card is not None else None
        )
        if old_pix.isNull() or card is None:
            return
        self._play_flip(old_pix, new_pix, card, direction)

    def _play_flip(self, old_pix: QPixmap, new_pix: QPixmap | None,
                   card: QWidget, direction: int) -> None:
        w, h = card.width(), card.height()
        dist = w + 8  # 整页刚好滑出可视区

        old_layer = self._flip_layer
        new_layer = self._flip_layer_in
        # 圆角容器铺满卡片并浮到最上层（它自己的遮罩会把两层快照裁成圆角）
        host = self._flip_host
        host.setGeometry(0, 0, w, h)
        host.show()
        host.raise_()
        if new_pix is not None and not new_pix.isNull():
            old_layer.setGeometry(0, 0, w, h)
            old_layer.set_snapshot(old_pix)
            old_layer.move(0, 0)
            old_layer.show()
            old_layer.raise_()

            new_layer.setGeometry(0, 0, w, h)
            new_layer.set_snapshot(new_pix)
            # 新页先停在另一侧（与滑动方向相反）
            start_in = -dist if direction > 0 else dist
            new_layer.move(start_in, 0)
            new_layer.show()
            new_layer.raise_()
            old_layer.raise_()  # 旧页在最上

            # 旧页滑出：后翻(+1)→ 向左滑(-dist)；前翻(-1)→ 向右滑(+dist)
            old_end_x = -dist if direction > 0 else dist
            # 新页从反侧滑入到 0
            new_start_x = dist if direction > 0 else -dist

            anim_old = QPropertyAnimation(old_layer, b"pos", old_layer)
            anim_old.setDuration(300)
            anim_old.setStartValue(QPoint(0, 0))
            anim_old.setEndValue(QPoint(old_end_x, 0))
            anim_old.setEasingCurve(QEasingCurve.Type.InOutCubic)

            anim_new = QPropertyAnimation(new_layer, b"pos", new_layer)
            anim_new.setDuration(300)
            anim_new.setStartValue(QPoint(new_start_x, 0))
            anim_new.setEndValue(QPoint(0, 0))
            anim_new.setEasingCurve(QEasingCurve.Type.InOutCubic)

            group = QParallelAnimationGroup(old_layer)
            group.addAnimation(anim_old)
            group.addAnimation(anim_new)

            def _done():
                try:
                    old_layer.hide()
                    old_layer.clear_snapshot()
                    old_layer.move(0, 0)
                    new_layer.hide()
                    new_layer.clear_snapshot()
                    new_layer.move(0, 0)
                    host.hide()
                except Exception:  # noqa: BLE001
                    pass
                self._flip_anim = None

            group.finished.connect(_done)
            self._flip_anim = group
            group.start()
            return

        # 新页快照拿不到：退化成「旧页滑出 + 淡出」
        host.setGeometry(0, 0, w, h)
        host.show()
        host.raise_()
        old_layer.setGeometry(0, 0, w, h)
        old_layer.set_snapshot(old_pix)
        old_layer.move(0, 0)
        old_layer.show()
        old_layer.raise_()
        eff = QGraphicsOpacityEffect(old_layer)
        old_layer.setGraphicsEffect(eff)
        old_end_x = -dist if direction > 0 else dist
        anim_pos = QPropertyAnimation(old_layer, b"pos", old_layer)
        anim_pos.setDuration(260)
        anim_pos.setStartValue(QPoint(0, 0))
        anim_pos.setEndValue(QPoint(old_end_x, 0))
        anim_pos.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim_op = QPropertyAnimation(eff, b"opacity", old_layer)
        anim_op.setDuration(260)
        anim_op.setStartValue(1.0)
        anim_op.setEndValue(0.0)
        group = QParallelAnimationGroup(old_layer)
        group.addAnimation(anim_pos)
        group.addAnimation(anim_op)

        def _done2():
            try:
                old_layer.hide()
                old_layer.clear_snapshot()
                old_layer.move(0, 0)
                old_layer.setGraphicsEffect(None)
                host.hide()
            except Exception:  # noqa: BLE001
                pass
            self._flip_anim = None

        group.finished.connect(_done2)
        self._flip_anim = group
        group.start()

    def show_day(self, key: str) -> None:
        """翻到指定某天（找不到就保持当前页）。"""
        for i, d in enumerate(self._diaries):
            if str(d.get("date")) == str(key):
                if i != self._index:
                    self._index = i
                    self._render()
                return
        # 找不到就保持现状（数据是实时的）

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
