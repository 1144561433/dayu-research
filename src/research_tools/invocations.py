"""Small opt-in CLI receipts. No retries, scheduling or approval state."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
import sys

from .artifacts import within_directory, _observe_byte_reads, read_bytes_checked, write_json_new


class _ReceiptPathConflict(Exception):
    """A receipt cannot safely be written at the selected path."""


class Invocation:
    def __init__(self, receipt_path):
        self.receipt_path = Path(receipt_path).resolve()
        self.inputs = []
        self.outputs = []
        self.published = {}

    def saved(self, identity):
        self.published[identity["path"]] = identity["sha256"]

    def protect_paths(self, paths):
        for path in paths:
            p = Path(path).resolve()
            if self.receipt_path.is_relative_to(p) or p.is_relative_to(self.receipt_path):
                raise _ReceiptPathConflict("Receipt must be separate from declared input and output paths")

    def expect_outputs(self, paths):
        self.protect_paths(paths)
        for path in paths:
            p = Path(path).absolute()
            self.outputs.append({"path": str(p), "preexisting": p.exists() or p.is_symlink()})

    def artifacts(self, completed):
        observed = []
        for item in self.outputs:
            row = dict(item)
            try:
                if item["preexisting"]:
                    row["state"] = "preexisting_not_attributed"
                elif not Path(item["path"]).exists():
                    row["state"] = "not_generated"
                elif str(Path(item["path"]).resolve()) not in self.published:
                    row["state"] = "unattributed"
                else:
                    _, identity = read_bytes_checked(item["path"])
                    if self.published.get(identity["path"]) == identity["sha256"]:
                        row.update(state="present", **identity)
                    else:
                        row["state"] = "changed_after_write"
            except (OSError, ValueError) as error:
                row.update(state="unreadable", error=str(error))
            observed.append(row)
        present = sum(r["state"] == "present" for r in observed)
        state = ("not_requested" if not observed else
                 "complete" if completed and present == len(observed) else
                 "partial" if present else "not_generated")
        return state, observed


def run_cli(entrypoint, argv, *, code_paths, completed_codes=(0,)):
    """Strip optional --receipt, then record the CLI including parse failures.

    Input identities are observed from actual byte snapshots before parsing.
    Output observations do not make partial files valid or preexisting files new.
    Without --receipt the original CLI's exceptions and output are unchanged.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    selected = [i for i, value in enumerate(args) if value == "--receipt" or value.startswith("--receipt=")]
    if not selected:
        return entrypoint(args, None)
    original = args[:]
    try:
        if len(selected) != 1:
            raise ValueError("Supply --receipt only once")
        index = selected[0]
        if args[index] == "--receipt":
            if index+1 >= len(args) or args[index+1].startswith("--"):
                raise ValueError("--receipt requires a new JSON path")
            path = Path(args[index+1]).absolute()
            del args[index:index+2]
        else:
            value = args.pop(index).partition("=")[2]
            if not value:
                raise ValueError("--receipt requires a new JSON path")
            path = Path(value).absolute()
        project = Path(__file__).resolve().parents[2]
        if any(within_directory(path.resolve(), project / name) for name in ("data", "1财报")):
            raise ValueError("Receipt must be a task artifact, not a formal data/source file")
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Receipt already exists: {path}")
        code = [read_bytes_checked(p)[1] for p in code_paths]
    except (OSError, ValueError) as error:
        print(f"receipt: {error}", file=sys.stderr)
        return 2
    record = Invocation(path)
    stdout, stderr = StringIO(), StringIO()
    start = datetime.now(timezone.utc).isoformat()
    exception = None
    receipt_conflict = False
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            with _observe_byte_reads(record.inputs.append):
                result = entrypoint(args, record)
        except _ReceiptPathConflict as error:
            result = 2
            receipt_conflict = True
            print(f"receipt: {error}", file=sys.stderr)
        except SystemExit as error:
            result = error.code if isinstance(error.code, int) else 2
        except (Exception, KeyboardInterrupt) as error:
            result = 130 if isinstance(error, KeyboardInterrupt) else 2
            exception = {"type": type(error).__name__, "message": str(error)}
            print(f"{type(error).__name__}: {error}", file=sys.stderr)
    out, err = stdout.getvalue(), stderr.getvalue()
    if receipt_conflict:
        print(out, end="")
        print(err, end="", file=sys.stderr)
        return result
    state, outputs = record.artifacts(result in completed_codes)
    try:
        write_json_new(path, {"argv": original, "started_at": start,
                             "finished_at": datetime.now(timezone.utc).isoformat(),
                             "code": code, "inputs": record.inputs,
                             "exit_code": result, "stdout": out, "stderr": err,
                             "exception": exception, "artifact_state": state, "outputs": outputs})
    except (OSError, ValueError) as error:
        print(f"receipt write failed: {error}", file=sys.stderr)
        return 2
    print(out, end="")
    print(err, end="", file=sys.stderr)
    return result
