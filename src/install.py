"""Download dayu-research into a new directory. Requires Python 3.11+ and curl."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile


ARCHIVE_URL = "https://github.com/noho/dayu-research/archive/refs/heads/main.zip"
REQUIREMENTS = {
    "darwin": "requirements-macos.txt",
    "linux": "requirements-linux.txt",
    "win32": "requirements-windows.txt",
}


def run(*command, cwd=None):
    subprocess.run(command, cwd=cwd, stdin=subprocess.DEVNULL, check=True)


def install(parent, archive=None, *, skip_optional=False):
    if sys.version_info < (3, 11):
        raise RuntimeError("Python 3.11 or newer is required.")
    requirements = REQUIREMENTS.get(sys.platform)
    if not requirements:
        raise RuntimeError(f"Unsupported platform: {sys.platform}")
    target = parent / "dayu-research"
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"{target} already exists. Choose a different parent directory.")

    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        if archive is None:
            archive = tmp / "main.zip"
            run("curl", "--fail", "--silent", "--show-error", "--location",
                "--proto", "=https", "--output", archive, ARCHIVE_URL)
        source = tmp / "source"
        with ZipFile(archive) as package:
            package.extractall(source)
        roots = list(source.iterdir())
        if len(roots) != 1 or not all((roots[0] / name).is_file() for name in
                                     ("AGENTS.md", requirements, "src/check_environment.py")):
            raise ValueError("Expected a dayu-research source archive.")
        # copytree also refuses a destination created while the download was running.
        shutil.copytree(roots[0], target)

    print(f"Installing in {target} using {requirements}", flush=True)
    run(sys.executable, "-I", "-m", "venv", ".venv", cwd=target)
    python = target / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    run(python, "-m", "pip", "install", "-r", requirements, cwd=target)
    flags = [] if skip_optional else ["--install-missing"]
    run(python, "-m", "src.check_environment", *flags, cwd=target)
    print(f"Core installed. Review optional checks above. Open {target} in your agent and read README.md.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="use a trusted local source ZIP instead of GitHub")
    parser.add_argument("--skip-optional", action="store_true",
                        help="only check, do not install system tools, OCR data, browsers or MLX")
    args = parser.parse_args()
    try:
        install(Path.cwd(), args.archive, skip_optional=args.skip_optional)
    except (OSError, RuntimeError, ValueError, BadZipFile, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Installation stopped: {exc}\n")


if __name__ == "__main__":
    main()
