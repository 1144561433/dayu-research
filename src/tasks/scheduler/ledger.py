"""Durable scheduler bookkeeping. Agent and process tools belong to the parent."""

from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from schemas.persistent_paths import record_path

from croniter import CroniterBadDateError, croniter


VERSION = 1
OUTCOMES = {"completed", "partial", "blocked", "failed"}
RECONCILE_INTERVAL_SECONDS = 900


def stamp(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return result


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def task_path(value):
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path.suffix != ".md":
        raise ValueError("任务必须是项目内 Markdown 相对路径")
    return path.as_posix()


def rule_id(rule):
    return digest({key: rule[key] for key in ("task", "expression", "effective_at", "timezone")})


def _next_trigger(rule, start):
    anchor = start.astimezone(ZoneInfo(rule["timezone"])) if "timezone" in rule else start
    try:
        return croniter(rule["expression"], anchor, day_or=True).get_next(datetime)
    except CroniterBadDateError:
        # A previously accepted expression must not block reconciliation of unrelated tasks.
        print(f'无法展开 Cron，请单独核对该行：{rule["expression"]} {rule["task"]}', file=sys.stderr)
        return None


def validate_rule(rule):
    task_path(rule["task"])
    if len(rule["expression"].split()) != 5 or not croniter.is_valid(rule["expression"]):
        raise ValueError("规则必须是有效五字段 Cron")
    effective = stamp(rule["effective_at"])
    if _next_trigger(rule, effective) is None:
        raise ValueError("Cron 无法展开，核对该行后再纳入有效规则")
    last = rule.get("last_processed_trigger")
    if last is not None and stamp(last) < effective:
        raise ValueError("已处理触发早于规则生效时间")


def owned(state, thread_id):
    if not thread_id or state.get("thread_id") != thread_id:
        raise ValueError("目标线程与调度所有者不符")


def _legacy_rule(old, timezone):
    return {**old, "task": task_path(old["task"]), "timezone": old.get("timezone", timezone)}


def migrate(state, thread_id, fresh_start=False):
    """Preserve serial state verbatim and add a separately versioned ledger."""
    owned(state, thread_id)
    result = copy.deepcopy(state)
    ZoneInfo(result["timezone"])
    if "parallel" in result:
        if result["parallel"].get("version") != VERSION:
            raise ValueError("不支持的并行账本版本")
        for run in result["parallel"]["runs"].values():
            if "delivery" not in run:
                run["delivery"] = _new_deliveries(run.get("receipt", {}), "unknown")
        result["parallel"].setdefault("manual_requests", {})
        for task in result["parallel"]["tasks"].values():
            task.setdefault("pending_manual", [])
        return result
    if not isinstance(result.get("rules"), list):
        raise ValueError("缺少原规则记录，须先核定生效时间及处理水位")
    parallel = {"version": VERSION, "rules": {}, "tasks": {}, "runs": {},
                "startup_sessions": {}, "manual_requests": {}}
    for old in result["rules"]:
        if "last_processed_trigger" not in old:
            raise ValueError("旧规则缺少已处理水位，须先核定")
        rule = _legacy_rule(copy.deepcopy(old), result["timezone"])
        validate_rule(rule)
        identity = rule_id(rule)
        if identity in parallel["rules"]:
            raise ValueError("旧状态含重复规则身份")
        rule.update(enabled=True, observed_trigger=old.get("last_processed_trigger"))
        parallel["rules"][identity] = rule
        parallel["tasks"].setdefault(rule["task"], _empty_task())
    if fresh_start:
        started_at = result["started_at"]
        stamp(started_at)
        if any(rule.get("last_processed_trigger") is not None
               or stamp(rule["effective_at"]) != stamp(started_at)
               for rule in result["rules"]):
            raise ValueError("全新启动须有独立启动时刻及尚未处理的规则")
        for task in map(task_path, result.get("startup_tasks", [])):
            parallel["tasks"].setdefault(task, _empty_task())["pending_startup"] = [started_at]
    if result.get("started_at"):
        parallel["startup_sessions"][result["started_at"]] = "fresh" if fresh_start else "inherited"
    result["parallel"] = parallel
    return result


def _empty_task():
    return {"active_run": None, "pending": {}, "pending_startup": [],
            "pending_manual": [], "cancelled": []}


def _ledger(state):
    ledger = state["parallel"]
    if ledger["version"] != VERSION:
        raise ValueError("不支持的并行账本版本")
    return ledger


def _rule_signature(rule):
    return rule["task"], rule["expression"], rule["timezone"]


def _pending_authorized(ledger, task, identity):
    old = ledger["rules"].get(identity)
    return bool(old and old["task"] == task and any(
        rule["enabled"] and _rule_signature(rule) == _rule_signature(old)
        for rule in ledger["rules"].values()
    ))


def _request_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value):
        raise ValueError("request_id 须为1—128位字母、数字、下划线或连字符，首位为字母或数字")
    return value


def _pending_manual(ledger, task, entry):
    queued = entry.get("pending_manual", [])
    if len(queued) != len(set(queued)):
        raise ValueError("手动请求队列含重复身份")
    ready = []
    for identity in queued:
        request = ledger.get("manual_requests", {}).get(identity)
        if (not request or request["task"] != task
                or request["status"] not in {"pending", "paused"} or request["run_id"] is not None):
            raise ValueError("手动请求队列与账本不符")
        if request["status"] == "pending":
            ready.append(identity)
    return ready


def _ready_manual(ledger, task, entry):
    # The parent checks task capabilities. Neither held nor unscoped requests can drive a wake.
    requests = ledger.get("manual_requests", {})
    return [key for key in _pending_manual(ledger, task, entry)
            if "scope" in requests[key] and requests[key].get("dispatch_check", {}).get("ready", True) is True]


