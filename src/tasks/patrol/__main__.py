import argparse
import json
import sys
from pathlib import Path

from .core import Control, RPC, notify, readback
from .reminder import run


def main(argv=None):
    parser = argparse.ArgumentParser(description='使用既有唯一控制记录；不创建公司任务、不恢复业务。')
    parser.add_argument('--control', required=True)
    parser.add_argument('--owner', required=True)
    parser.add_argument('--cycle', required=True)
    sub = parser.add_subparsers(dest='action', required=True)
    send = sub.add_parser('notify', help='已核范围内单次steer/在线空闲通知；同key不重发')
    send.add_argument('--company', required=True)
    send.add_argument('--key', required=True)
    send.add_argument('--message-file', required=True)
    send.add_argument('--purpose', choices=['contact', 'guidance', 'stop'], default='contact')
    send.add_argument('--socket', help='省略时使用控制记录transport.socket；只连接已运行实例')
    check = sub.add_parser('readback', help='只读核对原消息进入目标上下文；不推定Agent确认')
    check.add_argument('--key', required=True)
    check.add_argument('--socket')
    sub.add_parser('remind', help='前台运行单实例后台工作器；使用控制记录已启用的提醒计划')
    args = parser.parse_args(argv)
    control = Control(args.control, args.owner, args.cycle)
    if args.action == 'remind':
        run(control)
        return 0
    data = control.read(stopped=args.action == 'readback' or getattr(args, 'purpose', None) == 'stop')
    socket = args.socket or data['transport'].get('socket')
    if not socket:
        parser.error('缺少已核定的运行中App Server socket')
    with RPC(socket) as rpc:
        if args.action == 'notify':
            result = notify(control, rpc, args.company, args.key, Path(args.message_file).read_text(), args.purpose)
        else:
            result = readback(control, rpc, args.key)
    # Complete content and receipts remain in the control record, not repeated in stdout.
    print(json.dumps({k: result.get(k) for k in ['company', 'thread_id', 'clientUserMessageId', 'state', 'turn_id', 'error', 'readback'] if k in result}, ensure_ascii=False))
    return 1 if result['state'] in {'not_sent', 'send_result_unknown', 'sending', 'reserved'} else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
