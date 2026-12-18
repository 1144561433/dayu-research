"""Explicit local ASR execution and timestamp diagnostics (trial tools).

The input is a prepared PCM16 mono 16 kHz WAV. Each invocation starts a fresh
interpreter so backend path caches cannot reuse stale model weights. Outputs
remain machine transcripts: neither word accuracy nor listening is certified.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import wave

from .artifacts import read_json_checked, strict_json_loads, write_json_new
from .media_common import register_child, check_output_path, file_identity, snapshot_file, termination_signal


SCHEMA = "transcription_job.v1"
_JOB_REQUIRED = {"schema", "audio_path", "audio_sha256", "backend", "model_dir",
                 "model_id", "model_revision", "language"}
_JOB_OPTIONAL = {"parameters", "timeout_seconds"}
_WHISPER_DEFAULTS = {"initial_prompt": None, "temperature": 0.0,
                     "condition_on_previous_text": False, "word_timestamps": True}
_PARAKEET_DEFAULTS = {"chunk_duration": 120.0, "overlap_duration": 15.0,
                      "max_words": 40, "max_duration": 20.0, "silence_gap": 2.0}
_QWEN_DEFAULTS = {"chunk_duration": 30.0, "max_tokens": 8192, "temperature": 0.0}
_BACKEND_DEFAULTS = {"whisper": _WHISPER_DEFAULTS, "parakeet": _PARAKEET_DEFAULTS,
                     "qwen": _QWEN_DEFAULTS}


def _number(value, name, low=None, high=None, *, include_low=True):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if low is not None and (value < low if include_low else value <= low):
        raise ValueError(f"{name} is below its allowed range")
    if high is not None and value > high:
        raise ValueError(f"{name} is above its allowed range")
    return value


def validate_job(job: dict) -> dict:
    """Validate a narrow job contract; no model is loaded or downloaded here."""
    if not isinstance(job, dict):
        raise ValueError("job must be an object")
    missing = _JOB_REQUIRED - job.keys()
    unknown = job.keys() - _JOB_REQUIRED - _JOB_OPTIONAL
    if missing or unknown:
        raise ValueError(f"job fields missing={sorted(missing)} unknown={sorted(unknown)}")
    if job["schema"] != SCHEMA or job["backend"] not in _BACKEND_DEFAULTS:
        raise ValueError("unsupported schema or backend")
    for key in ("audio_path", "model_dir", "model_id", "model_revision", "language"):
        if not isinstance(job[key], str) or not job[key].strip():
            raise ValueError(f"{key} must be a nonempty string")
    if not isinstance(job["audio_sha256"], str) or not re.fullmatch(r"[0-9a-fA-F]{64}", job["audio_sha256"]):
        raise ValueError("audio_sha256 must contain 64 hexadecimal characters")
    language = job["language"]
    if language != "auto" and not re.fullmatch(r"[a-z]{2,3}", language):
        raise ValueError("language must be auto or an explicit lowercase language code")
    if job["backend"] == "parakeet" and language != "auto":
        raise ValueError("Parakeet has no language override; language must be auto")
    defaults = _BACKEND_DEFAULTS[job["backend"]]
    supplied = job.get("parameters", {})
    if not isinstance(supplied, dict) or supplied.keys() - defaults.keys():
        raise ValueError("parameters must use only the selected backend's supported fields")
    params = {**defaults, **supplied}
    if job["backend"] == "whisper":
        if params["initial_prompt"] is not None and not isinstance(params["initial_prompt"], str):
            raise ValueError("initial_prompt must be a string or null")
        for key in ("condition_on_previous_text", "word_timestamps"):
            if not isinstance(params[key], bool):
                raise ValueError(f"{key} must be boolean")
        _number(params["temperature"], "temperature", 0, 1)
    elif job["backend"] == "qwen":
        _number(params["chunk_duration"], "chunk_duration", 1, 30)
        _number(params["temperature"], "temperature", 0, 1)
        if type(params["max_tokens"]) is not int or not 1 <= params["max_tokens"] <= 8192:
            raise ValueError("max_tokens must be an integer in 1..8192")
    else:
        for key in ("chunk_duration", "max_duration"):
            _number(params[key], key, 0, 3600, include_low=False)
        _number(params["overlap_duration"], "overlap_duration", 0)
        if params["overlap_duration"] >= params["chunk_duration"]:
            raise ValueError("overlap_duration must be smaller than chunk_duration")
        _number(params["silence_gap"], "silence_gap", 0, 3600)
        if type(params["max_words"]) is not int or not 1 <= params["max_words"] <= 10000:
            raise ValueError("max_words must be an integer in 1..10000")
    timeout = _number(job.get("timeout_seconds", 3600), "timeout_seconds", 0, 86400, include_low=False)
    return {**job, "audio_sha256": job["audio_sha256"].lower(), "parameters": params,
            "timeout_seconds": timeout}


def _wav_info(path: Path) -> dict:
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (16000, 1, 2, "NONE"):
            raise ValueError("audio must be uncompressed PCM16 mono 16000 Hz WAV; prepare it first")
        declared = wav.getnframes()
        actual_bytes = 0
        while block := wav.readframes(65536):
            actual_bytes += len(block)
        if declared == 0 or actual_bytes != declared * 2:
            raise ValueError("empty or truncated WAV sample data")
        return {"sample_rate": 16000, "channels": 1, "sample_width_bytes": 2,
                "sample_count": declared, "duration_seconds": declared / 16000}


def _model_files(directory: str, backend: str):
    if backend not in _BACKEND_DEFAULTS:
        raise ValueError("Unsupported model backend")
    path = Path(directory).absolute()
    if path.is_symlink():
        raise ValueError("model directory may not use symlinks")
    if not path.is_dir():
        raise ValueError("model_dir must be an existing local directory or match the first-run settings in AUDIO.md")
    path = path.resolve(strict=True)
    files = {}
    for item in sorted(path.rglob("*")):
        if item.is_symlink():
            raise ValueError("model directory may not contain symlinks")
        if item.is_dir():
            continue
        if not item.is_file():
            raise ValueError("model directory contains a non-regular entry")
        files[str(item.relative_to(path))] = item
    if "config.json" not in files:
        raise ValueError("model directory has no config.json")
    config, _ = read_json_checked(path / "config.json")
    if not isinstance(config, dict):
        raise ValueError("model config.json must be an object")
    weights = {"weights.safetensors", "weights.npz"} if backend == "whisper" else {"model.safetensors"}
    if backend == "qwen":
        if config.get("model_type") != "qwen3_asr":
            raise ValueError("Qwen backend requires a local MLX qwen3_asr model")
        index = path / "model.safetensors.index.json"
        if index.is_file():
            manifest, _ = read_json_checked(index)
            names = manifest.get("weight_map") if isinstance(manifest, dict) else None
            if not isinstance(names, dict) or not all(isinstance(v, str) and v.endswith(".safetensors")
                                                      for v in names.values()):
                raise ValueError("Invalid Qwen model weight map")
            weights = set(names.values())
            if not weights or not weights <= files.keys():
                raise ValueError("Qwen model index references missing weight files")
    present = weights.intersection(files)
    if not present or any(not files[name].stat().st_size for name in present):
        raise ValueError("model directory has no weights for the selected backend")
    return path, files


_MODEL_ROOT = Path(__file__).resolve().parents[2] / "orch" / "models"


def _check_mlx(backend):
    import platform

    if sys.platform != "darwin" or platform.machine().lower() != "arm64":
        raise ValueError("Automatic MLX downloads require Apple Silicon macOS")
    engine = "import mlx_whisper" if backend == "whisper" else "from mlx_audio.stt.utils import load_model"
    code = f"import mlx.core as mx; {engine}; raise SystemExit(not mx.metal.is_available())"
    try:
        result = subprocess.run([sys.executable, "-c", code], timeout=120, capture_output=True)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("MLX preflight timed out before downloading ASR models") from exc
    if result.returncode:
        raise ValueError("Check MLX and Metal before downloading ASR models")


def _ensure_model(job):
    """Only new ASR execution can fetch a pinned, missing model. Never repair user files."""
    target = Path(job["model_dir"])
    if target.exists() or target.is_symlink():
        return
    backend = job["backend"]
    models, _ = read_json_checked(Path(__file__).with_name("asr_models.json"))
    spec = models.get(backend)
    if (not spec or target.resolve() != _MODEL_ROOT / spec["directory"]
            or (job["model_id"], job["model_revision"]) != (spec["id"], spec["revision"])):
        raise ValueError("Missing local model. For automatic downloads use the exact AUDIO.md settings.")
    if os.getenv("HF_HUB_OFFLINE", "").upper() in {"1", "ON", "YES", "TRUE"}:
        raise ValueError("Missing local model and HF_HUB_OFFLINE is enabled")
    _check_mlx(backend)
    from huggingface_hub import snapshot_download

    from schemas.file_transactions import lock_ex

    target = _MODEL_ROOT / spec["directory"]
    _MODEL_ROOT.mkdir(parents=True, exist_ok=True)
    with (_MODEL_ROOT / f".{target.name}.lock").open("a") as lock:
        lock_ex(lock)
        if target.exists() or target.is_symlink():
            return
        with tempfile.TemporaryDirectory(dir=_MODEL_ROOT) as tmp:
            staging = Path(tmp) / "download"
            clean = Path(tmp) / "model"
            clean.mkdir()
            print(f"Downloading {spec['id']} at {spec['revision']} to {target}", file=sys.stderr)
            try:
                snapshot_download(repo_id=spec["id"], revision=spec["revision"], token=False,
                                  local_dir=staging, allow_patterns=list(spec["sha256"]))
            except Exception as exc:
                raise OSError(f"Cannot fetch {spec['id']}: {exc}") from exc
            for name, expected in spec["sha256"].items():
                item = staging / name
                if item.is_symlink() or file_identity(item)["sha256"] != expected:
                    raise ValueError(f"Invalid downloaded model file: {name}")
                item.rename(clean / name)
            _model_files(str(clean), backend)
            if target.exists() or target.is_symlink():
                raise FileExistsError(target)
            clean.rename(target)


def model_identity(directory: str, backend: str) -> dict:
    """Content identity for execution/reuse; labels and mtimes are insufficient."""
    path, files = _model_files(directory, backend)
    return {"path": str(path), "files": {name: {k: ident[k] for k in ("sha256", "bytes")}
            for name, item in files.items() for ident in [file_identity(item)]}}


# Existing internal callers/tests retain their entry; one owner computes identity.
_model_identity = model_identity


def check_segments(segments: list, duration_seconds: float) -> dict:
    """Diagnose literal timestamps; timestamp gaps do not imply missing speech."""
    duration = _number(duration_seconds, "duration_seconds", 0, include_low=False)
    if not isinstance(segments, list):
        raise ValueError("segments must be an array")
    diagnostics = []
    valid = []
    previous_start = None
    seen = set()
    if not segments:
        diagnostics.append({"code": "no_segments"})
    for i, segment in enumerate(segments):
        if not isinstance(segment, dict):
            diagnostics.append({"code": "invalid_segment_object", "index": i})
            continue
        text = segment.get("text")
        if not isinstance(text, str) or not text.strip():
            diagnostics.append({"code": "empty_or_invalid_segment_text", "index": i})
        start, end = segment.get("start"), segment.get("end")
        try:
            _number(start, "start")
            _number(end, "end")
        except ValueError:
            diagnostics.append({"code": "invalid_segment_time", "index": i})
            continue
        if previous_start is not None and start < previous_start:
            diagnostics.append({"code": "out_of_order_segment", "index": i})
        previous_start = start
        if start < 0 or end <= start or end > duration:
            diagnostics.append({"code": "segment_time_out_of_range", "index": i,
                                "start": start, "end": end})
            continue
        literal = (start, end, text if isinstance(text, str) else None)
        if literal in seen:
            diagnostics.append({"code": "duplicate_segment", "index": i})
        seen.add(literal)
        valid.append((start, end, i))
    cursor = 0.0
    gaps = []
    covered = 0.0
    for start, end, index in sorted(valid):
        if start > cursor:
            gaps.append([cursor, start])
        elif start < cursor:
            diagnostics.append({"code": "overlapping_segment", "index": index})
        covered += max(0, end - max(start, cursor))
        cursor = max(cursor, end)
    if cursor < duration:
        gaps.append([cursor, duration])
    return {"diagnostics": diagnostics, "timestamp_coverage": {
        "duration_seconds": duration, "valid_interval_union_seconds": covered,
        "uncovered_intervals": gaps,
        "meaning": "ASR timestamp union only; gaps may be silence, music, or unrecognized speech",
        "speech_coverage_review": "pending"}}


def _normalize_result(raw: dict, backend: str, duration: float) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("backend result must be an object")
    key = "sentences" if backend == "parakeet" else "segments"
    segments = raw.get(key, [])
    report = check_segments(segments, duration)
    if not isinstance(raw.get("text"), str) or not raw["text"].strip():
        report["diagnostics"].append({"code": "empty_or_invalid_transcript_text"})
    if key not in raw:
        report["diagnostics"].append({"code": "backend_segment_field_missing", "field": key})
    if backend == "qwen":
        report["timestamp_basis"] = "audio_chunk_bounds_not_word_alignment"
    return {"segments": segments, **report}


def _json_default(value):
    # Backend dataclasses may contain numpy scalar confidences. Convert a scalar
    # to its JSON number, never replace unsupported values by a string.
    if type(value).__module__.startswith("numpy") and hasattr(value, "item"):
        return value.item()
    raise TypeError(f"backend produced an unsupported JSON value: {type(value).__name__}")


def _json_backend_result(result):
    """Encode non-JSON backend numbers without discarding the transcript.

    Null placeholders are accompanied by reversible path/value diagnostics.
    They do not repair timestamps: check_segments still rejects null times.
    """
    diagnostics = []

    def encode(value, path):
        if type(value).__module__.startswith("numpy"):
            value = _json_default(value)
        if isinstance(value, float) and not math.isfinite(value):
            diagnostics.append({"code": "backend_nonfinite_number", "path": path,
                                "original": repr(value), "representation": "null"})
            return None
        if isinstance(value, dict):
            return {key: encode(item, path + [key]) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [encode(item, path + [i]) for i, item in enumerate(value)]
        return value

    result = {**result, "raw_result": encode(result["raw_result"], ["raw_result"])}
    if diagnostics:
        result["serialization_diagnostics"] = diagnostics
    return strict_json_loads(json.dumps(result, ensure_ascii=False, allow_nan=False, default=_json_default))


def _run_backend(request: dict) -> dict:
    """Worker-only adapter; importing this module never imports MLX."""
    job, audio_path = validate_job(request["job"]), request["audio_snapshot"]
    # The private worker entry also checks local input shape: directly invoking
    # it cannot turn a URL/playlist into ffmpeg's input or a repo ID into a model.
    _wav_info(Path(audio_path))
    if file_identity(audio_path)["sha256"] != job["audio_sha256"]:
        raise ValueError("worker audio snapshot does not match the requested hash")
    # Parent binds model content before and after the worker. Here repeat only
    # local-path/config/weight-set validation, avoiding a third full weights hash.
    job["model_dir"] = str(_model_files(job["model_dir"], job["backend"])[0])
    params = job["parameters"]
    if job["backend"] == "whisper":
        import mlx_whisper
        result = mlx_whisper.transcribe(
            audio_path, path_or_hf_repo=job["model_dir"],
            language=None if job["language"] == "auto" else job["language"],
            task="transcribe", verbose=None, **params)
        effective = {**params, "language": None if job["language"] == "auto" else job["language"],
                     "task": "transcribe", "verbose": None}
        version = importlib.metadata.version("mlx-whisper")
    elif job["backend"] == "qwen":
        from mlx_audio.stt.utils import load_model
        model = load_model(job["model_dir"])
        language = None if job["language"] == "auto" else job["language"]
        effective = {**params, "language": language, "min_chunk_duration": 1.0,
                     "batch_size": 1, "verbose": False, "stream": False,
                     "system_prompt": None, "hotwords": None}
        result = asdict(model.generate(audio_path, **effective))
        version = importlib.metadata.version("mlx-audio")
    else:
        from parakeet_mlx import from_pretrained
        from parakeet_mlx.parakeet import DecodingConfig
        from parakeet_mlx.alignment import SentenceConfig
        model = from_pretrained(job["model_dir"])
        cfg = DecodingConfig(sentence=SentenceConfig(max_words=params["max_words"],
                             max_duration=params["max_duration"], silence_gap=params["silence_gap"]))
        result = asdict(model.transcribe(audio_path, decoding_config=cfg,
                         chunk_duration=params["chunk_duration"], overlap_duration=params["overlap_duration"]))
        effective = {"decoding_config": asdict(cfg), "chunk_duration": params["chunk_duration"],
                     "overlap_duration": params["overlap_duration"], "language_override": "not_supported"}
        version = importlib.metadata.version("parakeet-mlx")
    return {"raw_result": result, "backend_version": version, "effective_parameters": effective}


class WorkerError(RuntimeError):
    def __init__(self, detail):
        self.detail = detail
        super().__init__(detail["message"])


def _tail(path: Path) -> str:
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        stream.seek(max(0, stream.tell() - 16000))
        return stream.read().decode("utf-8", errors="replace")


def _stop_worker(child):
    """Stop the worker process group.

    Windows has neither process groups nor SIGKILL, so only the child handle
    can be terminated there.
    """
    if hasattr(os, "killpg") and hasattr(signal, "SIGKILL"):
        os.killpg(child.pid, signal.SIGKILL)
    else:
        child.kill()


@termination_signal()
def _call_worker(request: dict, timeout: float) -> dict:
    with tempfile.TemporaryDirectory(prefix="asr-worker-") as tmp:
        tmp = Path(tmp)
        req, response = tmp / "request.json", tmp / "response.json"
        write_json_new(req, request)
        command = [sys.executable, "-B", "-m", "src.research_tools.transcription", "_worker",
                   "--request", str(req), "--response", str(response)]
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
               "HF_HUB_DISABLE_TELEMETRY": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        # Set a stable import root, independently of the caller's working dir.
        root = Path(__file__).resolve().parents[2]
        out_log, err_log = tmp / "stdout.log", tmp / "stderr.log"
        with out_log.open("wb") as stdout, err_log.open("wb") as stderr:
            child = None
            try:
                with register_child():
                    child = subprocess.Popen(command, cwd=root, env=env, stdout=stdout, stderr=stderr,
                                             start_new_session=True)
                code = child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _stop_worker(child)
                child.wait()
                raise WorkerError({"message": "ASR worker timed out", "timeout_seconds": timeout,
                                   "returncode": child.returncode, "stderr_tail": _tail(err_log)})
            except BaseException:
                if child is not None and child.poll() is None:
                    _stop_worker(child)
                    child.wait()
                raise
        if code != 0:
            raise WorkerError({"message": "ASR worker failed", "returncode": code,
                               "stderr_tail": _tail(err_log), "stdout_tail": _tail(out_log)})
        if not response.is_file():
            raise WorkerError({"message": "ASR worker produced no response", "returncode": code})
        result, _ = read_json_checked(response)
        return result


def run_job(job: dict, output: str | Path) -> dict:
    """Write one new result. Preflight errors raise; execution errors save failed."""
    check_output_path(output)
    job = validate_job(job)
    with snapshot_file(job["audio_path"], job["audio_sha256"]) as (audio_path, source):
        info = _wav_info(audio_path)
        _ensure_model(job)
        model = _model_identity(job["model_dir"], job["backend"])
        job = {**job, "model_dir": model["path"]}
        envelope = {"schema": "transcription_result.v1", "status": "running",
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "source": source, "audio": info, "job": job, "model_files": model,
                    "model_labels": {"id": job["model_id"], "revision": job["model_revision"],
                                     "authority": "caller_supplied_labels; file hashes identify actual local bytes"},
                    "content_review": "pending", "listening_review": "pending",
                    "classification": "machine_transcript_derived_from_audio",
                    "limits": ["not_company_published_transcript", "speaker_not_inferred",
                               "timestamp_gaps_do_not_prove_missing_speech",
                               "auto_language_detection_requires_review" if job["language"] == "auto"
                               else "explicit_language_requires_source_confirmation"]}
        try:
            result = _call_worker({"job": job, "audio_snapshot": str(audio_path)}, job["timeout_seconds"])
            required = {"raw_result", "backend_version", "effective_parameters"}
            if (not isinstance(result, dict) or not required <= result.keys()
                    or result.keys() - required - {"serialization_diagnostics"}):
                raise ValueError("invalid worker response fields")
            envelope.update(result)
            # Do not certify a run if the weights/config set changed while used.
            if _model_identity(job["model_dir"], job["backend"]) != model:
                raise RuntimeError("model files changed during ASR execution")
            if file_identity(audio_path)["sha256"] != source["sha256"]:
                raise RuntimeError("audio snapshot changed during ASR execution")
            envelope.update(_normalize_result(result["raw_result"], job["backend"], info["duration_seconds"]))
            envelope["diagnostics"].extend(result.get("serialization_diagnostics", []))
            envelope["status"] = "completed_with_diagnostics" if envelope["diagnostics"] else "completed_unreviewed"
        except Exception as error:
            envelope["status"] = "failed"
            envelope["error"] = {"type": type(error).__name__, "message": str(error)}
            if isinstance(error, WorkerError):
                envelope["error"]["worker"] = error.detail
        envelope["finished_at"] = datetime.now(timezone.utc).isoformat()
        write_json_new(output, envelope)
        return envelope


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="execute one explicit local transcription job")
    run.add_argument("--job", required=True)
    run.add_argument("--output", required=True)
    check = commands.add_parser("check", help="diagnose supplied segment timestamps without ASR")
    check.add_argument("--segments", required=True)
    check.add_argument("--duration", type=float, required=True)
    check.add_argument("--output", required=True)
    worker = commands.add_parser("_worker", help=argparse.SUPPRESS)
    worker.add_argument("--request", required=True)
    worker.add_argument("--response", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "_worker":
            if os.environ.get("HF_HUB_OFFLINE") != "1":
                raise ValueError("worker requires offline execution")
            check_output_path(args.response)
            request, _ = read_json_checked(args.request)
            result = _run_backend(request)
            result = _json_backend_result(result)
            write_json_new(args.response, result)
            return 0
        if args.command == "run":
            job, _ = read_json_checked(args.job)
            result = run_job(job, args.output)
            print(json.dumps({"output": str(Path(args.output).absolute()), "status": result["status"]}))
            return 2 if result["status"] == "failed" else (1 if result["diagnostics"] else 0)
        check_output_path(args.output)
        segments, source = read_json_checked(args.segments)
        result = {"schema": "transcription_segment_check.v1", "source": source,
                  "content_review": "pending", "listening_review": "pending",
                  **check_segments(segments, args.duration)}
        write_json_new(args.output, result)
        return 1 if result["diagnostics"] else 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, KeyError, TypeError, EOFError, wave.Error) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