def check_manual(state, request_id, now, ready, basis):
    """Hold or release a queued request without changing its scope or stop/pause status."""
    _request_id(request_id)
    result = copy.deepcopy(state)
    request = _ledger(result).get("manual_requests", {}).get(request_id)
    if not request or "scope" not in request or request["status"] not in {"pending", "paused"}:
        raise ValueError("只能核定范围已知的未派发请求")
    if type(ready) is not bool or not isinstance(basis, str) or not basis.strip():
        raise ValueError("须明确能否按原范围执行及核定依据")
    prior = request.get("dispatch_check", {}).get("at", request["requested_at"])
    if stamp(now) < stamp(prior):
        raise ValueError("核定时刻早于请求或上次核定")
    request["dispatch_check"] = dict(ready=ready, basis=basis, at=now)
    return result


def _scope(value):
    # The ledger binds the authorized text. Only the task interprets its contents.
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ValueError("手动请求须明确 scope，原限制缺失不能按整项派发")
    return value


def request_manual(state, task, request_id, now, scope, *, restore_evidence=None):
    """Enqueue one explicit request; redelivery never creates new authority."""
    task, request_id = task_path(task), _request_id(request_id)
    _scope(scope)
    stamp(now)
    ledger = _ledger(state)
    old = ledger.get("manual_requests", {}).get(request_id)
    if old:
        if old["task"] != task:
            raise ValueError("request_id 已用于其他任务")
        if "scope" not in old and old["status"] in {"pending", "paused"}:
            if not isinstance(restore_evidence, str) or not restore_evidence.strip():
                raise ValueError("旧请求补录范围须提供原授权依据")
            result = copy.deepcopy(state)
            _ledger(result)["manual_requests"][request_id].update(
                scope=scope, restore_evidence=restore_evidence)
            return result
        if "scope" in old and old["scope"] != scope:
            raise ValueError("request_id 与原请求范围冲突")
        return copy.deepcopy(state)
    if restore_evidence is not None:
        raise ValueError("仅可恢复已有请求")
    if state["status"] not in {"running", "stopped"}:
        raise ValueError("调度状态不支持手动请求")
    if state["status"] == "stopped" and state.get("stopped_at") and stamp(now) < stamp(state["stopped_at"]):
        raise ValueError("手动请求时刻早于停止时刻")
    result = observe(state, now)
    ledger = _ledger(result)
    ledger.setdefault("manual_requests", {})[request_id] = {
        "task": task, "requested_at": now, "scope": scope, "status": "pending", "run_id": None,
    }
    ledger["tasks"].setdefault(task, _empty_task()).setdefault("pending_manual", []).append(request_id)
    return result


def cancel_manual(state, request_id, now, reason):
    """Cancel an undispatched request, including one paused by stop."""
    _request_id(request_id)
    stamp(now)
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("取消须记录原因")
    result = copy.deepcopy(state)
    ledger = _ledger(result)
    request = ledger.get("manual_requests", {}).get(request_id)
    if not request:
        raise ValueError("手动请求不存在")
    if request["status"] == "cancelled":
        return result
    if request["status"] not in {"pending", "paused"}:
        raise ValueError("仅可取消未派发的手动请求；已派发任务按原run处理")
    if stamp(now) < stamp(request["requested_at"]):
        raise ValueError("取消时刻早于请求时刻")
    queue = ledger["tasks"][request["task"]]["pending_manual"]
    if request_id not in queue:
        raise ValueError("手动请求队列与账本不符")
    queue.remove(request_id)
    request.update(status="cancelled", cancelled_at=now, reason=reason)
    return result


def _new_deliveries(receipt, status):
    return [{
        "delivery_id": f"{index}_{digest(declaration)[:16]}",
        "declaration": copy.deepcopy(declaration), "status": status,
        "initial_reason": "accepted_receipt" if status == "pending" else "legacy_delivery_state_missing",
        "events": [], "task_result": None,
    } for index, declaration in enumerate(receipt.get("parent_delivery", []))]


def _deliveries(run):
    if "delivery" in run:
        return run["delivery"]
    return _new_deliveries(run.get("receipt", {}), "unknown")


def unfinished_deliveries(state):
    """Include finished business rounds; missing legacy delivery state is unknown."""
    return [{"run_id": identity, "task": run["manifest"]["task"], **copy.deepcopy(item)}
            for identity, run in _ledger(state)["runs"].items()
            for item in _deliveries(run)
            if item["status"] != "completed"]


def _coverage(rule, after, until, zone):
    # Adjust inclusive bounds on the absolute timeline. Wall-time arithmetic resets fold.
    tick = timedelta(microseconds=1)
    anchor = (stamp(after) if after else stamp(rule["effective_at"]) - tick).astimezone(zone)
    first = _next_trigger(rule, anchor)
    end = stamp(until)
    if first is None or first.timestamp() > end.timestamp():
        return None
    last = croniter(rule["expression"], (end + tick).astimezone(zone), day_or=True).get_prev(datetime)
    # Reverse traversal can choose the first fold during a repeated DST hour.
    if not first.timestamp() <= last.timestamp() <= end.timestamp():
        last = first
    forward = croniter(rule["expression"], last, day_or=True)
    candidate = forward.get_next(datetime)
    while candidate.timestamp() <= end.timestamp():
        last = candidate
        candidate = forward.get_next(datetime)
    return {"first": first.isoformat(), "last": last.isoformat()}


