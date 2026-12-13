"""Image OCR observations only: no numeric, period, table or financial inference."""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

from PIL import Image

from .artifacts import (new_workpaper_directory, read_bytes_checked, sha256_bytes, strict_json_loads,
                        write_bytes_new, write_json_new)


TESSDATA = Path(__file__).resolve().parents[2] / ".venv" / "share" / "dayu-tessdata"
LANGUAGES = ("eng", "chi_sim", "chi_tra")


def tesseract_executable():
    if sys.platform == "win32" and not shutil.which("tesseract"):
        for key in ("ProgramFiles", "LOCALAPPDATA"):
            if key in os.environ:
                exe = Path(os.environ[key]) / "Tesseract-OCR" / "tesseract.exe"
                if exe.is_file():
                    return str(exe)
    return "tesseract"


def tessdata_options(language):
    # A local bundle contains no Tesseract config scripts or additional languages.
    if (not os.environ.get("TESSDATA_PREFIX") and set(language.split("+")) <= set(LANGUAGES)
            and all((TESSDATA / f"{lang}.traineddata").is_file() for lang in LANGUAGES)):
        return ["--tessdata-dir", str(TESSDATA)]
    return []


def parse_tesseract_tsv(text):
    """Literal TSV, NOT CSV quoting. Return level-5 words including confidence 0."""
    reader = csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)
    required = {"level", "page_num", "block_num", "par_num", "line_num", "word_num",
                "left", "top", "width", "height", "conf", "text"}
    if not reader.fieldnames or len(reader.fieldnames) != len(required) or set(reader.fieldnames) != required:
        raise ValueError("Invalid Tesseract TSV header")
    words = []
    for number, row in enumerate(reader, 2):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"Malformed TSV row {number}")
        try:
            level = int(row["level"])
            if not 1 <= level <= 5:
                raise ValueError("Invalid level")
            if level != 5:
                continue
            left, top, width, height = (int(row[k]) for k in ("left", "top", "width", "height"))
            confidence = float(row["conf"])
            if min(left, top, width, height) < 0 or not math.isfinite(confidence) or not 0 <= confidence <= 100:
                raise ValueError("Invalid word geometry/confidence")
            words.append({"text": row["text"], "confidence": confidence,
                          "bbox": [left, top, left + width, top + height],
                          "group": {k: int(row[k]) for k in
                                    ("page_num", "block_num", "par_num", "line_num", "word_num")}})
        except ValueError as error:
            raise ValueError(f"Invalid TSV row {number}: {error}") from error
    return words


def _vision_worker(path, languages):
    # Direct framework use is needed to disable language correction and preserve errors.
    import Foundation
    import Quartz
    import Vision
    import objc
    with objc.autorelease_pool():
        data = Path(path).read_bytes()
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(False)
        request.setRecognitionLanguages_(languages)
        request.setMinimumTextHeight_(0.002)
        image_source = Quartz.CGImageSourceCreateWithData(
            Foundation.NSData.dataWithBytes_length_(data, len(data)), None)
        image = Quartz.CGImageSourceCreateImageAtIndex(image_source, 0, None)
        # A native empty dictionary avoids PyObjC 13's missing-key exception
        # when Vision queries absent options through a Python dict bridge.
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
            image, Foundation.NSDictionary.dictionary())
        okay, error = handler.performRequests_error_([request], None)
        if not okay or error is not None:
            raise RuntimeError(str(error))
        observations = []
        for observation in request.results() or []:
            box = observation.boundingBox()
            candidates = observation.topCandidates_(3)
            observations.append({"bbox_bottom_left_normalized": [box.origin.x, box.origin.y,
                                  box.size.width, box.size.height],
                                 "candidates": [{"text": c.string(), "confidence": c.confidence()}
                                                for c in candidates]})
        return {"revision": request.revision(), "observations": observations}


