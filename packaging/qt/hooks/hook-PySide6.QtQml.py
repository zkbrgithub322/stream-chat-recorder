"""Collect only the Qt QML modules used by the launcher."""

from pathlib import Path, PurePath

from PyInstaller.utils.hooks.qt import add_qt6_dependencies, pyside6_library_info


# Basic is the project's Qt Quick Controls style. The renderer and controls
# also load models, workers, templates and shapes through implicit imports.
_QML_DIRECTORIES = {
    ("QtQml",),
    ("QtQml", "Models"),
    ("QtQml", "WorkerScript"),
    ("QtQuick",),
    ("QtQuick", "Controls"),
    ("QtQuick", "Controls", "Basic"),
    ("QtQuick", "Controls", "Basic", "impl"),
    ("QtQuick", "Controls", "impl"),
    ("QtQuick", "Layouts"),
    ("QtQuick", "Shapes"),
    ("QtQuick", "Templates"),
    ("QtQuick", "Window"),
}
_QML_ROOT = PurePath(pyside6_library_info.qt_rel_dir) / "qml"


def _uses_module(entry):
    source, destination = entry
    relative = PurePath(destination).relative_to(_QML_ROOT)
    # Directory entries preserve resource subtrees for their parent plugin.
    if Path(source).is_dir():
        relative = relative.parent
    return relative.parts in _QML_DIRECTORIES


hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
binaries = [entry for entry in binaries if PurePath(entry[1]).name != "qmltooling"]
qml_binaries, qml_datas = pyside6_library_info.collect_qtqml_files()
binaries += [entry for entry in qml_binaries if _uses_module(entry)]
datas += [entry for entry in qml_datas if _uses_module(entry)]
