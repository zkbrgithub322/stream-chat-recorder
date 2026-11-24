# Qt in Stream & Chat Recorder

Stream & Chat Recorder uses Qt 6.12.0, PySide6 Essentials 6.12.0 and Shiboken6 6.12.0
under the GNU Lesser General Public License v3. The Qt and Qt for Python
copyright holders are listed in the corresponding sources. The license
texts are in [LGPL-3.0.txt](LGPL-3.0.txt) and [GPL-3.0.txt](GPL-3.0.txt).

- [Qt 6.12.0 corresponding source](https://download.qt.io/official_releases/qt/6.12/6.12.0/)
- [PySide6 and Shiboken6 6.12.0 corresponding source](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.0-src/)
- [Third-party code used in Qt](https://doc.qt.io/qt-6/licenses-used-in-qt.html)

Stream & Chat Recorder uses the unmodified libraries supplied by the wheels.
To use an interface-compatible modified version on Windows, exit the app,
then replace the relevant DLL, Python extension or QML plugin in the
bundle's _internal directory at its existing relative path. Preserve
the architecture and Qt/Python ABI expected by the bundle. The launcher
loads the libraries from this directory on the next start. The Qt license
permits modifying the libraries and reverse engineering for debugging
those modifications.