def vision_words(raw, width, height):
    """Convert Vision's normalized bottom-left rectangle to top-left pixel xyxy."""
    words = []
    if not isinstance(raw, dict) or not isinstance(raw.get("observations"), list):
        raise ValueError("Invalid Vision observations")
    for observation in raw["observations"]:
        if not isinstance(observation, dict) or not isinstance(observation.get("bbox_bottom_left_normalized"), list):
            raise ValueError("Invalid Vision observation")
        x, y, w, h = observation["bbox_bottom_left_normalized"]
        candidates = observation.get("candidates")
        if (not isinstance(candidates,list) or not candidates or
                not all(type(v) in (int,float) and 0 <= v <= 1 for v in (x,y,w,h)) or
                not w or not h or x+w > 1.000001 or y+h > 1.000001 or
                any(not isinstance(c,dict) or not isinstance(c.get("text"),str)
                    or type(c.get("confidence")) not in (int,float) or not 0 <= c["confidence"] <= 1
                    for c in candidates)):
            raise ValueError("Invalid Vision observation")
        words.append({"text": candidates[0]["text"], "confidence": candidates[0]["confidence"],
                      "candidates": candidates, "bbox": [x * width, (1-y-h) * height,
                                                           (x+w) * width, (1-y) * height]})
    return words


