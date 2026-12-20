"""独立窗口：商品问答管理 + 模拟会话。

不再嵌入问答页标签；由主窗口侧边栏「模拟会话」或问答页右上角按钮打开。
窗口内仍是原来的 KnowledgeStudioPage（左管理器 + 右模拟会话）。
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QVBoxLayout

from gui.pages.test_studio import KnowledgeStudioPage


class StudioWindow(QDialog):
    """非模态独立窗口；关闭隐藏，对象由主窗口复用。"""

    def __init__(self, main_window=None, parent=None) -> None:
        super().__init__(parent if parent is not None else main_window)
        self.main_window = main_window
        self.setWindowTitle("pddbot — 商品问答管理 · 模拟会话（整套系统沙箱）")
        self.setModal(False)
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.resize(1380, 880)
        self.setMinimumSize(1040, 680)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.panel = KnowledgeStudioPage(main_window)
        layout.addWidget(self.panel)
        self._last_geometry = None

    def showEvent(self, event) -> None:  # noqa: N802 - Qt event
        try:
            self.panel.refresh_all()
        except Exception:
            pass
        super().showEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt event
        # 主窗口退出时子窗口随父对象销毁；正常关闭仅隐藏，方便再次打开
        if self.main_window is not None and self.main_window.isVisible():
            self._last_geometry = self.geometry()
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)

    def __getattr__(self, name: str) -> Any:
        # 兼容旧测试/调用：win.cb_sim_product / win.simulate_text 等代理到面板
        panel = self.__dict__.get("panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(name)


__all__ = ["StudioWindow"]
