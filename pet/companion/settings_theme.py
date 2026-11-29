# -*- coding: utf-8 -*-
"""陪伴扩展设置窗的视觉主题与卡片化控件。

原先 ``companion/settings_dialog.py`` 是裸 Qt 默认样式 + 一堆散落的
``setStyleSheet("color:#...")``，7 个页签全是密集的表单，既没有分组也没有品牌色，
看起来又乱又丑。这里把设计变量集中成一处（与主设置窗 ``settings_theme_qss`` 同一套
浅色 token：底色 #fcfcfd、卡片白、边框 #e3e5e8、圆角 12、强调 #0a84ff、字体
PingFang/Segoe UI），并提供 ``SettingsCard`` 等小控件，让每个页签按「卡片分区」重排。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

# ── 设计 token（与 pet/settings_theme_qss.py 的浅色档同源）────────────────────
BG = "#fcfcfd"          # 窗口底色
CARD_BG = "#ffffff"     # 卡片白
CARD_BORDER = "#e3e5e8" # 卡片描边
CARD_RADIUS = 12
INK = "#202020"         # 主文字
INK_SOFT = "#5b6474"    # 次级文字
INK_FAINT = "#8a909c"   # 提示文字
ACCENT = "#0a84ff"      # 品牌蓝
ACCENT_SOFT = "#eaf3ff"
DIVIDER = "#eef0f3"
FONT_STACK = '"PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif'


DIALOG_QSS = f"""
QDialog {{
    background: {BG};
    color: {INK};
    font-family: {FONT_STACK};
    font-size: 13px;
}}
QTabWidget::pane {{
    border: none;
    background: transparent;
    top: 8px;
}}
QTabBar {{
    qproperty-drawBase: 0;
}}
QTabBar::tab {{
    background: transparent;
    color: {INK_SOFT};
    padding: 7px 16px;
    margin-right: 2px;
    border: none;
    border-bottom: 2px solid transparent;
    font-size: 13px;
    font-weight: 500;
}}
QTabBar::tab:hover {{
    color: {INK};
}}
QTabBar::tab:selected {{
    color: {ACCENT};
    border-bottom: 2px solid {ACCENT};
    font-weight: 600;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: #d5d8dd;
    border-radius: 5px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{
    background: #bfc3ca;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}

/* ── 输入控件：统一白底、浅描边、圆角、聚焦品牌蓝 ── */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTimeEdit, QPlainTextEdit {{
    background: #ffffff;
    border: 1px solid {CARD_BORDER};
    border-radius: 8px;
    padding: 5px 9px;
    color: {INK};
    selection-background-color: {ACCENT};
    selection-color: #ffffff;
    min-height: 20px;
}}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover,
QTimeEdit:hover, QPlainTextEdit:hover {{
    border-color: #cfd3da;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QTimeEdit:focus, QPlainTextEdit:focus {{
    border: 1px solid {ACCENT};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
QDoubleSpinBox:disabled, QPlainTextEdit:disabled {{
    background: #f5f6f8;
    color: #a7adba;
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background: #ffffff;
    border: 1px solid {CARD_BORDER};
    border-radius: 8px;
    padding: 4px;
    selection-background-color: {ACCENT_SOFT};
    selection-color: {INK};
    outline: none;
}}
QPlainTextEdit {{
    padding: 7px 9px;
}}

/* ── 按钮：主按钮品牌蓝、次按钮描边 ── */
QPushButton {{
    background: #f4f5f7;
    border: 1px solid {CARD_BORDER};
    border-radius: 8px;
    padding: 6px 14px;
    color: {INK};
    font-size: 13px;
    min-height: 20px;
}}
QPushButton:hover {{
    background: #eceef1;
}}
QPushButton:pressed {{
    background: #e4e6ea;
}}
QPushButton:disabled {{
    color: #b3b8c2;
    background: #f6f7f9;
}}
QPushButton#primary {{
    background: {ACCENT};
    border: 1px solid {ACCENT};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#primary:hover {{
    background: #0a78e6;
    border-color: #0a78e6;
}}
QPushButton#primary:pressed {{
    background: #0868c9;
}}
QPushButton#accentGhost {{
    background: {ACCENT_SOFT};
    border: 1px solid {ACCENT};
    color: {ACCENT};
    font-weight: 600;
}}
QPushButton#accentGhost:hover {{
    background: #dcecff;
}}