def run_ocr(inputs, output_dir, *, engines=("tesseract",), language="eng",
            vision_languages=("en-US",), psm=11, timeout=90):
    """Run explicit images sequentially; preserve each engine output and failure."""
    inputs, engines = list(inputs), list(engines)
    if not inputs or not engines or len(set(engines)) != len(engines) or set(engines) - {"tesseract", "vision"}:
        raise ValueError("Provide images and unique supported engines")
    if "vision" in engines and sys.platform != "darwin":
        raise ValueError("Apple Vision is optional and requires macOS; use tesseract on this platform")
    if type(psm) is not int or not 3 <= psm <= 13 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("PSM must be 3..13 and timeout positive")
    if not language or not vision_languages or any(not v for v in vision_languages):
        raise ValueError("Recognition languages must be explicit")
    output = new_workpaper_directory(output_dir)
    report = {"tool": "research_tools.ocr", "maturity": "trial_candidate",
              "scope": "mechanical_observations_only", "visual_review": "pending",
              "code_sha256": sha256_bytes(Path(__file__).read_bytes()),
              "parameters": {"engines": engines, "language": language, "vision_languages": list(vision_languages),
                             "psm": psm, "timeout_seconds": timeout, "language_correction_vision": False},
              "coordinate_system": "top-left pixels, [left, top, right, bottom]; input pixels unchanged",
              "confidence_scales": {"tesseract": "0..100", "vision": "0..1; not cross-engine comparable"},
              "runtime": {"python": platform.python_version(), "platform": platform.platform()},
              "items": [], "limitations": ["OCR agreement and confidence do not establish correctness.",
                  "Caller must verify source identity, crop context, table axes, periods, units and values.",
                  "No image scaling/rotation, semantic parsing or cross-run result reuse."]}
    if "tesseract" in engines:
        try:
            version = subprocess.run([tesseract_executable(), "--version"], capture_output=True, timeout=timeout, check=True)
            lines = version.stdout.decode("utf-8", "replace").strip().splitlines()
            if lines:
                report["runtime"]["tesseract"] = lines[0]
            else:
                report["runtime"]["tesseract_error"] = "Empty version output"
        except (OSError, subprocess.SubprocessError) as error:
            report["runtime"]["tesseract_error"] = str(error)
    for index, source in enumerate(inputs):
        item = {"input": str(source), "runs": []}
        report["items"].append(item)
        try:
            data, identity = read_bytes_checked(source)
            item["identity"] = identity
            with Image.open(io.BytesIO(data)) as img:
                if getattr(img, "n_frames", 1) != 1 or img.getexif().get(274, 1) != 1:
                    raise ValueError("Use an explicitly prepared single-frame, orientation-1 image")
                width, height = img.size
                img.load()
            item["dimensions"] = [width, height]
            # Engines read the captured bytes, never reopen a moving source file.
            with tempfile.TemporaryDirectory() as temporary:
                snapshot = Path(temporary) / "input.image"
                snapshot.write_bytes(data)
                for engine in engines:
                    run = {"engine": engine}
                    item["runs"].append(run)
                    prefix = f"{index:04d}-{engine}"
                    if engine == "tesseract":
                        data_options = tessdata_options(language)
                        output_options = ["-c", "tessedit_create_tsv=1"] if data_options else ["tsv"]
                        command = [tesseract_executable(), str(snapshot), "stdout", "-l", language,
                                   "--psm", str(psm), *data_options, *output_options]
                    else:
                        command = [sys.executable, "-m", "src.research_tools.ocr", "_vision", str(snapshot),
                                   json.dumps(list(vision_languages))]
                    run["command"] = command
                    try:
                        process = subprocess.run(command, capture_output=True, timeout=timeout,
                            cwd=Path(__file__).resolve().parents[2], env={**os.environ, "OMP_THREAD_LIMIT": "1"})
                        run["exit_code"] = process.returncode
                        run["raw_output"] = write_bytes_new(output / (prefix + (".tsv" if engine == "tesseract" else ".json")), process.stdout)
                        run["stderr"] = write_bytes_new(output / (prefix + ".stderr.txt"), process.stderr)
                        if process.returncode:
                            raise RuntimeError(f"{engine} exit {process.returncode}; see stderr")
                        if engine == "tesseract":
                            words = parse_tesseract_tsv(process.stdout.decode("utf-8"))
                            if any(w["bbox"][2] > width or w["bbox"][3] > height for w in words):
                                raise ValueError("Tesseract box outside image")
                        else:
                            raw = strict_json_loads(process.stdout)
                            words = vision_words(raw, width, height)
                            run["vision_revision"] = raw["revision"]
                        run.update(status="recognized" if any(w["text"].strip() for w in words) else "empty",
                                   observations=words)
                        if engine == "tesseract" and b"failed loading language" in process.stderr.lower():
                            run.update(status="error", error="Requested OCR language unavailable; see stderr")
                    except subprocess.TimeoutExpired as error:
                        run.update(status="error", error=f"{engine} timeout after {timeout} seconds")
                        run["partial_stdout"] = write_bytes_new(output / (prefix + ".partial.stdout"), error.stdout or b"")
                        run["partial_stderr"] = write_bytes_new(output / (prefix + ".partial.stderr"), error.stderr or b"")
                    except (OSError, ValueError, RuntimeError, KeyError, csv.Error) as error:
                        run.update(status="error", error=str(error))
            item["status"] = "recognized" if all(r["status"] == "recognized" for r in item["runs"]) else "needs_review"
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            item.update(status="error", error=str(error))
        write_json_new(output / f"{index:04d}-result.json", item)
    report["needs_review"] = sum(item["status"] != "recognized" for item in report["items"])
    write_json_new(output / "report.json", report)
    return report


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "_vision":
        print(json.dumps(_vision_worker(argv[1], json.loads(argv[2])), ensure_ascii=False))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, action="append", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--engine", action="append", choices=("tesseract", "vision"),
                        help="default: tesseract; vision is an optional macOS engine")
    parser.add_argument("--language", default="eng")
    parser.add_argument("--vision-language", action="append")
    parser.add_argument("--psm", type=int, default=11)
    parser.add_argument("--timeout", type=float, default=90)
    args = parser.parse_args(argv)
    try:
        report = run_ocr(args.input, args.output_dir, engines=args.engine or ["tesseract"], language=args.language,
                         vision_languages=args.vision_language or ["en-US"], psm=args.psm, timeout=args.timeout)
        print(json.dumps({"report": str(args.output_dir / "report.json"), "images": len(report["items"]),
                          "needs_review": report["needs_review"], "visual_review": "pending"}, ensure_ascii=False))
        return 1 if report["needs_review"] else 0
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
