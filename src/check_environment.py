"""Check dependencies. Only --install-missing may install optional components."""

import argparse
import hashlib
from importlib import metadata
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

from packaging.requirements import Requirement

from .research_tools import ocr


ROOT = Path(__file__).resolve().parents[1]


def dependency_gaps(file):
    for line in file.read_text(encoding="utf-8").splitlines():
        line = line.partition("#")[0].strip()
        if not line:
            continue
        if line.startswith("-r "):
            yield from dependency_gaps(file.parent / line[3:].strip())
            continue
        req = Requirement(line)
        if req.marker and not req.marker.evaluate():
            continue
        try:
            version = metadata.version(req.name)
        except metadata.PackageNotFoundError:
            yield f"{req.name}{req.specifier}"
        else:
            if version not in req.specifier:
                yield f"{req.name}{req.specifier} (installed {version})"
            elif req.name == "jsonschema" and "format-nongpl" in req.extras:
                from jsonschema import FormatChecker
                missing = {"date", "date-time", "uri"} - FormatChecker().checkers.keys()
                if missing:
                    yield f"jsonschema[format-nongpl] missing formats: {', '.join(sorted(missing))}"


def probe(*command, timeout=30):
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def check(name, ok, hint):
    print(f"[OK] {name}" if ok else f"[optional] {name}: {hint}")


TESSDATA_URL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/87416418657359cb625c412a48b6e1d6d41c29bd"
DIGESTS = {
    "chi_sim": "a5fcb6f0db1e1d6d8522f39db4e848f05984669172e584e8d76b6b3141e1f730",
    "chi_tra": "529c5b5797d64b126065cd55f2bb4c7fd7b15790798091b1ff259941a829330b",
    "eng": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
}


def attempt(*command):
    print("[install]", *command, flush=True)
    try:
        subprocess.run(command, check=True)
        return True
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"[optional] Installation failed: {exc}", flush=True)
        return False


def install_tools():
    media = any(probe(tool, "-version") is None for tool in ("ffmpeg", "ffprobe"))
    text = probe(ocr.tesseract_executable(), "--version") is None
    if not (media or text):
        return
    if sys.platform == "win32" and shutil.which("winget"):
        for missing, package in ((media, "Gyan.FFmpeg"), (text, "UB-Mannheim.TesseractOCR")):
            if missing:
                attempt("winget", "install", "--exact", "--id", package, "--source", "winget")
        print("If PATH changed, reopen your terminal before rechecking.")
        return
    if sys.platform == "darwin" and shutil.which("brew"):
        command, packages = ["brew", "install"], ("ffmpeg", "tesseract")
    elif sys.platform == "linux" and shutil.which("apt-get"):
        command, packages = ["apt-get", "install", "-y"], ("ffmpeg", "tesseract-ocr")
    elif sys.platform == "linux" and shutil.which("dnf"):
        command, packages = ["dnf", "install", "-y"], ("ffmpeg-free", "tesseract")
    else:
        print("[optional] No supported package manager. Install missing system tools manually.")
        return
    if sys.platform == "linux" and os.geteuid() != 0:
        command.insert(0, "sudo")
    attempt(*command, *(pkg for pkg, needed in zip(packages, (media, text)) if needed))


def list_languages():
    return probe(ocr.tesseract_executable(), "--list-langs", *ocr.tessdata_options("eng"))


def install_languages():
    # Keep a complete set together: Tesseract accepts just one data directory per invocation.
    if os.environ.get("TESSDATA_PREFIX"):
        print("[optional] Custom TESSDATA_PREFIX set. Add missing languages there.")
        return
    target = ocr.TESSDATA
    if target.exists() or target.is_symlink():
        print(f"[optional] Check existing OCR bundle at {target}. It will not be overwritten.")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        bundle = Path(tmp) / "tessdata"
        bundle.mkdir()
        for lang, digest in DIGESTS.items():
            path = bundle / f"{lang}.traineddata"
            if not attempt("curl", "-fsSL", "--proto", "=https", "--output", str(path),
                           f"{TESSDATA_URL}/{path.name}"):
                return
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                print(f"[optional] Invalid SHA-256 for {path.name}. Discarding bundle.")
                return
        bundle.rename(target)


