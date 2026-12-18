"""Adapter for the existing macOS zsh function; no live calls during tests."""
from __future__ import annotations

from dataclasses import dataclass
import errno
import math
import os
import signal
import subprocess
import sys

from .transport import TransportResult


# Only static program text and a process label enter argv. The caller-supplied
# recipient/text travel via stdin. Downstream behavior of the user's function is
# outside this adapter's control and must be checked by its authorized caller.
_PROGRAM = r'''
if (( ! $+functions[imessage] )); then
  print -r -- '__notifications_v1_no_interface__'
  exit 78
fi
IFS= read -r -d '' recipient || exit 79
IFS= read -r -d '' message || exit 79
result=$(imessage "$recipient" "$message" 2>/dev/null)
result_code=$?
if [[ $result_code == 0 && $result == *'已提交 iMessage 发送请求'* ]]; then
  print -r -- '__notifications_v1_submitted__'
  exit 0
fi
print -r -- '__notifications_v1_unknown__'
exit 80
'''


def _close_pipes(process):
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def _kill_group(pid):
    """Signal the child's process group with SIGKILL.

    Windows has neither process groups nor SIGKILL, so this raises OSError and
    the caller's process.kill() fallback becomes the only cleanup path there.
    """
    if not hasattr(os, 'killpg') or not hasattr(signal, 'SIGKILL'):
        raise OSError(errno.ENOSYS, 'process group signals are unavailable on this platform')
    os.killpg(pid, signal.SIGKILL)


def _stop(process):
    """Bounded cleanup of this adapter's own session, never the Messages app."""
    try:
        _kill_group(process.pid)
    except OSError:
        try:
            process.kill()
        except OSError:
            pass
    _close_pipes(process)
    try:
        process.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        pass


@dataclass(frozen=True)
class IMessageTransport:
    timeout: float = 60
    name = 'imessage-zsh-v1'

    def __post_init__(self):
        if (isinstance(self.timeout, bool) or not isinstance(self.timeout, (int, float))
                or not math.isfinite(self.timeout) or not 1 <= self.timeout <= 120):
            raise ValueError('invalid_transport_timeout')

    def send(self, recipient: str, message: str) -> TransportResult:
        # Validate here too: public adapter must not allow NUL payload splitting.
        if (not isinstance(recipient, str) or not recipient.strip() or len(recipient) > 512
                or any(c in recipient for c in ('\0', '\n', '\r'))
                or not isinstance(message, str) or not message.strip() or '\0' in message
                or len(message.encode('utf-8')) > 65536):
            raise ValueError('invalid_transport_payload')
        if sys.platform != 'darwin':
            return TransportResult('not_sent', 'interface_unavailable')
        try:
            process = subprocess.Popen(['/bin/zsh', '-ic', _PROGRAM, 'notification-transport'],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, start_new_session=True)
        except OSError:
            # Only Popen construction errors qualify: no child successfully launched.
            return TransportResult('not_sent', 'spawn_failed')
        try:
            stdout, _ = process.communicate(recipient + '\0' + message + '\0', timeout=self.timeout)
        except subprocess.TimeoutExpired:
            _stop(process)
            return TransportResult('unknown', 'timeout')
        except Exception:
            # Communication can fail after the function has submitted a message.
            _stop(process)
            return TransportResult('unknown', 'transport_exception')
        except BaseException:
            _stop(process)
            raise
        finally:
            _close_pipes(process)
        lines = stdout.splitlines()
        last = lines[-1] if lines else ''
        if process.returncode == 0 and last == '__notifications_v1_submitted__':
            return TransportResult('submitted', 'acknowledged', 0)
        if process.returncode == 78 and last == '__notifications_v1_no_interface__':
            return TransportResult('not_sent', 'interface_unavailable', 78)
        return TransportResult('unknown', 'response_uncertain', process.returncode)
