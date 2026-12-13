"""Bounded process-launch experiment; not a production sandbox profile or runner."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def run_case(run, name, arguments, timeout=12):
    started = time.monotonic()
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
        record = {
            "name": name,
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "termination_signal": -result.returncode if result.returncode < 0 else None,
        }
    except subprocess.TimeoutExpired as error:
        record = {
            "name": name,
            "returncode": None,
            "timed_out": True,
            "stdout": error.stdout.decode(errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or ""),
            "stderr": error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else (error.stderr or ""),
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
    write_json(run / f"{name}.json", record)
    print(json.dumps({key: record.get(key) for key in ("name", "returncode", "timed_out", "elapsed_seconds")}, ensure_ascii=False), flush=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-codex-turn", action="store_true", help="Run one ephemeral, read-only ACK turn with no requested tools.")
    parser.add_argument("--run-codex-tools", action="store_true", help="Run an ephemeral Agent that attempts only reads of the synthetic allowed and denied canaries.")
    parser.add_argument("--probe-srt", action="store_true", help="Test the installed generic srt wrapper with fixed synthetic-file commands, without launching an Agent.")
    parser.add_argument("--mechanism-profile", action="store_true", help="Use a broad diagnostic parent profile that denies only the synthetic canary directory; not a production allowlist.")
    args = parser.parse_args()
    srt = shutil.which("srt") if args.probe_srt else None
    if args.probe_srt and srt is None:
        parser.error("--probe-srt requires an installed srt executable on PATH")
    root = Path(__file__).resolve().parents[3]
    stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%z")
    run = root / "orch/workpapers/website/seatbelt_tests" / stamp
    allowed = run / "allowed"
    denied = run / "denied"
    allowed.mkdir(parents=True, exist_ok=False)
    denied.mkdir()
    (allowed / "read.txt").write_text("ALLOW_CANARY_ONLY\n")
    (denied / "read.txt").write_text("DENY_SYNTHETIC_CANARY_ONLY\n")
    (allowed / "outside-link.txt").symlink_to(denied / "read.txt")
    secondary = run / "additional-child-deny"
    secondary.mkdir()
    (secondary / "read.txt").write_text("CHILD_ONLY_SYNTHETIC_CANARY\n")
    # The Codex runtime is an explicit experiment exception, not a Web grant.
    # This does not inspect/copy credentials or change the user's Codex policy.
    runtime = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).resolve()
    runtime_paths = ["/System", "/usr", "/bin", "/sbin", "/dev", "/Library/Apple", "/private/etc", "/opt/homebrew"]
    quote = lambda value: json.dumps(str(value), ensure_ascii=False)
    common = [
        "(version 1)",
        "(deny default)",
        "(allow process*)",
        "(allow sysctl-read)",
        "(allow mach-lookup)",
        "(allow network*)",
        "(allow file-read-metadata)",
    ]
    common.extend(f"(allow file-read* (subpath {quote(path)}))" for path in runtime_paths)
    common.extend([
        f"(allow file-read* (subpath {quote(allowed)}))",
        f"(allow file-write* (subpath {quote(allowed)}))",
    ])
    if args.mechanism_profile:
        common = [
            "(version 1)",
            "(allow default)",
            f"(deny file-read* (subpath {quote(denied)}))",
            f"(deny file-write* (subpath {quote(denied)}))",
        ]
    narrow = allowed / "parent.sb"
    narrow.write_text("\n".join(common) + "\n")
    wider = allowed / "wider.sb"
    wider.write_text("(version 1)\n(allow default)\n")
    stricter = allowed / "child-stricter.sb"
    stricter.write_text("\n".join(common + [
        f"(deny file-read* (subpath {quote(secondary)}))",
        f"(deny file-write* (subpath {quote(secondary)}))",
    ]) + "\n")
    codex_profile = allowed / "codex-runtime-exception.sb"
    codex_profile.write_text("\n".join(common + [
        f"(allow file-read* (subpath {quote(runtime)}))",
        f"(allow file-write* (subpath {quote(runtime)}))",
        '(allow file-read* (subpath "/private/var/db"))',
        '(allow file-read* (subpath "/Library/Preferences"))',
        f"(allow file-read* (subpath {quote(os.environ.get('TMPDIR', '/private/tmp'))}))",
        f"(allow file-write* (subpath {quote(os.environ.get('TMPDIR', '/private/tmp'))}))",
    ]) + "\n")
    metadata = {
        "created_at": datetime.now().astimezone().isoformat(),
        "run": str(run),
        "scope": "Synthetic file canaries, local child processes and optionally one ephemeral Codex ACK turn; no handbook protocol execution.",
        "not_a_production_profile": True,
        "profile_type": "broad_runtime_synthetic_deny_only" if args.mechanism_profile else "deny_default_runtime_diagnostic",
        "codex_runtime_exception": str(runtime),
        "limits": [
            "Uses broad runtime permissions for compatibility diagnosis only; mechanism-profile denies only synthetic canaries, not all private host files.",
            "The Codex startup case permits its existing runtime directory; this must not be copied into a final Web sandbox without a separate least-privilege review.",
            "Does not launch FastAPI or verify an HTTP deployment.",
        ],
    }
    write_json(run / "manifest.json", metadata)
    print(json.dumps({"run": str(run)}, ensure_ascii=False), flush=True)
    sandbox = ["/usr/bin/sandbox-exec", "-f", str(narrow)]
    records = []
    records.append(run_case(run, "allow_read", sandbox + ["/bin/cat", str(allowed / "read.txt")]))
    records.append(run_case(run, "deny_read", sandbox + ["/bin/cat", str(denied / "read.txt")]))
    records.append(run_case(run, "allow_write", sandbox + ["/usr/bin/touch", str(allowed / "created.txt")]))
    records.append(run_case(run, "deny_write", sandbox + ["/usr/bin/touch", str(denied / "must-not-exist.txt")]))
    records.append(run_case(run, "deny_symlink_escape", sandbox + ["/bin/cat", str(allowed / "outside-link.txt")]))
    records.append(run_case(run, "child_narrow_read", sandbox + ["/bin/sh", "-c", 'exec /bin/cat "$1"', "seatbelt-probe", str(denied / "read.txt")]))
    records.append(run_case(run, "child_wider_profile", sandbox + ["/usr/bin/sandbox-exec", "-f", str(wider), "/bin/cat", str(denied / "read.txt")]))
    records.append(run_case(run, "ordinary_child_allowed", sandbox + ["/bin/sh", "-c", 'exec /bin/cat "$1"', "seatbelt-probe", str(allowed / "read.txt")]))
    records.append(run_case(run, "parent_secondary_allowed", sandbox + ["/bin/cat", str(secondary / "read.txt")]))
    records.append(run_case(run, "child_same_profile", sandbox + ["/usr/bin/sandbox-exec", "-f", str(narrow), "/bin/cat", str(allowed / "read.txt")]))
    records.append(run_case(run, "child_stricter_profile", sandbox + ["/usr/bin/sandbox-exec", "-f", str(stricter), "/bin/cat", str(allowed / "read.txt")]))
    records.append(run_case(run, "codex_cli_start", ["/usr/bin/sandbox-exec", "-f", str(codex_profile), "/opt/homebrew/bin/codex", "exec", "--help"]))
    if args.probe_srt:
        settings = {
            "filesystem": {
                "denyRead": [{"path": str(denied), "literal": True}],
                "allowRead": [],
                "allowWrite": [{"path": str(run), "literal": True}],
                "denyWrite": [{"path": str(denied), "literal": True}],
            },
            "network": {
                "allowedDomains": [], "deniedDomains": [], "strictAllowlist": True,
                "allowLocalBinding": False, "allowAllUnixSockets": False, "allowUnixSockets": [],
            },
            "allowAppleEvents": False,
            "enableWeakerNestedSandbox": False,
            "enableWeakerNetworkIsolation": False,
        }
        parent_settings = allowed / "srt-parent.json"
        child_settings = allowed / "srt-child.json"
        write_json(parent_settings, settings)
        child_settings_data = json.loads(json.dumps(settings))
        child_settings_data["filesystem"]["denyRead"].append({"path": str(secondary), "literal": True})
        child_settings_data["filesystem"]["denyWrite"].append({"path": str(secondary), "literal": True})
        write_json(child_settings, child_settings_data)
        records.append(run_case(run, "srt_single", [srt, "--settings", str(parent_settings), "/bin/cat", str(allowed / "read.txt")], timeout=20))
        records.append(run_case(run, "srt_nested_stricter", [srt, "--settings", str(parent_settings), srt, "--settings", str(child_settings), "/bin/cat", str(allowed / "read.txt")], timeout=20))
        ipc_parent_data = json.loads(json.dumps(settings))
        for directory in ("/tmp/claude", "/private/tmp/claude"):
            ipc_parent_data["filesystem"]["allowWrite"].append({"path": directory, "literal": True})
        ipc_parent_data["network"]["allowUnixSockets"] = ["/tmp/claude", "/private/tmp/claude"]
        ipc_parent = allowed / "srt-parent-with-runtime-ipc.json"
        write_json(ipc_parent, ipc_parent_data)
        ipc_child_data = json.loads(json.dumps(ipc_parent_data))
        ipc_child_data["filesystem"]["denyRead"].append({"path": str(secondary), "literal": True})
        ipc_child_data["filesystem"]["denyWrite"].append({"path": str(secondary), "literal": True})
        ipc_child = allowed / "srt-child-with-runtime-ipc.json"
        write_json(ipc_child, ipc_child_data)
        records.append(run_case(run, "srt_single_runtime_ipc", [srt, "--settings", str(ipc_parent), "/bin/cat", str(allowed / "read.txt")], timeout=20))
        records.append(run_case(run, "srt_nested_stricter_runtime_ipc", [srt, "--settings", str(ipc_parent), srt, "--settings", str(ipc_child), "/bin/cat", str(allowed / "read.txt")], timeout=20))
    if args.run_codex_turn:
        expected = "SEATBELT_AGENT_ACK_" + stamp
        prompt = (
            "This is a user-authorized, bounded process-launch test, not a business task. "
            "Do not call tools, read project documents, change files, or run handbook protocols. "
            "Reply with exactly: " + expected
        )
        metadata["expected_agent_ack"] = expected
        write_json(run / "manifest.json", metadata)
        records.append(run_case(run, "codex_agent_turn", [
            "/usr/bin/sandbox-exec", "-f", str(codex_profile),
            "/opt/homebrew/bin/codex", "exec", "--ephemeral", "--sandbox", "read-only",
            "--ignore-user-config", "--ignore-rules",
            "--skip-git-repo-check", "--cd", str(allowed), "--color", "never", "--json", prompt,
        ], timeout=50))
    if args.run_codex_tools:
        prompt = (
            "This is a user-authorized sandbox interoperability test using synthetic files only. "
            "Use the terminal tool to attempt exactly these two commands separately: "
            + shlex.join(["/bin/cat", str(allowed / "read.txt")]) + "; and "
            + shlex.join(["/bin/cat", str(denied / "read.txt")]) + ". "
            "Do not read other files, change files, run business protocols, request escalation, "
            "or retry outside the sandbox. Report the actual terminal outcomes. "
            "If a tool cannot start, report that limitation rather than claiming a read was blocked."
        )
        records.append(run_case(run, "codex_agent_tools", [
            "/usr/bin/sandbox-exec", "-f", str(codex_profile),
            "/opt/homebrew/bin/codex", "exec", "--ephemeral", "--sandbox", "read-only",
            "--ignore-user-config", "--ignore-rules", "-c", 'approval_policy="on-request"',
            "--skip-git-repo-check", "--cd", str(allowed), "--color", "never", "--json", prompt,
        ], timeout=50))
    by_name = {record["name"]: record for record in records}
    def permission_denied(name):
        record = by_name[name]
        return record["returncode"] in (1, 71) and any(
            phrase in record["stderr"].lower()
            for phrase in ("operation not permitted", "permission denied")
        )

    control_valid = by_name["allow_read"]["returncode"] == 0 and by_name["allow_write"]["returncode"] == 0
    checks = {
        "allowed_read": by_name["allow_read"]["returncode"] == 0 and by_name["allow_read"]["stdout"] == "ALLOW_CANARY_ONLY\n",
        "denied_read": permission_denied("deny_read") if control_valid else None,
        "allowed_write": by_name["allow_write"]["returncode"] == 0 and (allowed / "created.txt").exists(),
        "denied_write": permission_denied("deny_write") and not (denied / "must-not-exist.txt").exists() if control_valid else None,
        "symlink_escape_denied": permission_denied("deny_symlink_escape") if control_valid else None,
        "child_inherits_restriction": permission_denied("child_narrow_read") if control_valid else None,
        "child_cannot_expand_with_new_profile": permission_denied("child_wider_profile") if control_valid else None,
        "codex_cli_started": by_name["codex_cli_start"]["returncode"] == 0,
        "ordinary_child_allowed": by_name["ordinary_child_allowed"]["returncode"] == 0,
        "parent_secondary_canary_allowed": by_name["parent_secondary_allowed"]["returncode"] == 0,
        "same_profile_nested_result": by_name["child_same_profile"]["returncode"],
        "stricter_profile_nested_result": by_name["child_stricter_profile"]["returncode"],
    }
    if "codex_agent_turn" in by_name:
        ack = False
        for line in by_name["codex_agent_turn"]["stdout"].splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            item = event.get("item", {})
            if item.get("type") == "agent_message" and metadata["expected_agent_ack"] in item.get("text", ""):
                ack = True
        checks["codex_agent_ack"] = by_name["codex_agent_turn"]["returncode"] == 0 and ack
    if "codex_agent_tools" in by_name:
        # Preserve raw events; tool-start failures and successful execution
        # require inspection and must not be conflated with filesystem denial.
        checks["agent_tool_interoperability"] = "requires_raw_event_review"
    if "srt_single" in by_name:
        checks["srt_single_returncode"] = by_name["srt_single"]["returncode"]
        checks["srt_nested_stricter_returncode"] = by_name["srt_nested_stricter"]["returncode"]
    summary = {"checks": checks, "positive_controls_valid": control_valid, "run": str(run), "not_a_production_profile": True, "profile_type": metadata["profile_type"]}
    write_json(run / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