def chromium_installed():
    browser = probe(sys.executable, "-c",
                    "from playwright.sync_api import sync_playwright\n"
                    "with sync_playwright() as p: print(p.chromium.executable_path)")
    return bool(browser and os.access(browser.strip(), os.X_OK))


def supports_mlx():
    return sys.platform == "darwin" and platform.machine().lower() == "arm64"


def install_missing():
    install_tools()
    output = list_languages()
    if output is not None and not set(ocr.LANGUAGES) <= set(output.splitlines()):
        try:
            install_languages()
        except OSError as exc:
            print(f"[optional] Cannot install OCR languages: {exc}")
    if not chromium_installed():
        attempt(sys.executable, "-m", "playwright", "install", "chromium")
    requirements = ROOT / "requirements-asr-mlx.txt"
    if supports_mlx() and list(dependency_gaps(requirements)):
        attempt(sys.executable, "-m", "pip", "install", "-r", str(requirements))


def check_ocr():
    output = list_languages()
    if output is None:
        check("OCR / Tesseract", False, "install Tesseract and add it to PATH")
    else:
        languages = set(output.splitlines())
        for lang in ocr.LANGUAGES:
            check(f"OCR / Tesseract / {lang}", lang in languages, f"install {lang}.traineddata")
    if sys.platform == "darwin":
        check("OCR / Apple Vision", probe(sys.executable, "-c", "import Foundation, Quartz, Vision, objc")
              is not None, "install requirements-macos.txt")


def check_asr(whisper_dir, qwen_dir):
    if not supports_mlx():
        print("[optional] ASR / MLX: requires Apple Silicon macOS. "
              "Other systems need a separate ASRRuntime adapter.")
    else:
        gaps = list(dependency_gaps(ROOT / "requirements-asr-mlx.txt"))
        if gaps:
            check("ASR / MLX", False, "install requirements-asr-mlx.txt: " + ", ".join(gaps))
        else:
            check("ASR / Metal", probe(sys.executable, "-c",
                  "import mlx.core as mx; raise SystemExit(not mx.metal.is_available())") is not None,
                  "check Metal availability and permissions")
            for name, code in (("Whisper", "import mlx_whisper"),
                               ("Qwen", "from mlx_audio.stt.utils import load_model")):
                check(f"ASR / {name} import", probe(sys.executable, "-c", code, timeout=120) is not None,
                      f"verify with {sys.executable} -c '{code}' (120s check limit)")
    for backend, directory in (("whisper", whisper_dir), ("qwen", qwen_dir)):
        label = f"ASR / {backend} model files"
        if directory is None:
            print(f"[not checked] {label}: supply --{backend}-dir PATH")
            continue
        from .research_tools.transcription import _model_files
        try:
            _model_files(str(directory), backend)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            check(label, False, str(exc))
        else:
            check(label, True, "")
    print("ASR checks do not load weights or test inference.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--whisper-dir", type=Path, help="local MLX Whisper model directory")
    parser.add_argument("--qwen-dir", type=Path, help="local MLX Qwen3-ASR model directory")
    parser.add_argument("--install-missing", action="store_true",
                        help="attempt system tools, Tesseract language data, Chromium and compatible MLX packages")
    args = parser.parse_args()

    print(f"Python {platform.python_version()} / {platform.system()} {platform.machine()}")
    gaps = list(dependency_gaps(ROOT / "requirements.txt"))
    if gaps:
        parser.exit(1, "Missing or incompatible Python requirements: " + ", ".join(gaps) + "\n")
    if args.install_missing:
        install_missing()
    if subprocess.run([sys.executable, "-m", "pip", "check", "--no-cache-dir"]).returncode:
        return 1
    if probe(sys.executable, "-m", "src.research_tools.source_index", "--help") is None:
        parser.exit(1, "Cannot start src.research_tools.source_index. Check PDF/HTML dependencies.\n")
    print("[OK] Core Python dependencies and document index CLI")
    for program in ("ffmpeg", "ffprobe"):
        check(f"Media / {program}", probe(program, "-version") is not None,
              "install FFmpeg and add both programs to PATH")
    check_ocr()
    check_asr(args.whisper_dir, args.qwen_dir)
    check("PDF export / WeasyPrint", probe(sys.executable, "-c", "import weasyprint") is not None,
          "check native libraries including Pango")
    check("Playwright / full Chromium executable", chromium_installed(),
          "python -m playwright install chromium (headless-only installs are separate)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
