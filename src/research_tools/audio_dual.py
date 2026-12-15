"""One explicit Whisper/Qwen job with identity-checked, append-only stage recovery.

Sequential engines share one prepared WAV. No financial correction, listening
approval, company archive writes, automatic batch concurrency or video deletion.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import importlib
import json
from pathlib import Path
import re
import sys
from typing import Protocol
import uuid

from . import audio_pipeline, media, transcription
from .artifacts import read_bytes_checked, read_json_checked, write_bytes_new, write_json_new
from .media_common import check_output_path, file_identity, termination_signal


class ASRRuntime(Protocol):
    """Adapter owns runtime option validation and actual model-content binding.

    run writes a transcription_result.v1 with the exact canonical job, prepared
    audio identity, model_files, literal segments and pending review. It owns
    backend cancellation/timeout and model/input-change checks during recognition.
    runtime_id versions execution semantics; changed adapters need a new ID.
    """
    runtime_id: str

    def normalize_options(self, engine: str, options: dict) -> dict: ...
    def model_identity(self, engine: str, options: dict) -> dict: ...
    def run(self, job: dict, output: Path) -> dict: ...


class LocalMLXRuntime:
    """Existing local adapter; its platform requirements do not belong to the job coordinator."""
    runtime_id = "mlx_local.v1"

    def normalize_options(self, engine, options):
        if not isinstance(options, dict) or options.keys() - {
                "model_dir", "model_id", "model_revision", "language", "parameters", "timeout_seconds"}:
            raise ValueError("Local model options contain unsupported fields")
        parsed = transcription.validate_job({**options, "schema": transcription.SCHEMA, "backend": engine,
                    "audio_path": "unbound.wav", "audio_sha256": "0"*64})
        if engine == "whisper" and parsed["parameters"]["initial_prompt"] is not None:
            raise ValueError("Dual recognition requires Whisper initial_prompt=null")
        result = {k: v for k, v in parsed.items() if k not in ("schema", "backend", "audio_path", "audio_sha256")}
        model_path = Path(parsed["model_dir"])
        if model_path.is_symlink():
            raise ValueError("Model directory may not be a symlink")
        result["model_dir"] = str(model_path.resolve())
        return result

    def model_identity(self, engine, options):
        return transcription.model_identity(options["model_dir"], engine)

    def run(self, job, output):
        return transcription.run_job(job, output)


def load_runtime(spec):
    """Load an operator-selected adapter; jobs never supply executable imports."""
    if spec == "mlx":
        return LocalMLXRuntime()
    module_name, separator, factory_name = spec.partition(":")
    if (not separator or not all(part.isidentifier() for part in module_name.split("."))
            or not factory_name.isidentifier()):
        raise ValueError("Runtime must be mlx or a trusted module:factory")
    try:
        factory = getattr(importlib.import_module(module_name), factory_name)
    except (ImportError, AttributeError) as error:
        raise ValueError(f"Cannot load ASR runtime {spec}: {error}") from error
    if not callable(factory):
        raise ValueError("ASR runtime factory must be callable without arguments")
    runtime = factory()
    if (not isinstance(getattr(runtime, "runtime_id", None), str) or not runtime.runtime_id.strip()
            or any(not callable(getattr(runtime, name, None))
                   for name in ("normalize_options", "model_identity", "run"))):
        raise ValueError("ASR runtime must implement ASRRuntime with a nonempty runtime_id")
    return runtime


def validate_request(job, *, runtime=None):
    runtime = runtime if runtime is not None else LocalMLXRuntime()
    required = {"schema", "input", "input_sha256", "title", "source_description", "models"}
    optional = {"stream_index", "media_timeout_seconds", "runtime_id"}
    if not isinstance(job, dict) or required - job.keys() or job.keys() - required - optional:
        raise ValueError("Invalid audio_dual_job.v1 fields")
    if job["schema"] != "audio_dual_job.v1":
        raise ValueError("Expected audio_dual_job.v1")
    if not isinstance(runtime.runtime_id, str) or not runtime.runtime_id.strip() or job.get("runtime_id", runtime.runtime_id) != runtime.runtime_id:
        raise ValueError("Job runtime_id must match the explicitly supplied adapter")
    if not isinstance(job["input_sha256"], str) or not re.fullmatch(r"[0-9a-fA-F]{64}", job["input_sha256"]):
        raise ValueError("input_sha256 must be a SHA-256")
    for key in ("input", "title", "source_description"):
        if not isinstance(job[key], str) or not job[key].strip():
            raise ValueError(f"{key} must be nonempty")
    if not isinstance(job["models"], dict) or set(job["models"]) != {"whisper", "qwen"}:
        raise ValueError("Exactly whisper and qwen models must be explicit")
    models = {}
    for engine, options in job["models"].items():
        models[engine] = runtime.normalize_options(engine, options)
        if not isinstance(models[engine], dict) or models[engine].keys() & {"schema", "backend", "audio_path", "audio_sha256"}:
            raise ValueError("Adapter options must not override coordinator input binding")
    stream = job.get("stream_index")
    if stream is not None and (type(stream) is not int or stream < 0):
        raise ValueError("stream_index must be a nonnegative integer")
    timeout = job.get("media_timeout_seconds", 300)
    # Same timeout contract as the producer, checked before reserving output.
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 3600:
        raise ValueError("media_timeout_seconds must be in (0, 3600]")
    return {**job, "runtime_id": runtime.runtime_id, "input": str(Path(job["input"]).resolve(strict=True)),
            "input_sha256": job["input_sha256"].lower(), "models": models,
            "stream_index": stream, "media_timeout_seconds": timeout}


@contextmanager
def _workspace(path):
    requested = Path(path).absolute()
    if requested.is_symlink():
        raise ValueError("Workspace may not be a symlink")
    output = requested.resolve()
    # Reuse the owner output policy even for an existing workspace.
    check_output_path(output / (".probe-" + uuid.uuid4().hex))
    output.mkdir(parents=True, exist_ok=True)
    lock = output / ".dual.lock"
    if lock.is_symlink():
        raise ValueError("Lock may not be a symlink")
    with lock.open("a") as handle, termination_signal():
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("This dual workspace is already in use") from error
        try:
            yield output
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _new_attempt(parent):
    parent.mkdir(parents=True, exist_ok=True)
    indices = [int(p.name) for p in parent.iterdir() if p.name.isdigit()]
    attempt = parent / f"{max(indices, default=0)+1:05d}"
    attempt.mkdir()
    return attempt


def _checkpoint(attempt, value_path, files):
    write_json_new(attempt / "stage.json", {"schema": "audio_dual_stage.v1",
                   "value": str(value_path.resolve(strict=True)), "files": [file_identity(p) for p in files]})


def _reuse(parent):
    if not parent.exists():
        return None
    for attempt in sorted(parent.iterdir(), reverse=True):
        if not attempt.name.isdigit() or not (attempt / "stage.json").is_file():
            continue
        saved, _ = read_json_checked(attempt / "stage.json")
        if saved.get("schema") != "audio_dual_stage.v1" or not isinstance(saved.get("files"), list) or not saved["files"]:
            raise ValueError("Malformed stage checkpoint")
        paths = set()
        for identity in saved["files"]:
            path = Path(identity["path"]).resolve(strict=True)
            if not path.is_relative_to(attempt.resolve()):
                raise ValueError("Checkpoint artifact is outside its stage")
            actual = file_identity(path)
            if actual != identity:
                raise ValueError(f"Checkpoint artifact changed: {path}")
            paths.add(str(path))
        if saved["value"] not in paths:
            raise ValueError("Checkpoint value has no bound file identity")
        value, identity = read_json_checked(saved["value"])
        return value, identity
    return None


def _check_missing_stage(output, stage, engine=None):
    """An incomplete attempt can resume. A lost completed checkpoint needs reconciliation."""
    if stage == "prepare" and any(p.name.isdigit() and p.is_dir() for p in output.glob("*/asr/*")):
        raise ValueError("Missing preparation checkpoint referenced by ASR")
    if stage == "asr" and any(p.name.isdigit() and p.is_dir() for p in (output / engine / "export").glob("*")):
        raise ValueError("Missing ASR checkpoint referenced by export")
    for path in (output / "runs").glob("*.json"):
        prior, _ = read_json_checked(path)
        record = prior.get("engines", {}).get(engine, {})
        if (prior.get("prepared") if stage == "prepare" else record.get("export_receipt")):
            raise ValueError(f"Missing {stage} checkpoint referenced by {path.name}")


def _prepare(job, output):
    parent = output / "prepare"
    previous = _reuse(parent)
    if previous:
        receipt, identity = previous
        receipt, _ = media.read_receipt(identity["path"], expected_sha256=identity["sha256"], verify_output=True)
        if receipt["source"]["sha256"] != job["input_sha256"] or receipt["operation"] != "prepare":
            raise ValueError("Prepared stage does not match the request")
        if job["stream_index"] is not None and receipt["audio_stream_index"] != job["stream_index"]:
            raise ValueError("Prepared stage selected a different stream")
        return receipt, identity
    _check_missing_stage(output, 'prepare')
    attempt = _new_attempt(parent)
    receipt = media.prepare(job["input"], attempt / "media", expected_sha256=job["input_sha256"],
                            stream_index=job["stream_index"], timeout=job["media_timeout_seconds"])
    path = attempt / "media/receipt.json"
    receipt, identity = media.read_receipt(path, verify_output=True)
    _checkpoint(attempt, path, [path, Path(receipt["output_audio"]["path"])])
    return receipt, identity


def _retain(identity, destination):
    """Keep the exact checkpoint bytes, allowing identical retries only."""
    if not destination.exists():
        data, _ = read_bytes_checked(identity["path"], identity["sha256"])
        write_bytes_new(check_output_path(destination), data)
    actual = file_identity(destination)
    if destination.is_symlink() or actual["sha256"] != identity["sha256"]:
        raise ValueError(f"Retained evidence differs from checkpoint: {destination}")


def _engine(job, engine, output, prepared, receipt_identity, runtime, evidence_dir):
    audio = prepared["output_audio"]
    asr_job = {**job["models"][engine], "schema": transcription.SCHEMA,
               "backend": engine, "audio_path": audio["path"], "audio_sha256": audio["sha256"]}
    parent = output / engine / "asr"
    previous = _reuse(parent)
    if previous:
        result, identity = previous
    else:
        _check_missing_stage(output, "asr", engine)
        attempt = _new_attempt(parent)
        path = attempt / "asr.json"
        result = runtime.run(deepcopy(asr_job), path)
        saved, _ = read_json_checked(path)
        if saved != result or result.get("schema") != "transcription_result.v1" or result.get("job") != asr_job:
            raise ValueError("Adapter result does not match its written canonical job/result")
        if result["status"] == "failed":
            return {"status": "failed", "result": file_identity(path), "error": result.get("error")}
    if result.get("job") != asr_job or ((previous or type(runtime) is not LocalMLXRuntime)
            and result.get("model_files") != runtime.model_identity(engine, deepcopy(job["models"][engine]))):
        raise ValueError("ASR input/options/model changed; use a new workspace")
    if result.get("content_review") != "pending" or result.get("listening_review") != "pending":
        raise ValueError("Adapter may only return completed machine results with pending review")
    audio_pipeline.validate_result(result, {"value": prepared})
    if not previous:
        identity = file_identity(path)
        _checkpoint(attempt, path, [path])
    # An export failure or an interruption in the other engine must not lose this result.
    if evidence_dir is not None:
        _retain(identity, evidence_dir / f"{engine}.json")
    parent = output / engine / "export"
    previous = _reuse(parent)
    if previous:
        exported, export_identity = previous
        if exported.get("asr_input") != identity or exported.get("status") not in (
                "completed_unreviewed", "completed_with_diagnostics"):
            raise ValueError("Export checkpoint does not match ASR result")
        transcript, _ = read_json_checked(Path(export_identity["path"]).with_name("transcript.json"))
        if (transcript["title"] != job["title"] or transcript["source_description"]["text"] != job["source_description"]
                or transcript["media_receipt"]["identity"] != receipt_identity):
            raise ValueError("Export checkpoint does not match the request")
    else:
        _check_missing_stage(output, "export", engine)
        attempt = _new_attempt(parent)
        exported = audio_pipeline.export_products(identity["path"], attempt / "products",
                    expected_sha256=identity["sha256"], media_receipt_path=receipt_identity["path"],
                    title=job["title"], source_description=job["source_description"])
        path = attempt / "products/receipt.json"
        _checkpoint(attempt, path, [path, *[Path(f["path"]) for f in exported["files"]]])
        export_identity = file_identity(path)
    # Legacy exports could lose a diagnostic status when its issue list was empty.
    status = ("completed_with_diagnostics" if result["status"] == "completed_with_diagnostics"
              or result["diagnostics"] else exported["status"])
    return {"status": status, "result": identity, "export_receipt": export_identity}


def run_dual(job, output_dir, *, runtime: ASRRuntime | None = None, evidence_root=None):
    runtime = runtime if runtime is not None else LocalMLXRuntime()
    job = validate_request(job, runtime=runtime)
    if file_identity(job["input"])["sha256"] != job["input_sha256"]:
        raise ValueError("Input hash mismatch")
    with _workspace(output_dir) as output:
        request_path = output / "request.json"
        if request_path.exists():
            previous, request = read_json_checked(request_path)
            if previous != job:
                raise ValueError("Workspace request changed; use a new workspace")
            for path in (output / "runs").glob("*.json"):
                prior, _ = read_json_checked(path)
                if prior.get("request") != request:
                    raise ValueError("Workspace request changed since a previous run")
        else:
            if any(p.name != ".dual.lock" for p in output.iterdir()):
                raise ValueError("Unbound workspace is not empty")
            request = write_json_new(request_path, job)
        report = {"schema": "audio_dual_receipt.v1", "request": request,
                  "status": "failed", "engines": {}, "comparison_review": "pending",
                  "content_review": "pending", "listening_review": "pending",
                  "started_at": datetime.now(timezone.utc).isoformat()}
        interrupted = False
        try:
            prepared, receipt_identity = _prepare(job, output)
            report["prepared"] = receipt_identity
            evidence_dir = None
            if evidence_root is not None:
                evidence_dir = (Path(evidence_root) / receipt_identity["sha256"]).resolve()
                if evidence_dir.is_relative_to(output) or output.is_relative_to(evidence_dir):
                    raise ValueError("Evidence and temporary workspace must be separate")
                _retain(request, evidence_dir / "request.json")
                _retain(receipt_identity, evidence_dir / "media.json")
                report["evidence_dir"] = str(evidence_dir)
            for engine in ("whisper", "qwen"):
                try:
                    report["engines"][engine] = _engine(job, engine, output, prepared, receipt_identity, runtime, evidence_dir)
                except Exception as error:
                    report["engines"][engine] = {"status": "failed", "error": f"{type(error).__name__}: {error}"}
            statuses = [r["status"] for r in report["engines"].values()]
            if "failed" not in statuses:
                report["status"] = "completed_with_diagnostics" if "completed_with_diagnostics" in statuses else "completed_unreviewed"
        except KeyboardInterrupt:
            report["status"] = "interrupted"
            interrupted = True
        except Exception as error:
            report["error"] = f"{type(error).__name__}: {error}"
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        saved = write_json_new(output / "runs" / (uuid.uuid4().hex + ".json"), report)
        if interrupted:
            raise KeyboardInterrupt
        return {**report, "receipt": saved}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--job", required=True); p.add_argument("--output", required=True)
    p.add_argument("--evidence-root", help="Separate directory for verified machine results and input identities")
    p.add_argument("--runtime", default="mlx",
                   help="mlx (Apple Silicon), or a trusted module:factory implementing ASRRuntime")
    a = p.parse_args(argv)
    try:
        runtime = load_runtime(a.runtime)
        job, _ = read_json_checked(a.job)
        result = run_dual(job, a.output, runtime=runtime, evidence_root=a.evidence_root)
        print(json.dumps({k: result[k] for k in ("status", "receipt", "evidence_dir") if k in result}))
        return 2 if result["status"] == "failed" else (1 if result["status"] == "completed_with_diagnostics" else 0)
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, TypeError, KeyError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
