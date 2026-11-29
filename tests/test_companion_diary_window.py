# -*- coding: utf-8 -*-
"""日记本窗口的离屏单元测试：翻页、定位、今天徽章、关闭回调。

不依赖 Qt 显示环境（用 offscreen 平台）。跳过条件：无 PySide6 时整模块跳过。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except Exception:  # noqa: BLE001
    QApplication = None


def _diaries():
    return [
        {"date": "2026-11-27", "body": "第一篇正文 A", "mood": "平静", "title": "她的日记"},
        {"date": "2026-11-28", "body": "第二篇正文 B", "mood": "开心", "title": "她的日记"},
        {"date": "2026-11-29", "body": "第三篇正文 C", "mood": "雀跃", "title": "她的日记"},
    ]


@unittest.skipIf(QApplication is None, "需要 PySide6")
class DiaryBookWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make(self, **kw):
        from pet.companion.diary_window import DiaryBookWindow

        return DiaryBookWindow(_diaries(), **kw)

    def test_open_last_by_default(self):
        w = self._make()
        try:
            self.assertEqual(w._index, 2)
            self.assertEqual(w._pager.text(), "3 / 3")
            self.assertFalse(w._next.isEnabled())
            self.assertTrue(w._prev.isEnabled())
            self.assertIn("第三篇", w._body.toPlainText())
        finally:
            w.close()

    def test_prev_next(self):
        w = self._make(index=0)
        try:
            self.assertEqual(w._pager.text(), "1 / 3")
            self.assertFalse(w._prev.isEnabled())
            self.assertTrue(w._next.isEnabled())
            w._go_next()
            self.assertEqual(w._pager.text(), "2 / 3")
            self.assertIn("第二篇", w._body.toPlainText())
            w._go_prev()
            self.assertEqual(w._pager.text(), "1 / 3")
        finally:
            w.close()

    def test_show_day(self):
        w = self._make()
        try:
            w.show_day("2026-11-27")
            self.assertEqual(w._index, 0)
            self.assertIn("第一篇", w._body.toPlainText())
            # 不存在的日期保持当前页
            w.show_day("1999-01-01")
            self.assertEqual(w._index, 0)
        finally:
            w.close()

    def test_empty(self):
        from pet.companion.diary_window import DiaryBookWindow

        w = DiaryBookWindow([])
        try:
            self.assertEqual(w._pager.text(), "0 / 0")
            self.assertFalse(w._prev.isEnabled())
            self.assertFalse(w._next.isEnabled())
        finally:
            w.close()

    def test_close_callback(self):
        seen = []

        def on_closed(widget):
            seen.append(widget)

        from pet.companion.diary_window import DiaryBookWindow

        w = DiaryBookWindow(_diaries(), on_closed=on_closed)
        w.close()
        self.assertEqual(len(seen), 1)


@unittest.skipIf(QApplication is None, "需要 PySide6")
class DiaryBookFlipAnimTest(unittest.TestCase):
    """翻页动效：翻页后索引/正文切换，且动效层被激活。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make(self, **kw):
        from pet.companion.diary_window import DiaryBookWindow

        return DiaryBookWindow(_diaries(), **kw)

    def test_turn_changes_index_and_body(self):
        w = self._make(index=0)
        try:
            w.show()
            self.app.processEvents()
            w._go_next()
            self.assertEqual(w._index, 1)
            self.assertIn("第二篇", w._body.toPlainText())
            self.assertEqual(w._pager.text(), "2 / 3")
        finally:
            w.close()

    def test_prev_at_first_does_nothing(self):
        w = self._make(index=0)
        try:
            w.show()
            self.app.processEvents()
            w._go_prev()
            self.assertEqual(w._index, 0)
        finally:
            w.close()

    def test_turn_starts_flip_layer(self):
        w = self._make(index=0)
        try:
            w.show()
            self.app.processEvents()
            w._go_next()
            # 动效对象已建立（整页旧快照滑出 + 新快照滑入）
            self.assertIsNotNone(w._flip_anim)
            # 整页翻页会用到「新页滑入」层
            self.assertTrue(w._flip_layer_in.isVisible())
        finally:
            w.close()

    def test_show_day_no_op_same(self):
        w = self._make(index=1)
        try:
            w.show_day("2026-11-28")
            self.assertEqual(w._index, 1)
        finally:
            w.close()


if __name__ == "__main__":
    unittest.main()
