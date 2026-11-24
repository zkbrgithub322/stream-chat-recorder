"""Archive a committed checkout together with its verified Windows x64 build."""

import argparse
from pathlib import Path, PurePosixPath
import re
import runpy
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from build_windows import APP_NAME, PACKAGE_DOCS, ROOT, sha256


def source_archive(bundle: Path, output_directory: Path, revision: str) -> Path:
    from verify_windows import verify_package

    version = runpy.run_path(str(ROOT / "lib" / "app_version.py"))["DISPLAY_VERSION"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Expected a three-component release version")

    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"],
        cwd=ROOT,
        text=True,
    ).strip()
    verify_package(bundle, version, verify_qml=False)
    directory_name = f"{APP_NAME}-{version}-source"
    filename = f"{directory_name}-with-windows-x64.zip"
    output_directory.mkdir(parents=True, exist_ok=True)
    archive_path = output_directory / filename
    hash_path = output_directory / f"{filename}.sha256"
    if archive_path.exists() or hash_path.exists():
        raise FileExistsError(f"Source package output already exists: {archive_path}")

    with TemporaryDirectory(prefix="source-archive-", dir=output_directory) as work:
        archive = Path(work) / filename
        subprocess.run(
            ["git", "archive", "--format=zip", f"--prefix={directory_name}/",
             f"--output={archive}", commit],
            cwd=ROOT,
            check=True,
        )
        with ZipFile(archive, "a", compression=ZIP_DEFLATED, compresslevel=6) as output:
            existing = {name.casefold() for name in output.namelist()}
            internal = bundle / "_internal"
            qml_prefix = f"{directory_name}/qml/"
            qml_files = {
                name.removeprefix(qml_prefix)
                for name in output.namelist() if name.startswith(qml_prefix)
                and (name.endswith(".qml") or name == f"{qml_prefix}qmldir")
            }
            bundled_qml_files = {
                file.name for file in (internal / "qml").iterdir()
                if file.is_file() and (file.suffix == ".qml" or file.name == "qmldir")
            }
            if qml_files != bundled_qml_files:
                raise ValueError("QML file lists differ between build and source revision")
            source_files = [
                *((PurePosixPath(doc), bundle / doc) for doc in PACKAGE_DOCS),
                *((PurePosixPath("qml", qml), internal / "qml" / qml)
                  for qml in sorted(qml_files)),
            ]
            for source_path, file in source_files:
                entry = PurePosixPath(directory_name, source_path)
                if output.read(entry.as_posix()).splitlines() != file.read_bytes().splitlines():
                    raise ValueError(f"{source_path} differs between build and source revision")

            files = [bundle / f"{APP_NAME}.exe", *internal.rglob("*"),
                     *(bundle / "tools").rglob("*")]
            for file in sorted(files):
                if not file.resolve(strict=True).is_relative_to(bundle):
                    raise ValueError(f"Build entry resolves outside the bundle: {file}")
                if file.is_file():
                    entry = PurePosixPath(directory_name, *file.relative_to(bundle).parts)
                    if entry.as_posix().casefold() in existing:
                        raise ValueError(f"Build overlaps the source revision: {entry}")
                    output.write(file, entry.as_posix())

        with ZipFile(archive) as output:
            invalid = output.testzip()
            if invalid is not None:
                raise ValueError(f"Archive failed its CRC check: {invalid}")
        checksum = Path(work) / hash_path.name
        checksum.write_text(f"{sha256(archive)}  {filename}\n", encoding="ascii")
        # On Windows, rename fails if another build has published this name.
        checksum.rename(hash_path)
        try:
            archive.rename(archive_path)
        except OSError:
            hash_path.unlink()
            raise
    return archive_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True, help="Verified onedir application folder")
    parser.add_argument("--revision", default="HEAD", help="Git revision of the source to include")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    archive = source_archive(args.bundle.resolve(strict=True), args.output_dir.resolve(), args.revision)
    print(f"Verified source package: {archive}")


if __name__ == "__main__":
    main()
