# Qt in Stream & Chat Recorder

Stream & Chat Recorder uses Qt 6.12.0, PySide6 Essentials 6.12.0 and Shiboken6 6.12.0
under the GNU Lesser General Public License v3. The Qt and Qt for Python
copyright holders are listed in the corresponding sources. The license
texts are in [LGPL-3.0.txt](LGPL-3.0.txt) and [GPL-3.0.txt](GPL-3.0.txt).

- [Qt 6.12.0 corresponding source](https://download.qt.io/official_releases/qt/6.12/6.12.0/single/)
- [PySide6 and Shiboken6 6.12.0 corresponding source](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.0-src/)
- [Third-party code used in Qt](https://doc.qt.io/qt-6/licenses-used-in-qt.html)

Stream & Chat Recorder uses the unmodified libraries supplied by the wheels.
To use an interface-compatible modified version, close Stream & Chat Recorder and
replace the relevant DLL, Python extension or QML plugin at its existing path.

- For the extracted source or Windows ZIP, use the `_internal` folder beside the EXE.
- For the single EXE, run it once to unpack the runtime. Find the directory for
  that release below `%LOCALAPPDATA%\StreamChatRecorder\runtime` and use its
  `_internal` folder. The subdirectory name starts with the application
  version and includes a hash to distinguish builds. Launch the original EXE to
  use the modified libraries in that runtime directory.

Preserve the architecture and Qt/Python ABI expected by the build. The Qt license
permits modifying the libraries and reverse engineering for debugging those
modifications.