/* ── 勾选 / 单选 ── */
QCheckBox, QRadioButton {{
    spacing: 7px;
    color: {INK};
    background: transparent;
}}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 16px;
    height: 16px;
}}
QCheckBox::indicator {{
    border: 1px solid #c2c7d0;
    border-radius: 4px;
    background: #ffffff;
}}
QCheckBox::indicator:hover {{
    border-color: {ACCENT};
}}
QCheckBox::indicator:checked {{
    background: {ACCENT};
    border-color: {ACCENT};
    image: none;
}}
QRadioButton::indicator {{
    border: 1px solid #c2c7d0;
    border-radius: 8px;
    background: #ffffff;
}}
QRadioButton::indicator:hover {{
    border-color: {ACCENT};
}}
QRadioButton::indicator:checked {{
    border: 4px solid {ACCENT};
    background: #ffffff;
}}

/* ── 进度条 ── */
QProgressBar {{
    background: #eef0f3;
    border: none;
    border-radius: 6px;
    height: 8px;
    text-align: center;
    color: {INK_SOFT};
    font-size: 11px;
}}
QProgressBar::chunk {{
    background: {ACCENT};
    border-radius: 6px;
}}

QDialogButtonBox QPushButton {{
    min-width: 72px;
    padding: 7px 18px;
}}
"""


class SettingsCard(QFrame):
    """一张白色圆角卡片：可选标题 + 一组行。内部实际是一个表单容器。

    用法::

        card = SettingsCard("生成方式", desc="先决定用云端还是本地")
        card.add_row("画幅", widget)
        card.add_widget(layout)      # 跨整行、不和标签对齐的内容
    """

    def __init__(self, title: str = "", desc: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsCard")
        self.setStyleSheet(
            f"QFrame#settingsCard {{"
            f"background: {CARD_BG}; border: 1px solid {CARD_BORDER};"
            f"border-radius: {CARD_RADIUS}px; }}"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 13, 16, 15)
        outer.setSpacing(9)

        # 卡片头：左侧品牌色竖条 + 标题。即使暂时没标题也建好，后续 set_title 复用。
        self._header = QHBoxLayout()
        self._header.setContentsMargins(0, 0, 0, 0)
        self._header.setSpacing(8)
        self._bar = QFrame(self)
        self._bar.setFixedSize(3, 15)
        self._bar.setStyleSheet(f"background:{ACCENT}; border-radius:1px;")
        self._header.addWidget(self._bar)
        self._title_lab = QLabel(title, self)
        self._title_lab.setStyleSheet(f"color:{INK}; font-size:13.5px; font-weight:600;")
        self._header.addWidget(self._title_lab)
        self._header.addStretch(1)
        outer.addLayout(self._header)

        self._desc_lab = QLabel(desc, self)
        self._desc_lab.setWordWrap(True)
        self._desc_lab.setStyleSheet(f"color:{INK_FAINT}; font-size:12px; margin-left:11px;")
        outer.addWidget(self._desc_lab)

        self._form = QFormLayout()
        self._form.setContentsMargins(0, 2, 0, 0)
        self._form.setHorizontalSpacing(14)
        self._form.setVerticalSpacing(9)
        self._form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        outer.addLayout(self._form)

        self._sync_header_visibility()

    def _sync_header_visibility(self) -> None:
        has_title = bool(self._title_lab.text().strip())
        has_desc = bool(self._desc_lab.text().strip())
        for w in (self._bar, self._title_lab):
            w.setVisible(has_title)
        self._desc_lab.setVisible(has_desc)

    def set_title(self, title: str, desc: str | None = None) -> None:
        self._title_lab.setText(title)
        if desc is not None:
            self._desc_lab.setText(desc)
        self._sync_header_visibility()

    def add_row(self, label, widget=None) -> None:
        if widget is None:
            self._form.addRow(label)
        else:
            if isinstance(label, str):
                lab = QLabel(label, self)
                lab.setStyleSheet(f"color:{INK_SOFT}; font-size:12.5px;")
                self._form.addRow(lab, widget)
            else:
                self._form.addRow(label, widget)

    def add_widget(self, widget) -> None:
        self._form.addRow(widget)

    def form(self) -> QFormLayout:
        return self._form


def hint_label(text: str, parent=None) -> QLabel:
    """浅灰小字提示（替代原先散落的 color:#7a83a0 inline 样式）。"""
    lab = QLabel(text, parent)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color:{INK_FAINT}; font-size:12px;")
    return lab


def section_title(text: str, parent=None) -> QLabel:
    lab = QLabel(text, parent)
    lab.setStyleSheet(f"color:{ACCENT}; font-size:12.5px; font-weight:600;")
    return lab


def divider(parent=None) -> QFrame:
    line = QFrame(parent)
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(f"color:{DIVIDER}; background:{DIVIDER}; max-height:1px; border:none;")
    return line
