"""Bounded dispatch of explicit audio_dual jobs; single-job runners own ASR and recovery.

No company discovery, model/hardware defaults, content approval or archive writes.
The default runner is audio_dual's local CLI; another runtime may provide an
explicit argv runner accepting --job and --output with the same exit convention.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from .artifacts import read_json_checked, write_json_new
from .media_common import register_child, check_output_path


def _worker_limit(output, workers):
    """Operator override for this batch only. Never raise its original ceiling."""
    path = output / "workers.limit"
    if not path.exists():
        return workers
    if not path.is_file() or path.is_symlink():
        raise ValueError("workers.limit must be a regular file")
    value = path.read_text(encoding="ascii").strip()
    if not value.isdecimal() or not 1 <= int(value) <= workers:
        raise ValueError(f"workers.limit must be an integer in 1..{workers}")
    return int(value)


def run_batch(request, output_dir):
    if (not isinstance(request, dict) or set(request) - {"schema", "jobs", "workers", "runner"}
            or request.get("schema") != "audio_dual_batch.v1"):
        raise ValueError("Expected audio_dual_batch.v1")
    workers = request.get("workers")
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be an explicit positive integer")
    jobs = request.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise ValueError("Provide a nonempty explicit job list")
    runner = request.get("runner", [sys.executable, "-m", "src.research_tools.audio_dual"])
    if not isinstance(runner, list) or not runner or any(not isinstance(x, str) or not x for x in runner):
        raise ValueError("runner must be a nonempty argv list")
    output = check_output_path(output_dir).resolve()
    bound, workspaces = [], []
    for item in jobs:
        if not isinstance(item, dict) or set(item) != {"job", "sha256", "workspace"}:
            raise ValueError("Each item must contain job, sha256 and workspace")
        if not isinstance(item["sha256"], str) or not item["sha256"]:
            raise ValueError("Each job must have an expected SHA-256")
        if not all(isinstance(item[k], str) and Path(item[k]).is_absolute() for k in ("job", "workspace")):
            raise ValueError("job and workspace paths must be absolute")
        workspace = Path(item["workspace"])
        if workspace.is_symlink():
            raise ValueError("Workspace may not be a symlink")
        workspace = workspace.resolve()
        if any(workspace.is_relative_to(p) or p.is_relative_to(workspace) for p in [output, *workspaces]):
            raise ValueError("Workspaces and batch output must be distinct, non-nested directories")
        check_output_path(workspace / ".batch-output-check")
        job, identity = read_json_checked(item["job"], item["sha256"])
        if not isinstance(job, dict) or job.get("schema") != "audio_dual_job.v1":
            raise ValueError("Batch inputs must be audio_dual_job.v1 jobs")
        workspaces.append(workspace)
        bound.append((job, identity, workspace))
    output.mkdir(parents=True, mode=0o700)
    rows = []
    for index, (job, identity, workspace) in enumerate(bound):
        snapshot = write_json_new(output / f"job-{index:05d}.json", job)
        rows.append({"index": index, "input": identity, "job_snapshot": snapshot,
                     "workspace": str(workspace), "process_status": "not_started"})
    write_json_new(output / "request.json", request)
    active, next_index, outcome = {}, 0, "aborted"
    try:
        while next_index < len(rows) or active:
            while next_index < len(rows) and len(active) < workers:
                try:
                    limit = _worker_limit(output, workers)
                except (ValueError, OSError):
                    if active:
                        break  # Drain existing runners before reporting a bad limit.
                    raise
                if len(active) >= limit:
                    break
                row = rows[next_index]
                next_index += 1
                command = [*runner, "--job", row["job_snapshot"]["path"], "--output", row["workspace"]]
                row.update(command=command, worker_limit=limit, started_at=time.time(), process_status="running")
                log = output / f"job-{row['index']:05d}.log"
                row["log"] = str(log)
                try:
                    with log.open("xb") as stream, register_child():
                        active[row["index"]] = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2],
                            stdout=stream, stderr=subprocess.STDOUT, start_new_session=(os.name == "posix"))
                except OSError as error:
                    row.update(process_status="launch_failed", error=str(error), finished_at=time.time())
                    write_json_new(output / f"result-{row['index']:05d}.json", row)
            for index, child in list(active.items()):
                code = child.poll()
                if code is not None:
                    row = rows[index]
                    row.update(process_status="exited", exit_code=code, finished_at=time.time())
                    del active[index]
                    write_json_new(output / f"result-{index:05d}.json", row)
            if active:
                time.sleep(0.05)
        outcome = "finished"
    except KeyboardInterrupt:
        outcome = "interrupted"
        raise
    finally:
        # SIGTERM reaches the single-job runner, which owns worker cancellation.
        # Never signal unrelated jobs by executable name or a machine-wide pattern.
        for child in active.values():
            if child.poll() is None:
                child.terminate()
        for index, child in active.items():
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            row = rows[index]
            row.update(process_status=outcome, exit_code=child.returncode, finished_at=time.time())
        report = {"schema": "audio_dual_batch_receipt.v1", "process_status": outcome,
                  "workers": workers, "jobs": rows, "content_review": "pending", "listening_review": "pending",
                  "limits": ["process_exit_is_not_transcription_or_review_acceptance",
                             "read_single_job_receipts_for_stage_results_and_identity",
                             "runner_owns_runtime_support_recovery_and_child_cleanup"]}
        # Stop all owned processes before writing; a full disk must not leave
        # later jobs running or mask the original error/interrupt.
        propagating_error = sys.exc_info()[0] is not None
        try:
            for index in active:
                write_json_new(output / f"result-{index:05d}.json", rows[index])
            write_json_new(output / "receipt.json", report)
        except OSError:
            if not propagating_error:
                raise
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    previous = signal.getsignal(signal.SIGTERM)
    def stop(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    try:
        request, _ = read_json_checked(args.request)
        result = run_batch(request, args.output)
        codes = [row.get("exit_code", 2) for row in result["jobs"]]
        print(json.dumps({"receipt": str(Path(args.output).resolve() / "receipt.json"), "exit_codes": codes}))
        return 2 if any(code not in (0, 1) for code in codes) else (1 if 1 in codes else 0)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
