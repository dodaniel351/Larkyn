"""The window behind the panel: all dictations, words, writing styles, AI cleanup
and settings. Closing it hides it; Larkyn keeps running in the tray."""

from __future__ import annotations

from PySide6.QtCore import QSize
from qfluentwidgets import FluentIcon, FluentWindow, NavigationItemPosition

from larkyn.ui.context import UiContext
from larkyn.ui.icons import app_icon
from larkyn.ui.pages.about import AboutPage
from larkyn.ui.pages.cleanup import CleanupPage
from larkyn.ui.pages.history import HistoryPage
from larkyn.ui.pages.profiles import ProfilesPage
from larkyn.ui.pages.settings import SettingsPage
from larkyn.ui.pages.vocabulary import VocabularyPage


class MainWindow(FluentWindow):
    def __init__(self, ctx: UiContext) -> None:
        super().__init__()
        self.setWindowTitle("Larkyn")
        self.setWindowIcon(app_icon())
        self.resize(QSize(1000, 720))

        self._dictations = HistoryPage(ctx, self)
        self._words = VocabularyPage(ctx, self)
        self._styles = ProfilesPage(ctx, self)
        self._cleanup = CleanupPage(ctx, self)
        self._settings = SettingsPage(ctx, self)
        self._about = AboutPage(ctx, self)

        self.addSubInterface(self._dictations, FluentIcon.HISTORY, "Dictations")
        self.addSubInterface(self._words, FluentIcon.DICTIONARY, "Words")
        self.addSubInterface(self._styles, FluentIcon.EDIT, "Writing styles")
        self.addSubInterface(self._cleanup, FluentIcon.ROBOT, "AI cleanup")
        bottom = NavigationItemPosition.BOTTOM
        self.addSubInterface(self._settings, FluentIcon.SETTING, "Settings", position=bottom)
        self.addSubInterface(self._about, FluentIcon.INFO, "About", position=bottom)

    def closeEvent(self, event) -> None:  # noqa: N802
        event.ignore()
        self.hide()

    def show_dictations(self) -> None:
        self._show(self._dictations)

    def show_words(self) -> None:
        self._show(self._words)

    def show_cleanup(self) -> None:
        self._cleanup.follow()
        self._show(self._cleanup)

    def show_settings(self) -> None:
        self._show(self._settings)

    def _show(self, page) -> None:
        self.switchTo(page)
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
