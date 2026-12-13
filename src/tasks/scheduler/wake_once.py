import argparse
import os
from pathlib import Path
import sys
import time
import subprocess
from datetime import datetime, timezone


def cancellation_reason(state, wake_at, thread_id, epoch, now):
    """Read control state only; never infer completion from missing receipts."""
    # Keep the legacy four-argument timer independent of ledger dependencies.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from src.tasks.scheduler import ledger

    if state["status"] not in {"running", "stopped"}:
        raise ValueError("不支持的调度状态")
    owner = state["thread_id"]
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError("缺少调度所有者")
    ledger.stamp(state["started_at"])
    target = state["next_wake"]
    if target is not None:
        target = ledger.stamp(target)
    replacement_pid = state["pid"]
    if replacement_pid is not None and (type(replacement_pid) is not int or replacement_pid <= 0):
        raise ValueError("等待PID无效")
    # Validate the supported ledger and retain its stopped/manual semantics.
    next_target = ledger.next_wake(state, now)
    if owner != thread_id or state["started_at"] != epoch:
        return "原线程或启动周期已替换"
    if state["status"] == "stopped" and next_target is None:
        return "调度已停止且无获授权的核查事项"
    if target is not None and target != wake_at and replacement_pid not in (None, os.getpid()):
        return "已登记不同目标及PID的替代等待"
    # An idle current timer must still wake the parent: it may have crashed after
    # accepting the final receipt but before installing the next Cron timer.
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="单次等待并向原父线程发送续跑消息")
    parser.add_argument("wake_at")
    parser.add_argument("thread_id")
    parser.add_argument("codex")
    parser.add_argument("message")
    parser.add_argument("--state", type=Path, help="原调度state绝对路径；与--epoch一起传入")
    parser.add_argument("--epoch", help="原调度started_at，不能使用新生成的时刻")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if (args.state is None) != (args.epoch is None):
        parser.error("--state和--epoch须一起传入")
    if args.state is not None and not args.state.is_absolute():
        parser.error("--state须为绝对路径")
    wake_at = datetime.fromisoformat(args.wake_at)
    if wake_at.tzinfo is None or wake_at.utcoffset() is None:
        raise ValueError("等待目标必须带时区")
    if args.epoch is not None:
        epoch_time = datetime.fromisoformat(args.epoch)
        if epoch_time.tzinfo is None or epoch_time.utcoffset() is None:
            raise ValueError("启动周期必须带时区")
    print(f"等待至 {wake_at.isoformat()}", flush=True)
    while True:
        remaining = (wake_at - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            break
        time.sleep(min(60, remaining))
    if args.state is not None:
        try:
            import json
            state = json.loads(args.state.read_text(encoding="utf-8"))
            reason = cancellation_reason(state, wake_at, args.thread_id, args.epoch,
                                         datetime.now(timezone.utc).isoformat())
        except Exception as error:
            # Missing/damaged state requires parent reconciliation, not silence.
            print(f"发送前核对失败（{type(error).__name__}），仍唤醒原父线程核查", flush=True)
        else:
            if reason:
                print(f"已取消旧等待：{reason}；未入队", flush=True)
                return
    subprocess.run(
        [args.codex, "queue", "--thread", args.thread_id, "--message", args.message],
        check=True,
        timeout=30,
    )
    print("续跑消息已入队", flush=True)


if __name__ == "__main__":
    main()
