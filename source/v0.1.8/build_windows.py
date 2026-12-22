"""Build portable Windows x64 and corresponding source ZIPs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from meshhub import VERSION

SOURCE = Path(__file__).resolve().parent
PYTHON_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261124/"
    "cpython-3.13.18%2B20261124-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
)
PYTHON_SHA256 = "a455077dd29dd8637b3ab6d745fc0a210d3504a0dd6bd31195ce1e11a81ec9ae"
SDK_URL = (
    "https://files.pythonhosted.org/packages/de/79/4c8d282e792f35b4895611a27b236153f3dac31f3d46e87f35fe46d6de7f/"
    "meshtastic-2.7.11.tar.gz"
)
SDK_SHA256 = "41a8c84b577daff173d36db9fdbc8bf2c7228b58e580474e9f53802ed8ea7d4a"
WHEEL_ARGS = ("--platform", "win_amd64", "--python-version", "3.13", "--implementation", "cp",
              "--only-binary=:all:", "--no-deps")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.syso")
PROJECT_FILES = ("LICENSE.txt", "README.md", "START-HERE.txt", "build_windows.py", "requirements-windows.lock")


def fetch(path: Path, url: str, expected_hash: str) -> Path:
    if not path.is_file():
        with urllib.request.urlopen(url, timeout=60) as response, path.open("wb") as target:
            shutil.copyfileobj(response, target)
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
        path.unlink()
        raise ValueError(f"Unexpected download hash for {path.name}")
    return path


def pack(destination: Path, root: Path) -> None:
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(root.parent))


def build(cache: Path, output: Path, go: str) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    runtime_archive = fetch(cache / "windows-python.tar.gz", PYTHON_URL, PYTHON_SHA256)
    sdk_source = fetch(cache / "meshtastic-2.7.11.tar.gz", SDK_URL, SDK_SHA256)
    wheels = cache / "wheels"
    wheels.mkdir(exist_ok=True)
    pip = [sys.executable, "-m", "pip", "--no-cache-dir"]
    requirements = ["-r", str(SOURCE / "requirements-windows.lock")]

    # An offline cache is sufficient when it already contains every locked wheel.
    with tempfile.TemporaryDirectory(prefix="mesh-hub-build-") as temp:
        top = Path(temp)
        release = top / f"Mesh Hub {VERSION}"
        release.mkdir()
        with tarfile.open(runtime_archive) as archive:
            archive.extractall(release, filter="data")
        runtime = release / "Runtime"
        (release / "python").rename(runtime)
        packages = runtime / "Lib" / "site-packages"
        package_args = [*pip, "install", "--no-index", "--find-links", str(wheels), *WHEEL_ARGS,
                        "--no-compile", "--target", str(packages), *requirements]
        if subprocess.run(package_args, check=False).returncode:
            subprocess.run([*pip, "download", "--dest", str(wheels), *WHEEL_ARGS, *requirements], check=True)
            subprocess.run(package_args, check=True)
        shutil.copytree(SOURCE / "meshhub", packages / "meshhub", ignore=IGNORE)

        launcher = top / "launcher"
        shutil.copytree(SOURCE / "launcher", launcher, ignore=IGNORE)
        major, minor, patch = map(int, VERSION.split("."))
        file_version = {"Major": major, "Minor": minor, "Patch": patch, "Build": 0}
        version_info = {
            "FixedFileInfo": {"FileVersion": file_version, "ProductVersion": file_version},
            "StringFileInfo": {
                "FileDescription": "Mesh Hub",
                "FileVersion": VERSION,
                "OriginalFilename": "Mesh Hub.exe",
                "ProductName": "Mesh Hub",
                "ProductVersion": VERSION,
            },
            "VarFileInfo": {"Translation": {"LangID": "0409", "CharsetID": "04B0"}},
            "IconPath": "mesh-hub.ico",
        }
        (launcher / "versioninfo.json").write_text(json.dumps(version_info), encoding="utf-8")
        subprocess.run([go, "run",
                        "github.com/josephspurrier/goversioninfo/cmd/goversioninfo@v1.5.0",
                        "-64", "-o", "mesh-hub_windows_amd64.syso"],
                       cwd=launcher, check=True)
        env = dict(os.environ, GOOS="windows", GOARCH="amd64", CGO_ENABLED="0")
        subprocess.run([go, "build", "-buildvcs=false", "-trimpath", "-ldflags", "-H=windowsgui -s -w",
                        "-o", str(release / "Mesh Hub.exe"), "."], cwd=launcher, env=env, check=True)

        source = top / f"Mesh Hub {VERSION} Source"
        source.mkdir()
        for name in PROJECT_FILES:
            shutil.copy2(SOURCE / name, source)
        for name in ("launcher", "meshhub", "tests"):
            shutil.copytree(SOURCE / name, source / name, ignore=IGNORE)
        dependencies = source / "upstream"
        dependencies.mkdir()
        shutil.copy2(sdk_source, dependencies)
        source_zip = output / f"Mesh-Hub-{VERSION}-Source.zip"
        pack(source_zip, source)
        for name in ("START-HERE.txt", "README.md"):
            shutil.copy2(SOURCE / name, release)
        shutil.copy2(SOURCE / "LICENSE.txt", release)
        shutil.copy2(SOURCE / "launcher" / "GO-LICENSE.txt", release)
        source_dir = release / "Source"
        source_dir.mkdir()
        shutil.copy2(source_zip, source_dir)
        pack(output / f"Mesh-Hub-{VERSION}-Windows-x64.zip", release)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("dist"))
    parser.add_argument("--cache", type=Path, default=Path(".build-cache"))
    parser.add_argument("--go", default="go")
    args = parser.parse_args()
    go_path = shutil.which(args.go)
    if not go_path:
        parser.error("Go 1.25+ is required.")
    build(args.cache.resolve(), args.output.resolve(), str(Path(go_path).resolve()))