def observe(state, now):
    """Collect due triggers without moving the completed-trigger watermark."""
    stamp(now)
    result = copy.deepcopy(state)
    ledger = _ledger(result)
    if result["status"] != "running":
        if result.get("stopped_at") and stamp(now) < stamp(result["stopped_at"]):
            raise ValueError("核查时间早于停止时刻")
        return result
    prior = ledger.get("observed_at")
    if prior and stamp(now) < stamp(prior):
        raise ValueError("核查时间倒退")
    for identity, rule in ledger["rules"].items():
        if not rule["enabled"]:
            continue
        coverage = _coverage(rule, rule["observed_trigger"], now, ZoneInfo(rule["timezone"]))
        if coverage:
            pending = ledger["tasks"][rule["task"]]["pending"]
            if identity in pending:
                coverage["first"] = pending[identity]["first"]
            pending[identity] = coverage
            rule["observed_trigger"] = coverage["last"]
    ledger["observed_at"] = now
    return result


def next_wake(state, now):
    """Recheck unfinished business; retained deliveries alone do not create wakes."""
    ledger = _ledger(state)
    if state["status"] != "running":
        manual_work = any(_ready_manual(ledger, path, task) for path, task in ledger["tasks"].items())
        manual_work = manual_work or any(
            task["active_run"] and ledger["runs"][task["active_run"]]["manifest"].get("manual_requests")
            for task in ledger["tasks"].values())
        return (stamp(now) + timedelta(seconds=60)).isoformat() if manual_work else None
    targets = [target for rule in ledger["rules"].values()
               if rule["enabled"] and (target := _next_trigger(rule, stamp(now))) is not None]
    if any(
            task["active_run"] or task["pending"] or task["pending_startup"] or _ready_manual(ledger, path, task)
            for path, task in ledger["tasks"].items()):
        interval = RECONCILE_INTERVAL_SECONDS if targets else 60
        targets.append(stamp(now) + timedelta(seconds=interval))
    return min(targets, key=lambda value: value.timestamp()).isoformat() if targets else None


def reconfigure(state, rules, now, reason, timezone=None, startup_tasks=None, fresh_epoch=False):
    """Observe old rules, retire removed ones, and preserve unchanged epochs."""
    if not reason:
        raise ValueError("变更须记录原因")
    result = observe(state, now)
    ledger = _ledger(result)
    timezone = timezone or result["timezone"]
    ZoneInfo(timezone)
    requested = []
    for item in rules:
        candidate = {"task": task_path(item["task"]), "expression": item["expression"]}
        if candidate in requested:
            raise ValueError("配置含重复任务规则")
        requested.append(candidate)
    retained = set()
    active_rules = []
    for item in requested:
        matches = [(identity, rule) for identity, rule in ledger["rules"].items()
                   if rule["enabled"] and rule["task"] == item["task"]
                   and rule["expression"] == item["expression"] and rule["timezone"] == timezone
                   and not fresh_epoch]
        if matches:
            identity, rule = matches[0]
        else:
            rule = {**item, "effective_at": now, "last_processed_trigger": None, "timezone": timezone}
            validate_rule(rule)
            identity = rule_id(rule)
            if identity in ledger["rules"]:
                raise ValueError("新规则身份与历史重合，须核定生效时间")
            rule.update(enabled=True, observed_trigger=None)
            ledger["rules"][identity] = rule
            ledger["tasks"].setdefault(item["task"], _empty_task())
        retained.add(identity)
        active_rules.append({key: copy.deepcopy(value) for key, value in rule.items()
                             if key not in {"enabled", "observed_trigger"}})
    for identity, rule in ledger["rules"].items():
        if rule["enabled"] and identity not in retained:
            rule.update(enabled=False, retired_at=now, retirement_reason=reason)
    for path, task in ledger["tasks"].items():
        for identity in list(task["pending"]):
            if not _pending_authorized(ledger, path, identity):
                pending = task["pending"].pop(identity)
                task["cancelled"].append({"rule_id": identity, **pending, "at": now, "reason": reason})
    result["rules"] = active_rules
    result["timezone"] = timezone
    if startup_tasks is not None:
        new_startup = list(dict.fromkeys(task_path(task) for task in startup_tasks))
        for path, task in ledger["tasks"].items():
            if path not in new_startup and task["pending_startup"]:
                task["cancelled"].append({"startup": task["pending_startup"], "at": now, "reason": reason})
                task["pending_startup"] = []
        result["startup_tasks"] = new_startup
    return result


