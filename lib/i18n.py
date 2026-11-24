"""Select the Windows UI language and load product translations."""

from functools import lru_cache
import json
import locale
import os
import sys

from lib.app_paths import resource_path


LOCALE_ENV = "STREAMCHATRECORDER_LOCALE"


@lru_cache(maxsize=1)
def ui_language() -> str:
    selected = os.environ.get(LOCALE_ENV)
    if not selected and sys.platform == "win32":
        import ctypes
        selected = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage())
    if not selected:
        selected = locale.getlocale()[0] or "en"
    return "ru" if selected.replace("-", "_").split("_", 1)[0].casefold() == "ru" else "en"


@lru_cache(maxsize=1)
def _english_messages() -> dict:
    messages = {}
    for name in ("python_en.json", "python_core_en.json", "python_editor_en.json", "python_tools_en.json"):
        path = resource_path("translations", name)
        if path.is_file():
            messages.update(json.loads(path.read_text(encoding="utf-8")))
    return messages


def tr(source: str) -> str:
    return source if ui_language() == "ru" else _english_messages().get(source, source)


def install_qml_translation(app):
    """Install translators and retain their lifetimes on QApplication."""
    from PySide6.QtCore import QLibraryInfo, QTranslator

    translations = []
    if ui_language() == "en":
        translator = QTranslator(app)
        if not translator.load(str(resource_path("translations", "qml_en.qm"))):
            raise RuntimeError("Missing English interface translation.")
        app.installTranslator(translator)
        translations.append(translator)
    else:
        translator = QTranslator(app)
        if translator.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(translator)
            translations.append(translator)
    app.interface_translators = translations
    return translations
