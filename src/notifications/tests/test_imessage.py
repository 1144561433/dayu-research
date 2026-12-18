import os
import hashlib
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.notifications import IMessageTransport, read_receipt, send_once
from src.notifications.imessage import _PROGRAM


class TransportTests(unittest.TestCase):
    def setUp(self):
        platform_patch = patch('src.notifications.imessage.sys.platform', 'darwin')
        platform_patch.start()
        self.addCleanup(platform_patch.stop)
        # All adapter fault tests use mock processes; never signal a real PID.
        signal_patch = patch('src.notifications.imessage._kill_group')
        self.killpg = signal_patch.start()
        self.addCleanup(signal_patch.stop)

    def process(self, returncode=0, stdout='__notifications_v1_submitted__\n'):
        process = Mock()
        process.communicate.return_value = (stdout, '')
        process.returncode = returncode
        process.pid = 999999999
        return process

    def test_payload_in_stdin_not_argv_and_timeout_applied(self):
        process = self.process()
        with patch('src.notifications.imessage.subprocess.Popen', return_value=process) as run:
            actual = IMessageTransport(7).send('SYNTHETIC_TOKEN', 'private body "\n$()`')
        self.assertEqual(actual.status, 'submitted')
        args, kwargs = run.call_args
        self.assertNotIn('SYNTHETIC_TOKEN', repr(args))
        self.assertNotIn('private body', repr(args))
        self.assertTrue(kwargs['start_new_session'])
        process.communicate.assert_called_once_with('SYNTHETIC_TOKEN\0private body "\n$()`\0', timeout=7)

    def test_non_macos_never_starts_shell(self):
        for platform_name in ('linux', 'win32'):
            with self.subTest(platform=platform_name), \
                 patch('src.notifications.imessage.sys.platform', platform_name), \
                 patch('src.notifications.imessage.subprocess.Popen') as run:
                result = IMessageTransport().send('SYNTHETIC_TOKEN', 'body')
            self.assertEqual((result.status, result.reason), ('not_sent', 'interface_unavailable'))
            run.assert_not_called()

    def test_response_classification(self):
        for returncode, stdout, status in ((0, 'unconfirmed', 'unknown'),
                (0, '启动横幅 已提交 iMessage 发送请求', 'unknown'),
                (1, '__notifications_v1_submitted__\n', 'unknown'),
                (0, 'startup\n__notifications_v1_submitted__\n', 'submitted'),
                (78, '__notifications_v1_no_interface__\n', 'not_sent')):
            with self.subTest(returncode=returncode, stdout=stdout), patch(
                    'src.notifications.imessage.subprocess.Popen',
                    return_value=self.process(returncode, stdout)):
                self.assertEqual(IMessageTransport().send('SYNTHETIC_TOKEN', 'body').status, status)

    def test_timeout_and_spawn_failure_are_distinct(self):
        with patch('src.notifications.imessage.subprocess.Popen', side_effect=FileNotFoundError('private')):
            result = IMessageTransport().send('SYNTHETIC_TOKEN', 'body')
        self.assertEqual(result.status, 'not_sent')
        self.assertNotIn('private', repr(result))
        process = self.process()
        process.communicate.side_effect = subprocess.TimeoutExpired('private', 1)
        with patch('src.notifications.imessage.subprocess.Popen', return_value=process):
            result = IMessageTransport().send('SYNTHETIC_TOKEN', 'body')
        self.assertEqual(result.status, 'unknown')
        self.assertNotIn('private', repr(result))
        self.killpg.assert_called_once()
        process.wait.assert_called_once_with(timeout=2)

    def test_communication_oserror_after_start_is_unknown(self):
        process = self.process()
        process.communicate.side_effect = OSError('private data after possible submission')
        with patch('src.notifications.imessage.subprocess.Popen', return_value=process):
            result = IMessageTransport().send('SYNTHETIC_TOKEN', 'body')
        self.assertEqual(result.status, 'unknown')
        self.assertNotIn('private', repr(result))
        process.wait.assert_called_once_with(timeout=2)

    def test_interrupt_cleans_up_own_process_and_propagates(self):
        process = self.process()
        process.communicate.side_effect = KeyboardInterrupt
        with patch('src.notifications.imessage.subprocess.Popen', return_value=process):
            with self.assertRaises(KeyboardInterrupt):
                IMessageTransport().send('SYNTHETIC_TOKEN', 'body')
        self.killpg.assert_called_once()
        process.wait.assert_called_once_with(timeout=2)

    def test_invalid_timeout_and_payload_no_invocation(self):
        for value in (0, -1, 121, True, float('nan'), float('inf'), '60'):
            with self.assertRaises(ValueError):
                IMessageTransport(value)
        with patch('src.notifications.imessage.subprocess.Popen') as run:
            for recipient, body in (('', 'body'), ('x\0y', 'body'), ('x', ''), ('x', 'a\0b')):
                with self.assertRaises(ValueError):
                    IMessageTransport().send(recipient, body)
            run.assert_not_called()

    @unittest.skipUnless(Path('/bin/zsh').is_file(), 'zsh fixture requires zsh')
    def test_static_wrapper_with_fake_function_only(self):
        # -df skips rc files; this function shadows any external imessage.
        # No real recipient, user configuration, AppleScript or Messages is used.
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp)/'must-not-exist'
            body = f'中文 \nquotes " \' \\ ; $(touch {marker}) `touch {marker}`'
            fake = '''imessage() {
              [[ "$1" == SYNTHETIC_TOKEN && "$2" == "$SYNTHETIC_EXPECTED" ]] || return 3
              print -r -- '已提交 iMessage 发送请求'
            }
            '''
            result = subprocess.run(['/bin/zsh', '-dfc', fake + _PROGRAM],
                                    input='SYNTHETIC_TOKEN\0' + body + '\0', text=True,
                                    capture_output=True, timeout=5,
                                    env={'PATH': '/usr/bin:/bin', 'SYNTHETIC_EXPECTED': body})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), '__notifications_v1_submitted__')
            self.assertFalse(marker.exists())

    @unittest.skipUnless(Path('/bin/zsh').is_file(), 'zsh fixture requires zsh')
    def test_real_post_submission_read_error_cannot_resend(self):
        # Exercise real Popen/communicate/os.read, but replace the child command
        # with a non-network fake function under -dfc (no user configuration).
        real_popen, real_read = subprocess.Popen, os.read
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            counter, artifact = root/'fake-submissions', root/'result.md'
            artifact.write_text('Synthetic reviewed result')
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            fake = ('imessage() { print called >> ' + shlex.quote(str(counter))
                    + "; print -r -- '已提交 iMessage 发送请求'; }\n")
            def launch(_argv, **kwargs):
                return real_popen(['/bin/zsh', '-dfc', fake + _PROGRAM], **kwargs)
            def read(fd, count):
                data = real_read(fd, count)
                if b'__notifications_v1_submitted__' in data:
                    raise OSError('synthetic read failure after fake submission')
                return data
            args = dict(message='Synthetic body', recipient='SYNTHETIC_TOKEN',
                        artifacts={artifact: digest}, authorized=True, transport=IMessageTransport())
            with patch('src.notifications.imessage.subprocess.Popen', side_effect=launch) as popen, \
                 patch('src.notifications.imessage.os.read', side_effect=read):
                first = send_once(root/'store', 'job-regression', **args)
                second = send_once(root/'store', 'job-regression', retry_not_sent=True, **args)
            self.assertEqual(first['status'], 'unknown')
            self.assertEqual(second['status'], 'unknown')
            self.assertEqual(counter.read_text().splitlines(), ['called'])
            self.assertEqual(popen.call_count, 1)
            self.assertEqual(len(read_receipt(root/'store', 'job-regression')['attempts']), 1)


if __name__ == '__main__':
    unittest.main()