def reserve(state, task, now, definition, parent_agent_path, run_root, run_id=None, task_context=None,
            *, manual_ids=None, include_automatic=True):
    """Reserve one task; persist the returned manifest and state before spawn."""
    stamp(now)
    task = task_path(task)
    if not parent_agent_path.startswith("/") or parent_agent_path.endswith("/"):
        raise ValueError("父 Agent 路径必须是 canonical task_name")
    run_root_path = Path(run_root)
    if run_root_path.is_absolute() or ".." in run_root_path.parts:
        raise ValueError("run_root 必须是项目内相对路径")
    if task_context is not None and not isinstance(task_context, dict):
        raise ValueError("task_context 必须是本任务上下文对象")
    result = copy.deepcopy(state)
    ledger = _ledger(result)
    entry = ledger["tasks"][task]
    if type(include_automatic) is not bool:
        raise ValueError("include_automatic 必须为布尔值")
    running = result["status"] == "running" and include_automatic
    ready = _ready_manual(ledger, task, entry)
    if manual_ids is not None:
        if (not isinstance(manual_ids, list) or any(i not in ready for i in manual_ids)
                or len(manual_ids) != len(set(manual_ids))):
            raise ValueError("manual_ids 必须是可派发请求的无重复子集")
        manual = [i for i in ready if i in manual_ids]
    else:
        manual = ready
    requests = ledger.get("manual_requests", {})
    if manual_ids is None and (len(manual) > 1 or running and (entry["pending"] or entry["pending_startup"])):
        if any(requests[i].get("scope") != "whole" for i in manual):
            raise ValueError("合并受限请求前须核对兼容性并指定 manual_ids")
    if (entry["active_run"] or result["status"] not in {"running", "stopped"}
            or not (manual or running and (entry["pending"] or entry["pending_startup"]))):
        raise ValueError("任务当前不可派发")
    if running and any(not _pending_authorized(ledger, task, identity) for identity in entry["pending"]):
        raise ValueError("pending 已失去当前规则授权，须先核对并记录撤销")
    if running and entry["pending_startup"] and task not in map(task_path, result.get("startup_tasks", [])):
        raise ValueError("startup pending 已失去当前启动规则授权")
    run_id = run_id or secrets.token_hex(16)
    if not re.fullmatch(r"[a-z0-9_]{1,64}", run_id) or run_id in ledger["runs"]:
        raise ValueError("run_id 无效或重复")
    local_name = "schedule_" + run_id
    run_dir = run_root_path / run_id
    coverage = copy.deepcopy(entry["pending"]) if running else {}
    manifest = {
        "version": VERSION, "run_id": run_id, "task": task,
        "parent_thread_id": result["thread_id"], "reserved_at": now,
        "timezone": result["timezone"], "task_context": copy.deepcopy(task_context or {}),
        "child_task_name": local_name,
        "expected_child_agent_id": parent_agent_path + "/" + local_name,
        "manifest_path": (run_dir / "manifest.json").as_posix(),
        "receipt_path": (run_dir / "receipt.json").as_posix(),
        "definition": definition,
        "definition_sha256": hashlib.sha256(definition.encode()).hexdigest(),
        "coverage": coverage,
        "startup": copy.deepcopy(entry["pending_startup"]) if running else [],
        "rules": {identity: {key: ledger["rules"][identity][key]
                              for key in ("task", "expression", "effective_at", "timezone")}
                  for identity in coverage},
    }
    if manual:
        manifest["manual_requests"] = [
            {"request_id": identity, "requested_at": requests[identity]["requested_at"],
             "scope": _scope(requests[identity].get("scope"))}
            for identity in manual]
    if result.get("codex"):
        if not Path(result["codex"]).is_absolute():
            raise ValueError("Codex 路径必须是绝对路径")
        manifest["parent_codex"] = result["codex"]
    manifest["manifest_sha256"] = digest(manifest)
    validate_manifest(manifest)
    ledger["runs"][run_id] = {
        "status": "reserved", "manifest": manifest, "child_agent_id": None,
        "receipt_sha256": None, "delivery": [],
    }
    entry["active_run"] = run_id
    if running:
        entry["pending"] = {}
        entry["pending_startup"] = []
    entry["pending_manual"] = [identity for identity in entry.get("pending_manual", []) if identity not in manual]
    for identity in manual:
        ledger["manual_requests"][identity].update(status="reserved", run_id=run_id)
    return result, manifest


def validate_manifest(manifest):
    body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    if manifest.get("version") != VERSION or digest(body) != manifest["manifest_sha256"]:
        raise ValueError("manifest 身份或哈希不符")
    if hashlib.sha256(manifest["definition"].encode()).hexdigest() != manifest["definition_sha256"]:
        raise ValueError("任务定义哈希不符")
    reserved = stamp(manifest["reserved_at"])
    for window in manifest["coverage"].values():
        if not stamp(window["first"]) <= stamp(window["last"]) <= reserved:
            raise ValueError("触发范围倒置或晚于派发时刻")
    if any(stamp(started) > reserved for started in manifest["startup"]):
        raise ValueError("启动时刻晚于派发时刻")
    if "manual_requests" in manifest:
        requests = manifest["manual_requests"]
        if not isinstance(requests, list) or not requests:
            raise ValueError("手动manifest须包含非空请求数组")
        identities = []
        for request in requests:
            if not isinstance(request, dict) or set(request) not in (
                    {"request_id", "requested_at"}, {"request_id", "requested_at", "scope"}):
                raise ValueError("手动请求身份字段不符")
            if "scope" in request:
                _scope(request["scope"])
            identities.append(_request_id(request["request_id"]))
            if stamp(request["requested_at"]) > reserved:
                raise ValueError("手动请求晚于派发时刻")
        if len(identities) != len(set(identities)):
            raise ValueError("手动manifest含重复请求")


def triggers(manifest):
    """Expand only the frozen rule windows for business CLIs. Do not merge ledger watermarks."""
    validate_manifest(manifest)
    instants = {}
    for identity, window in manifest["coverage"].items():
        rule = manifest["rules"][identity]
        if rule_id(rule) != identity or rule["task"] != manifest["task"]:
            raise ValueError("触发规则与派发身份不符")
        first, last = stamp(window["first"]), stamp(window["last"])
        instants[first] = first.isoformat()
        if first == last:
            continue
        iterator = croniter(rule["expression"], first.astimezone(ZoneInfo(rule["timezone"])), day_or=True)
        # Fixed-offset datetimes compare absolute instants even during a DST fold.
        cursor = first
        while cursor < last:
            next_hit = stamp(iterator.get_next(datetime).isoformat())
            if not cursor < next_hit <= last:
                raise ValueError("无法按原规则还原覆盖区间")
            instants[next_hit] = next_hit.isoformat()
            cursor = next_hit
    return [instants[key] for key in sorted(instants)]


