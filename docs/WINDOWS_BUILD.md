# Build the Windows package

Use Windows x64 with Python 3.13 and Git. Install the build dependencies in a virtual environment.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
```

## Build the application directory

```powershell
.\.venv\Scripts\python.exe scripts\build_windows.py
```

The build verifies `dist/release-<version>/StreamChatRecorder` and prepares its Windows ZIP and SHA-256 file. Keep `_internal` beside this EXE. The Windows interface checks for recording tools on launch and asks before downloading missing tools. For development with the Python entry point, provide the tools in `tools` or on `PATH`.

## Prepare the release assets

Run both commands with the version from `lib/app_version.py`. The source archive uses the selected committed revision and the matching verified application folder.

```powershell
.\.venv\Scripts\python.exe scripts\build_single_windows.py --payload dist\StreamChatRecorder-1.0.0-win-x64.zip
.\.venv\Scripts\python.exe scripts\build_source_archive.py --bundle dist\release-1.0.0\StreamChatRecorder --revision HEAD
```

The first command builds `dist/single-<version>/StreamChatRecorder.exe` with the x64 compiler included with .NET Framework on Windows. The second produces `dist/StreamChatRecorder-<version>-source-with-windows-x64.zip` with the source tree and EXE plus `_internal` at the archive root. GitHub generates its standard **Source code** downloads from the tagged commit. Attach the EXE and the source-with-build ZIP as release assets. [GitHub Releases documentation](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)

### Qt source availability

Keep the LGPL-3.0 and GPL-3.0 notices in the packages. For a public release, make the matching Qt, PySide6 and Shiboken6 source downloads available alongside the binaries and keep them accessible throughout the binaries' distribution. See the bundled Qt notice for the exact component versions and upstream source locations. The release launcher preserves the replaceable Qt libraries in a per-build runtime directory so users can run compatible modified libraries. [Qt open-source obligations](https://www.qt.io/development/open-source-lgpl-obligations) · [GPLv3 §6](https://www.gnu.org/licenses/gpl-3.0.html#section6)