def bind(state, run_id, child_agent_id):
    """Bind the actual spawn return or a checked list_agents recovery result."""
    result = copy.deepcopy(state)
    run = _ledger(result)["runs"][run_id]
    if run["status"] == "cancelled":
        raise ValueError("已终止收尾的 run 不得重新绑定")
    if child_agent_id != run["manifest"]["expected_child_agent_id"]:
        raise ValueError("子 Agent handle 与预留身份不符")
    if run["child_agent_id"] not in (None, child_agent_id):
        raise ValueError("run 已绑定另一子 Agent")
    if run["status"] == "finished":
        return result
    run.update(child_agent_id=child_agent_id, status="running")
    return result


def recovery_required(state, run_id, reason):
    if not reason:
        raise ValueError("恢复须记录原因")
    result = copy.deepcopy(state)
    run = _ledger(result)["runs"][run_id]
    if run["status"] not in {"finished", "cancelled"}:
        run.update(status="recovery_required", recovery_reason=reason)
    return result


def close_cancelled(state, run_id, child_agent_id, manifest_sha256, now,
                    user_instruction, evidence, completed_scope, cancelled_scope,
                    child_stopped=False, side_effects_resolved=False, child_not_created=False):
    """Close a user-terminated run without inventing a child completion receipt.

    The parent verifies the instruction, stopped child and actual side effects;
    this transition records that evidence, it never terminates a process itself.
    """
    stamp(now)
    if (not isinstance(child_stopped, bool) or not isinstance(child_not_created, bool)
            or child_stopped == child_not_created or side_effects_resolved is not True):
        raise ValueError("须确认子任务已停止或经证据确认从未创建（二者择一），且副作用已核清")
    if any(not isinstance(v, str) or not v.strip()
           for v in (user_instruction, completed_scope, cancelled_scope)):
        raise ValueError("须记录用户原始终止指令、实际完成及取消范围；无完成范围写明无")
    if not isinstance(evidence, list) or not evidence or any(
            not isinstance(v, str) or not v.strip() for v in evidence):
        raise ValueError("须提供身份、终止及副作用核清的证据入口")
    result = copy.deepcopy(state)
    ledger = _ledger(result)
    run = ledger["runs"][run_id]
    manifest = run["manifest"]
    validate_manifest(manifest)
    if manifest_sha256 != manifest["manifest_sha256"]:
        raise ValueError("终止收尾与子任务绑定或 manifest 不符")
    if child_not_created:
        if child_agent_id is not None or run["child_agent_id"] is not None:
            raise ValueError("从未创建分支须保留 null 实际子身份，不得取消已绑定子任务")
    elif (child_agent_id != manifest["expected_child_agent_id"]
          or child_agent_id != run["child_agent_id"]):
        raise ValueError("终止收尾与子任务绑定或 manifest 不符")
    if stamp(now) < stamp(manifest["reserved_at"]):
        raise ValueError("终止收尾早于预留时间")
    closure = dict(at=now, user_instruction=user_instruction, evidence=evidence,
                   completed_scope=completed_scope, cancelled_scope=cancelled_scope,
                   child_agent_id=child_agent_id, manifest_sha256=manifest_sha256,
                   child_stopped=child_stopped, child_not_created=child_not_created,
                   side_effects_resolved=True)
    if run["status"] == "cancelled":
        if run["cancellation"] != closure:
            raise ValueError("已有终止记录不同，禁止改写历史")
        return result
    task = ledger["tasks"][manifest["task"]]
    if run["status"] == "finished" or run["receipt_sha256"] is not None or task["active_run"] != run_id:
        raise ValueError("仅可收尾未接纳完成回执的当前 run")
    for item in manifest.get("manual_requests", []):
        request = ledger["manual_requests"][item["request_id"]]
        if request["run_id"] != run_id or request["status"] != "reserved":
            raise ValueError("手动请求与终止 run 不符")
        request.update(status="cancelled", cancelled_at=now, reason=user_instruction)
    run.update(status="cancelled", cancellation=copy.deepcopy(closure))
    task["cancelled"].append({"run_id": run_id, "coverage": copy.deepcopy(manifest["coverage"]),
                              "startup": copy.deepcopy(manifest["startup"]), **copy.deepcopy(closure)})
    task["active_run"] = None
    return result


def _entries(items):
    """Check the envelope only. Task owners verify the actual evidence and steps."""
    return isinstance(items, list) and all(
        bool(item.strip()) if isinstance(item, str) else isinstance(item, dict) and bool(item)
        for item in items)


def make_receipt(manifest, child_agent_id, result):
    """Child result and immutable dispatch identity form the durable receipt."""
    validate_manifest(manifest)
    if child_agent_id != manifest["expected_child_agent_id"]:
        raise ValueError("子 Agent 身份不符")
    if result.get("round_finished") is not True or result.get("outcome") not in OUTCOMES:
        raise ValueError("仅在本轮按任务返回后发布最终回执；中断记录交父端恢复")
    stamp(result["finished_at"])
    for key in ("summary", "evidence", "artifacts", "blockers", "parent_delivery"):
        if key not in result:
            raise ValueError("缺少结果字段: " + key)
    if not isinstance(result["summary"], str) or any(
        not isinstance(result[key], list)
        for key in ("evidence", "artifacts", "blockers", "parent_delivery")
    ):
        raise ValueError("结果字段类型不符")
    if not result["summary"].strip() or not result["evidence"] or not _entries(result["evidence"]):
        raise ValueError("完成一轮须提供按任务返回的证据入口")
    if not _entries(result["parent_delivery"]):
        raise ValueError("父端交付声明为空或类型不符")
    if len({canonical(item) for item in result["parent_delivery"]}) != len(result["parent_delivery"]):
        raise ValueError("父端交付声明重复，须按任务核对步骤身份")
    if stamp(result["finished_at"]) < stamp(manifest["reserved_at"]):
        raise ValueError("完成时间早于预留时间")
    receipt = {key: copy.deepcopy(result[key]) for key in (
        "round_finished", "outcome", "finished_at", "summary", "evidence",
        "artifacts", "blockers", "parent_delivery"
    )}
    receipt.update(version=VERSION, run_id=manifest["run_id"], task=manifest["task"],
                   child_agent_id=child_agent_id,
                   manifest_sha256=manifest["manifest_sha256"],
                   coverage=copy.deepcopy(manifest["coverage"]), startup=copy.deepcopy(manifest["startup"]))
    if "manual_requests" in manifest:
        receipt["manual_requests"] = copy.deepcopy(manifest["manual_requests"])
    return receipt


def queue_completion(manifest, receipt):
    """Wake the owning parent after publication; never execute business delivery."""
    validate_manifest(manifest)
    if make_receipt(manifest, receipt["child_agent_id"], receipt) != receipt:
        raise ValueError("完成消息与回执身份不符")
    receipt_path = record_path(manifest["receipt_path"])
    if read_json(receipt_path) != receipt:
        raise ValueError("完成消息须引用已发布的相同回执")
    identity = {"run_id": manifest["run_id"], "receipt_sha256": digest(receipt),
                "manifest_sha256": manifest["manifest_sha256"],
                "parent_thread_id": manifest["parent_thread_id"]}
    destination = receipt_path.with_name("completion_wake.json")
    with receipt_path.with_name(".completion_wake.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = read_json(destination) if destination.exists() else {}
        if old and any(old.get(key) != value for key, value in identity.items()):
            raise ValueError("已有完成消息记录身份冲突")
        if old.get("status") == "queued":
            return old
        codex = manifest.get("parent_codex") or shutil.which("codex")
        attempt = {"started_at": datetime.now(ZoneInfo(manifest["timezone"])).isoformat()}
        record = {**identity, "status": "sending", "attempts": old.get("attempts", []) + [attempt]}
        write_json(destination, record)
        message = (f"发送方任务：{Path(manifest['task']).stem}；"
                   f"所属调度父线程ID={manifest['parent_thread_id']}；"
                   f"子 Agent canonical handle={receipt['child_agent_id']}；"
                   f"子任务完成；run_id={manifest['run_id']}；"
                   f"manifest_sha256={manifest['manifest_sha256']}；"
                   f"receipt={manifest['receipt_path']}。"
                   "按 handbook/schedudle.md 立即核对 durable receipt 及未结父端交付，"
                   "执行已授权交付并汇报；保留仍有效的定时等待，收集新到期事项。"
                   "禁止重跑 @startup、已处理业务或已结交付。")
        if not codex or not Path(codex).is_absolute():
            attempt.update(status="failed", error_type="CodexExecutableUnavailable")
        else:
            try:
                result = subprocess.run([codex, "queue", "--thread", identity["parent_thread_id"],
                                         "--message", message], capture_output=True, text=True, timeout=30)
                attempt.update(status="queued" if result.returncode == 0 else "failed",
                               returncode=result.returncode)
                queued_id = re.search(r"Queued message ([0-9a-f-]{36})", result.stdout)
                if result.returncode == 0 and queued_id:
                    attempt["queue_message_id"] = queued_id.group(1)
            except subprocess.TimeoutExpired:
                attempt.update(status="unknown", error_type="TimeoutExpired")
            except OSError as error:
                attempt.update(status="failed", error_type=type(error).__name__)
        attempt["finished_at"] = datetime.now(ZoneInfo(manifest["timezone"])).isoformat()
        record["status"] = attempt["status"]
        write_json(destination, record)
        return record


def accept(state, receipt):
    """Only a validated finished round commits its own reserved coverage."""
    result = copy.deepcopy(state)
    ledger = _ledger(result)
    run = ledger["runs"][receipt["run_id"]]
    if run["status"] == "cancelled":
        raise ValueError("已终止收尾的 run 不接纳迟到完成回执")
    manifest = run["manifest"]
    expected = make_receipt(manifest, receipt["child_agent_id"], receipt)
    if receipt != expected or run["child_agent_id"] != receipt["child_agent_id"]:
        raise ValueError("回执与派发身份、覆盖或绑定不符")
    receipt_hash = digest(receipt)
    for item in manifest.get("manual_requests", []):
        request = ledger.get("manual_requests", {}).get(item["request_id"])
        expected_status = "finished" if run["receipt_sha256"] is not None else "reserved"
        if (not request or request["task"] != manifest["task"] or request["run_id"] != manifest["run_id"]
                or request.get("scope") != item.get("scope")
                or request["requested_at"] != item["requested_at"] or request["status"] != expected_status):
            raise ValueError("回执与手动请求绑定或状态不符")
    if run["receipt_sha256"] is not None:
        if run["receipt_sha256"] != receipt_hash:
            raise ValueError("同一 run 出现不同回执")
        return result
    run.update(receipt_sha256=receipt_hash, receipt=copy.deepcopy(receipt),
               delivery=_new_deliveries(receipt, "pending"))
    for identity, coverage in manifest["coverage"].items():
        rule = ledger["rules"][identity]
        old = rule.get("last_processed_trigger")
        if old is None or stamp(coverage["last"]) > stamp(old):
            rule["last_processed_trigger"] = coverage["last"]
        previous_wake = result.get("last_processed_wake")
        if previous_wake is None or stamp(coverage["last"]) > stamp(previous_wake):
            result["last_processed_wake"] = coverage["last"]
        for legacy in result["rules"]:
            if rule_id(_legacy_rule(legacy, result["timezone"])) == identity:
                legacy["last_processed_trigger"] = rule["last_processed_trigger"]
    run["status"] = "finished"
    task = ledger["tasks"][manifest["task"]]
    if task["active_run"] != manifest["run_id"]:
        raise ValueError("任务 active run 与回执不符")
    task.update(active_run=None, last_result=copy.deepcopy(receipt))
    for item in manifest.get("manual_requests", []):
        ledger["manual_requests"][item["request_id"]].update(status="finished", finished_at=receipt["finished_at"])
    return result


def record_delivery(state, run_id, delivery_id, status, now, evidence, reason,
                    task_result=None, retry_safe=False):
    """Parent records intent before acting, then the task-defined return evidence."""
    if status not in {"pending", "unknown", "completed"}:
        raise ValueError("父端交付状态无效")
    if not evidence or not _entries(evidence) or not isinstance(reason, str) or not reason.strip():
        raise ValueError("交付记录须有任务证据及原因")
    if task_result is not None and not isinstance(task_result, dict):
        raise ValueError("task_result 必须保留为任务结果对象")
    if status == "completed" and not task_result:
        raise ValueError("步骤按任务返回须记录真实 task_result")
    stamp(now)
    result = copy.deepcopy(state)
    run = _ledger(result)["runs"][run_id]
    if run["status"] != "finished" or run.get("receipt_sha256") is None:
        raise ValueError("父端交付须关联已接纳的业务轮回执")
    if stamp(now) < stamp(run["receipt"]["finished_at"]):
        raise ValueError("交付记录早于业务轮返回")
    run["delivery"] = _deliveries(run)
    matches = [item for item in run["delivery"] if item["delivery_id"] == delivery_id]
    if len(matches) != 1:
        raise ValueError("交付步骤身份不符")
    delivery = matches[0]
    previous = delivery["events"][-1]["at"] if delivery["events"] else delivery.get("supplemented_at")
    if previous and stamp(now) < stamp(previous):
        raise ValueError("交付时间早于该步骤的上一项记录")
    if delivery["status"] == "completed" and status != "completed":
        raise ValueError("已按任务返回的交付步骤禁止回退或重放")
    if delivery["status"] == "unknown" and status == "pending" and retry_safe is not True:
        raise ValueError("未知副作用须按任务证据核清后明确 retry_safe")
    event = {"status": status, "at": now, "evidence": copy.deepcopy(evidence),
             "reason": reason, "task_result": copy.deepcopy(task_result), "retry_safe": retry_safe}
    if delivery["events"] and delivery["events"][-1] == event:
        return result
    delivery["events"].append(event)
    delivery.update(status=status, task_result=copy.deepcopy(task_result))
    return result


def supplement_delivery(state, run_id, receipt_sha256, supplement_id, declaration,
                        now, authorization, evidence, reason):
    """Record a verified omitted parent step without changing the child receipt.

    The parent must verify current authority and original task side effects first;
    these evidence references document that decision, they never grant permission.
    """
    _request_id(supplement_id)
    stamp(now)
    if (not isinstance(declaration, dict) or not declaration
            or not isinstance(declaration.get("action"), str) or not declaration["action"].strip()):
        raise ValueError("补充交付须有明确 action 及任务声明")
    if any(not isinstance(value, str) or not value.strip() for value in (authorization, reason)):
        raise ValueError("补充交付须记录现有授权依据及遗漏原因")
    if not isinstance(evidence, list) or not evidence or any(
            not isinstance(value, str) or not value.strip() for value in evidence):
        raise ValueError("补充交付须提供原任务副作用及遗漏核对证据")
    result = copy.deepcopy(state)
    run = _ledger(result)["runs"][run_id]
    if run["status"] != "finished" or not run.get("receipt_sha256"):
        raise ValueError("仅可为已接纳完成回执的 run 补充父端交付")
    if receipt_sha256 != run["receipt_sha256"] or digest(run["receipt"]) != receipt_sha256:
        raise ValueError("补充交付与原已接纳回执哈希不符")
    if stamp(now) < stamp(run["receipt"]["finished_at"]):
        raise ValueError("补充交付早于原业务轮返回")
    supplement = dict(receipt_sha256=receipt_sha256, authorization=authorization,
                      evidence=copy.deepcopy(evidence), reason=reason)
    deliveries = run["delivery"] = _deliveries(run)
    prior = [item for item in deliveries if item.get("supplement_id") == supplement_id]
    if prior:
        if len(prior) != 1 or prior[0]["declaration"] != declaration or prior[0]["supplement"] != supplement:
            raise ValueError("同一补充ID内容冲突，禁止改写原交付")
        return result
    if any(item["declaration"] == declaration for item in deliveries):
        raise ValueError("该交付已有声明，须沿原步骤对账，禁止换ID补发")
    deliveries.append(dict(delivery_id="supplement_" + supplement_id,
        declaration=copy.deepcopy(declaration), status="pending", events=[], task_result=None,
        initial_reason="verified_omission_supplement", supplement_id=supplement_id,
        supplemented_at=now, supplement=supplement))
    return result


def stop(state, now):
    result = observe(state, now)
    result.update(status="stopped", stopped_at=now)
    ledger = _ledger(result)
    for path, task in ledger["tasks"].items():
        for identity in _pending_manual(ledger, path, task):
            ledger["manual_requests"][identity].update(status="paused", paused_at=now)
    return result


def start(state, rules, startup_tasks, now, reason, timezone=None):
    """An explicitly authorized new cycle; ordinary running recovery uses migrate."""
    if state["status"] != "stopped":
        raise ValueError("新周期只从已核定停止的状态启动")
    if now in _ledger(state)["startup_sessions"]:
        raise ValueError("此启动周期已登记")
    result = reconfigure(state, rules, now, reason, timezone, startup_tasks, fresh_epoch=True)
    result.update(status="running", started_at=now)
    ledger = _ledger(result)
    ledger["startup_sessions"][now] = "fresh"
    for task in result["startup_tasks"]:
        ledger["tasks"].setdefault(task, _empty_task())["pending_startup"].append(now)
    for task in ledger["tasks"].values():
        for identity in task.get("pending_manual", []):
            request = ledger["manual_requests"][identity]
            if request["status"] == "paused":
                request.update(status="pending", resumed_at=now)
    return result


def read_json(path):
    return json.loads(record_path(path).read_text(encoding="utf-8"))


def write_json(path, value, exclusive=False):
    """Atomic replace for parent state; exclusive publication for run files."""
    path = record_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if exclusive:
            try:
                os.link(temporary, path)
            except FileExistsError:
                if read_json(path) != value:
                    raise ValueError("已有不可变文件内容不同: " + str(path))
        else:
            os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("migrate", "observe", "next-wake", "reconfigure",
                                             "reserve", "bind", "accept", "recover", "start", "stop", "receipt",
                                             "deliveries", "delivery", "request-manual", "check-manual", "cancel-manual", "triggers",
                                             "close-cancelled", "supplement-delivery"))
    parser.add_argument("--state")
    parser.add_argument("--thread-id")
    parser.add_argument("--input", required=True, help="操作参数 JSON；receipt 的 manifest/result 也由此引用")
    args = parser.parse_args(argv)
    payload = read_json(args.input)
    if args.operation == "triggers":
        print(canonical({"triggers": triggers(payload)}))
        return 0
    if args.operation == "receipt":
        manifest = read_json(payload["manifest_path"])
        receipt = make_receipt(manifest, payload["child_agent_id"], payload["result"])
        write_json(manifest["receipt_path"], receipt, exclusive=True)
        wake = queue_completion(manifest, receipt)
        print(canonical({"receipt_path": manifest["receipt_path"], "sha256": digest(receipt),
                         "completion_wake": wake["status"]}))
        return 0 if wake["status"] == "queued" else 1
    if not args.state or not args.thread_id:
        parser.error("父操作须指定 --state 和 --thread-id")
    state = read_json(args.state)
    owned(state, args.thread_id)
    # One parent owns the state. The expected hash rejects stale read/modify/write input.
    if payload.get("expected_state_sha256") != digest(state):
        raise ValueError("state 哈希不符，须重读后核对")
    params = {key: value for key, value in payload.items() if key != "expected_state_sha256"}
    if args.operation == "next-wake":
        print(canonical({"next_wake": next_wake(state, **params)}))
        return
    if args.operation == "deliveries":
        if params:
            raise ValueError("deliveries 只接收 state 哈希")
        print(canonical({"deliveries": unfinished_deliveries(state)}))
        return
    if args.operation == "migrate":
        updated = migrate(state, args.thread_id, **params)
    elif args.operation == "accept":
        if set(params) - {"receipt_path", "supplements"} or not isinstance(params.get("supplements", []), list):
            raise ValueError("accept 补充交付参数无效")
        receipt = read_json(params["receipt_path"])
        updated = accept(state, receipt)
        # A published receipt may omit a verified parent step. Commit acceptance
        # and its declared supplement together, never leave a finished-only gap.
        for supplement in params.get("supplements", []):
            updated = supplement_delivery(updated, run_id=receipt["run_id"],
                receipt_sha256=digest(receipt), **supplement)
    elif args.operation == "reserve":
        task_file = Path(task_path(params["task"]))
        if Path(params.pop("definition_path")).resolve() != task_file.resolve():
            raise ValueError("definition_path 与预留任务文件不一致")
        params["definition"] = task_file.read_text(encoding="utf-8")
        updated, manifest = reserve(state, **params)
        write_json(manifest["manifest_path"], manifest, exclusive=True)
    elif args.operation == "request-manual":
        identity = _request_id(params.get("request_id"))
        if identity not in state["parallel"].get("manual_requests", {}):
            path = task_path(params["task"])
            if not Path(path).is_file():
                raise ValueError("手动请求的任务定义文件不存在")
        updated = request_manual(state, **params)
    elif args.operation == "cancel-manual":
        updated = cancel_manual(state, **params)
    else:
        operation = {"observe": observe, "reconfigure": reconfigure, "bind": bind,
                     "recover": recovery_required, "start": start, "stop": stop,
                     "delivery": record_delivery, "close-cancelled": close_cancelled,
                     "check-manual": check_manual, "supplement-delivery": supplement_delivery}[args.operation]
        updated = operation(state, **params)
    # Refuse to overwrite a file changed while this operation was prepared.
    if digest(read_json(args.state)) != digest(state):
        raise ValueError("state 已变化，须重读后核对")
    write_json(args.state, updated)
    output = {"state_sha256": digest(updated), "operation": args.operation}
    if args.operation == "reserve":
        output.update({key: manifest[key] for key in (
            "run_id", "manifest_path", "child_task_name", "expected_child_agent_id"
        )})
    if args.operation in {"request-manual", "check-manual", "cancel-manual"}:
        output.update(request_id=params["request_id"],
                      request=updated["parallel"]["manual_requests"][params["request_id"]])
    print(canonical(output))


if __name__ == "__main__":
    raise SystemExit(main())
