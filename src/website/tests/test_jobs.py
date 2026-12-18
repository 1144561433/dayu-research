import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from src.website.data import Conflict
from src.website.jobs import Jobs
from src.website.scheduler_bridge import Bridge
from src.website.tests.helpers import fixture


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp,self.settings=fixture();self.addCleanup(self.temp.cleanup)
        self.settings.data['execution']['provider']='business'
        self.settings.data['execution']['scheduler']['thread']='00000000-0000-0000-0000-000000000001'
        self.settings.data['execution']['scheduler']['remote']='unix:///tmp/fake-scheduler.sock'
        self.jobs=Jobs(self.settings,self.settings.root/'state','/fixed/codex-agent-run','/fixed/codex','/private/home')
        self.jobs.connection=Bridge(self.settings,self.settings.root/'bridge-state','/fixed/codex')
        health=patch.object(self.jobs.connection,'status',return_value={'available':True,'state':'connected','message':'合成连接'})
        health.start();self.addCleanup(health.stop)

    def payload(self):
        return {'id':str(uuid.uuid4()),'action':'execute','protocol':'download','prompt':'示例公司，仅示例范围；不实际下载。'}

    def test_fixed_runner_argv_idempotency_and_runtime_failure(self):
        payload=self.payload();self.jobs.submit(payload)
        self.assertEqual(self.jobs.submit(payload)['id'],payload['id'])
        changed=dict(payload,prompt='changed')
        with self.assertRaises(Conflict):self.jobs.submit(changed)
        def process(argv,**kwargs):
            self.assertEqual(argv[0],'/fixed/codex-agent-run');self.assertIn('--full-access',argv);self.assertIn('--no-persist',argv)
            self.assertEqual(argv[argv.index('--cwd')+1],str(self.settings.root));self.assertNotIn('shell',kwargs)
            kwargs['stdout'].write(json.dumps({'schema_version':2,'source':'subagent_report','runtime_exit_code':7,'final_answer':'实际失败'}).encode())
            return type('Result',(),{'returncode':7})()
        with patch('src.website.jobs.subprocess.run',side_effect=process):self.jobs.run_one()
        result=self.jobs.get(payload['id']);self.assertEqual(result['status'],'failed');self.assertEqual(result['result']['exit_code'],7)
        self.assertEqual(len(self.jobs.list()),1)

    def test_zero_exit_is_runtime_finished_not_business_approved(self):
        payload=self.payload();self.jobs.submit(payload)
        def process(argv,**kwargs):
            kwargs['stdout'].write(json.dumps({'schema_version':2,'source':'subagent_report','runtime_exit_code':0,'final_answer':'缺少输入，未下载'}).encode())
            return type('Result',(),{'returncode':0})()
        with patch('src.website.jobs.subprocess.run',side_effect=process):self.jobs.run_one()
        row=self.jobs.get(payload['id']);self.assertEqual(row['status'],'finished');self.assertIn('缺少输入',row['result']['runner']['final_answer'])

    def test_runner_receives_protocol_prefix_before_unchanged_user_input(self):
        self.settings.data['execution']['protocols']['download']['path']='handbook/custom-download.md'
        for key in ('download','transcript','transcript_timeline','extract','qualitative'):
            with self.subTest(protocol=key):
                protocol=self.settings.data['execution']['protocols'][key]['path']
                (self.settings.root/protocol).write_text('合成协议，不执行研究。')
                user_input='公司：示例公司\n用户自行填写的范围与限制\n'
                payload=dict(self.payload(),protocol=key,prompt=user_input)
                self.jobs.submit(payload)
                def process(argv,**kwargs):
                    prompt=Path(argv[argv.index('--prompt-file')+1]).read_text()
                    prefix='阅读并执行 '+protocol+' 协议，严格遵循 AGENTS.md。\n'
                    self.assertIn('用户任务：\n'+prefix+user_input,prompt)
                    self.assertEqual(prompt.count(prefix),1)
                    kwargs['stdout'].write(json.dumps({'schema_version':2,'source':'subagent_report','runtime_exit_code':0,'final_answer':'合成核对完成'}).encode())
                    return type('Result',(),{'returncode':0})()
                with patch('src.website.jobs.subprocess.run',side_effect=process):
                    self.jobs.run_one()
                row=self.jobs.get(payload['id'])
                self.assertEqual(row['status'],'finished',row['result'])
                self.assertEqual(row['payload']['prompt'],user_input)

    def test_protocol_defaults_and_explicit_input_survive_the_runner_boundary(self):
        self.settings.data['execution']['protocols']['custom']={'name':'合成扩展入口','path':'handbook/custom.md'}
        from src.website.activities import activities
        from src.website.tests.helpers import example_activity
        example_activity(self.settings.root)
        for protocol in self.settings.data['execution']['protocols']:
            if protocol=='schedule':
                continue
            entry=self.settings.data['execution']['protocols'][protocol]['path']
            original=f'合成协议 {protocol}：未填期间采用本协议默认期间；明确输入优先。\n'
            # Bytes, not text: write_text would emit os.linesep on Windows and the
            # runner hashes the file bytes, which must equal original.encode().
            (self.settings.root/entry).write_bytes(original.encode())
            for user in ('公司：示例公司（HK:00700、US:EXAMPLE）',
                         '公司：示例公司\n期间：2022Q1 至2023Q4\n目标市场：HK\n用途：仅港股主来源\n信息截止日：2024-01-31\n'):
                payload=dict(self.payload(),protocol=protocol,prompt=user)
                if protocol == 'activity':
                    payload['activities'] = [activities(self.settings)['items'][0]['selection']]
                self.jobs.submit(payload)
                def process(argv,**kwargs):
                    directory=Path(argv[argv.index('--prompt-file')+1]).parent
                    prompt=(directory/'prompt.md').read_text()
                    self.assertTrue(prompt.endswith(user))
                    self.assertIn('公司登记分工',prompt)
                    self.assertIn('研究取数与截止',prompt)
                    self.assertIn('定性与估值的独立挑战',prompt)
                    self.assertIn('非独立复查及原因',prompt)
                    self.assertIn('用户明确输入优先',prompt)
                    self.assertIn('未填写的可选项采用本轮协议内置默认值',prompt)
                    self.assertIn('仅暂停依赖该输入或裁决的部分',prompt)
                    self.assertIn('继续可独立执行的工作',prompt)
                    self.assertIn('不等于授权全部上市市场',prompt)
                    self.assertIn('调用其他协议时继承已核输入',prompt)
                    self.assertIn('不代替入库批准',prompt)
                    self.assertNotIn('缺输入或需用户裁决时停止',prompt)
                    self.assertEqual((directory/'protocol.md').read_text(),original)
                    versions=json.loads((directory/'versions.json').read_text())
                    import hashlib
                    self.assertEqual(versions['protocol'],entry)
                    self.assertEqual(versions['protocol_sha256'],hashlib.sha256(original.encode()).hexdigest())
                    self.assertEqual(json.loads((directory/'input.json').read_text())['prompt'],user)
                    kwargs['stdout'].write(json.dumps({'schema_version':2,'source':'subagent_report','runtime_exit_code':0,'final_answer':'合成结果'}).encode())
                    return type('Result',(),{'returncode':0})()
                with patch('src.website.jobs.subprocess.run',side_effect=process):
                    self.jobs.run_one()
                self.assertEqual(self.jobs.get(payload['id'])['status'],'finished')

    def test_continuation_keeps_original_resolved_range_despite_new_protocol_defaults(self):
        original=self.payload();original['prompt']='公司：示例公司'
        self.jobs.submit(original)
        prompts=[]
        def process(argv,**kwargs):
            prompts.append(Path(argv[argv.index('--prompt-file')+1]).read_text())
            kwargs['stdout'].write(json.dumps({'schema_version':2,'source':'subagent_report','runtime_exit_code':0,'final_answer':'已核定期间2020Q1至2025Q4；截止2026-01-01；Asia/Shanghai'}).encode())
            return type('Result',(),{'returncode':0})()
        with patch('src.website.jobs.subprocess.run',side_effect=process):
            self.jobs.run_one()
            prior=(self.jobs.state/original['id']/'protocol.md').read_bytes()
            (self.settings.root/'handbook/财报下载.md').write_text('更新协议默认期间，不得重算已核范围。')
            followup=dict(self.payload(),parent_id=original['id'],prompt='继续原任务。补充说明：仅补缺件。')
            self.jobs.submit(followup);self.jobs.run_one()
        self.assertIn(str(self.jobs.state/original['id']),prompts[1])
        self.assertIn('沿用原任务已核定的公司、目标市场、期间、清单、固定截止日及时区',prompts[1])
        self.assertIn('不因本次缺省而按新的启动日重算',prompts[1])
        self.assertIn('原核定范围无法恢复时，仅暂停依赖部分',prompts[1])
        self.assertNotIn('未填写的可选项采用本轮协议内置默认值',prompts[1])
        self.assertIn('接续说明（RESUME）',prompts[1])
        self.assertIn('禁止静默切换',prompts[1])
        self.assertIn('先按原身份对账',prompts[1])
        self.assertIn('不代替入库批准',prompts[1])
        self.assertTrue(prompts[1].endswith(followup['prompt']))
        self.assertEqual((self.jobs.state/original['id']/'protocol.md').read_bytes(),prior)
        self.assertEqual(self.jobs.get(followup['id'])['payload']['prompt'],followup['prompt'])

    def test_task_snapshot_custom_paths_and_byte_hashes_preserve_versions(self):
        import hashlib
        info=self.jobs.scheduler()
        info.update(tasks_directory='config/custom-tasks',crontab='config/custom-cron',state='orch/custom-state.json')
        directory=self.settings.root/info['tasks_directory'];directory.mkdir()
        task='任务定义：仅港股主来源\r\n保留前导零00700\r\n'.encode()
        cron='CRON_TZ=Asia/Hong_Kong\r\n0 8 * * * config/custom-tasks/港股任务.md\r\n'.encode()
        (directory/'港股任务.md').write_bytes(task);(self.settings.root/info['crontab']).write_bytes(cron)
        snapshot=self.jobs.task_snapshot();item=snapshot['items'][0]
        self.assertEqual(item['definition'].encode(),task)
        self.assertEqual(snapshot['crontab'].encode(),cron)
        self.assertEqual(item['version'],{'task_sha256':hashlib.sha256(task).hexdigest(),'crontab_sha256':hashlib.sha256(cron).hexdigest()})
        payload={'id':str(uuid.uuid4()),'action':'schedule','operation':'run','scope':'whole','task':item['name'],'version':item['version']}
        self.jobs.submit(payload)
        (directory/'港股任务.md').write_bytes(task+'并发新增'.encode())
        with patch('src.website.jobs.subprocess.run') as runner:
            self.jobs.run_one();runner.assert_not_called()
        self.assertEqual(self.jobs.get(payload['id'])['status'],'failed')

    def test_split_utf8_log(self):
        payload=self.payload()
        self.jobs.submit(payload)
        log=self.jobs.state/payload['id']/'stdout'
        log.parent.mkdir(exist_ok=True)
        text='a'*65535+'中文'
        log.write_text(text)
        page=self.jobs.log(payload['id'],'stdout',0)
        self.assertFalse(page['eof'])
        tail=self.jobs.log(payload['id'],'stdout',page['next_offset'])
        self.assertEqual(page['text']+tail['text'],text)

    def test_schedule_queue_is_not_applied_until_matching_receipt(self):
        tasks=self.jobs.tasks();target=tasks['items'][0]
        payload={'id':str(uuid.uuid4()),'action':'schedule','operation':'update','task':target['name'],'definition':target['definition'],'schedule':'Asia/Shanghai 每小时','version':target['version']}
        self.jobs.submit(payload)
        def process(argv,**kwargs):
            self.assertEqual(argv[:4],['/fixed/codex','queue','--remote','unix:///tmp/fake-scheduler.sock'])
            self.assertEqual(argv[argv.index('--thread')+1],self.settings.data['execution']['scheduler']['thread'])
            return type('Result',(),{'returncode':0})()
        with patch('src.website.jobs.subprocess.run',side_effect=process):self.jobs.run_one()
        self.assertEqual(self.jobs.get(payload['id'])['status'],'submitted')
        rel=self.settings.data['execution']['scheduler']['receipts_directory']
        path=self.settings.root/rel/(payload['id']+'.json')
        path.write_text('{}')
        bad=next(j for j in self.jobs.list() if j['id']==payload['id'])
        self.assertEqual(bad['status'],'submitted')
        self.assertTrue(bad['receipt_error'])
        path.write_text(json.dumps({'request_id':payload['id'],'task':target['name'],'operation':'update','status':'applied','summary':'  '}))
        self.assertEqual(self.jobs.get(payload['id'])['status'],'submitted')
        path.write_text(json.dumps({'request_id':payload['id'],'task':target['name'],'operation':'update','status':'applied','summary':'原调度已按协议完成维护'}))
        self.assertEqual(self.jobs.get(payload['id'])['status'],'applied')

    def test_restart_never_replays_unknown_or_interrupted_side_effects(self):
        payload=self.payload();self.jobs.submit(payload)
        self.jobs.update(payload['id'],'running',{})
        waiting=self.payload();self.jobs.submit(waiting)
        restored=Jobs(self.settings,self.jobs.state,'runner','codex','home')
        self.assertEqual(restored.get(payload['id'])['status'],'interrupted')
        self.assertFalse(restored.run_one())
        self.assertEqual(restored.get(waiting['id'])['status'],'queued')
        with self.assertRaises(ValueError):restored.reconcile(payload['id'],False)
        self.assertEqual(restored.reconcile(payload['id'],True)['status'],'interrupted_checked')

    def manual_payload(self):
        target = self.jobs.tasks()['items'][0]
        return {'id': str(uuid.uuid4()), 'action': 'schedule', 'operation': 'run', 'scope': 'whole', 'task': target['name'], 'version': target['version']}

    def test_scope_required_and_legacy_queue_never_expands(self):
        payload = self.manual_payload()
        del payload['scope']
        for data in [payload] + [dict(payload, scope=x) for x in ('', ' ', ' whole', None, {}, 'x'*5001)]:
            with self.assertRaisesRegex(ValueError, '范围'):
                self.jobs.submit(data)
        with self.jobs.db() as db:
            db.execute("INSERT INTO jobs VALUES (?,?, 'queued', 'old', 'old', NULL)",
                       (payload['id'], json.dumps(payload, ensure_ascii=False, sort_keys=True)))
        with patch.object(self.jobs.connection, 'submit') as submit:
            self.assertTrue(self.jobs.run_one())
            submit.assert_not_called()
        self.assertEqual(self.jobs.submit(payload)['status'], 'needs_input')
        self.assertNotIn('scope', self.jobs.get(payload['id'])['payload'])

    def test_limited_request_keeps_snapshot_and_scope(self):
        scope = '仅示例公司年度股东大会，截止 2026-03-31。\n只补文字稿，不通知。'
        payload = dict(self.manual_payload(), scope=scope)
        self.jobs.submit(payload)
        with self.assertRaises(Conflict):
            self.jobs.submit(dict(payload, scope='whole'))
        with patch('src.website.scheduler_bridge.subprocess.run') as run:
            run.return_value.returncode = 0
            self.jobs.run_one()
        args = run.call_args.args[0]
        message = args[args.index('--message')+1]
        stored = json.loads((self.settings.root/'records/website/requests'/(payload['id']+'.json')).read_text())
        self.assertEqual(stored['scope'], scope)
        self.assertIn(json.dumps(stored, ensure_ascii=False, sort_keys=True), message)
        self.assertIn('check-manual', message)
        self.assertNotIn('此入口请求整项', message)
        self.assertEqual(self.jobs.get(payload['id'])['status'], 'submitted')

    def test_manual_request_is_idempotent_and_uses_the_protocol_command(self):
        payload = self.manual_payload()
        self.jobs.submit(payload); self.jobs.submit(payload)
        with self.assertRaises(ValueError):
            self.jobs.submit({**self.manual_payload(), 'definition': 'must not overwrite task'})
        before = (self.settings.root / 'config/schedule/crontab').read_bytes()
        messages = []
        def process(argv, **kwargs):
            messages.append(argv[argv.index('--message') + 1])
            self.assertEqual(argv[:4], ['/fixed/codex', 'queue', '--remote', 'unix:///tmp/fake-scheduler.sock'])
            self.assertEqual(kwargs['timeout'], 30)
            return type('Result', (), {'returncode': 0})()
        with patch('src.website.jobs.subprocess.run', side_effect=process):
            self.assertTrue(self.jobs.run_one())
            self.assertFalse(self.jobs.run_one())
        self.assertEqual(len(messages), 1)
        self.assertIn('立即执行：config/schedule/tasks/示例.md', messages[0])
        self.assertIn('request_id=' + payload['id'], messages[0])
        self.assertIn('实际受理时刻', messages[0])
        stored = json.loads((self.settings.root / 'records/website/requests' / (payload['id'] + '.json')).read_text())
        self.assertEqual(stored['scope'], 'whole')
        self.assertEqual(stored['web_submitted_at'], self.jobs.get(payload['id'])['created'])
        self.assertNotIn('requested_at', stored)
        self.assertEqual(before, (self.settings.root / 'config/schedule/crontab').read_bytes())
        self.assertEqual(self.jobs.get(payload['id'])['status'], 'submitted')
        receipt = self.settings.root / self.jobs.scheduler()['receipts_directory'] / (payload['id'] + '.json')
        receipt.write_text(json.dumps({'request_id': payload['id'], 'task': payload['task'], 'operation': 'run', 'status': 'applied', 'summary': '已登记，等待容量'}))
        self.assertEqual(self.jobs.get(payload['id'])['status'], 'applied')
        self.assertEqual(self.jobs.submit(payload)['id'], payload['id'])
        new_request = self.manual_payload()
        self.assertNotEqual(new_request['id'], payload['id'])
        self.jobs.submit(new_request)

    def test_manual_request_stale_definition_or_offline_never_calls_queue(self):
        payload = self.manual_payload(); self.jobs.submit(payload)
        (self.settings.root / 'config/schedule/tasks/示例.md').write_text('changed task')
        with patch('src.website.jobs.subprocess.run') as process:
            self.jobs.run_one(); process.assert_not_called()
        self.assertEqual(self.jobs.get(payload['id'])['status'], 'failed')
        other = self.manual_payload(); self.jobs.submit(other)
        with patch.object(self.jobs.connection, 'status', return_value={'available': False, 'message': '合成离线'}), patch('src.website.jobs.subprocess.run') as process:
            self.jobs.run_one(); process.assert_not_called()
        self.assertEqual(self.jobs.get(other['id'])['status'], 'failed')

    def test_queue_timeout_is_unknown_and_never_automatically_retried(self):
        import subprocess
        payload = self.manual_payload(); self.jobs.submit(payload)
        with patch('src.website.jobs.subprocess.run', side_effect=subprocess.TimeoutExpired('codex queue', 30)) as process:
            self.jobs.run_one()
            self.assertEqual(self.jobs.get(payload['id'])['status'], 'unknown')
            self.assertFalse(self.jobs.run_one())
            self.assertEqual(process.call_count, 1)

    def test_malformed_runner_retains_actual_exit_and_original_logs(self):
        payload=self.payload();self.jobs.submit(payload)
        def process(argv,**kwargs):
            kwargs['stdout'].write(b'not JSON');return type('Result',(),{'returncode':17})()
        with patch('src.website.jobs.subprocess.run',side_effect=process):self.jobs.run_one()
        result=self.jobs.get(payload['id'])
        self.assertEqual(result['status'],'failed');self.assertEqual(result['result']['exit_code'],17)
        self.assertEqual(self.jobs.log(payload['id'],'stdout',0)['text'],'not JSON')

    def test_followup_reuses_same_task_context_without_persistent_session(self):
        payload=self.payload();self.jobs.submit(payload);self.jobs.update(payload['id'],'finished',{})
        followup=dict(self.payload(),parent_id=payload['id'],prompt='用户补充本任务范围')
        self.jobs.submit(followup)
        self.assertEqual(self.jobs.get(followup['id'])['payload']['parent_id'],payload['id'])
        with self.assertRaises(ValueError):self.jobs.submit(dict(self.payload(),parent_id=str(uuid.uuid4())))

    def test_invalid_final_answer_is_not_treated_as_successful_runtime(self):
        payload=self.payload();self.jobs.submit(payload)
        def process(argv,**kwargs):
            kwargs['stdout'].write(json.dumps({'schema_version':2,'source':'subagent_report','runtime_exit_code':0,'final_answer':{'invalid':'object'}}).encode())
            return type('Result',(),{'returncode':0})()
        with patch('src.website.jobs.subprocess.run',side_effect=process):self.jobs.run_one()
        result=self.jobs.get(payload['id'])
        self.assertEqual(result['status'],'failed');self.assertEqual(result['result']['exit_code'],0)

    def test_invalid_fields_and_stale_task_version_are_rejected(self):
        with self.assertRaises(ValueError):self.jobs.submit(dict(self.payload(),cwd='/'))
        with self.assertRaises(ValueError):self.jobs.submit(dict(self.payload(),protocol='schedule'))
        self.settings.data['execution']['provider']=None
        with self.assertRaises(ValueError):self.jobs.submit(self.payload())
        tasks=self.jobs.tasks();target=tasks['items'][0]
        payload={'id':str(uuid.uuid4()),'action':'schedule','operation':'delete','task':target['name'],'definition':'','schedule':'','version':target['version']}
        (self.settings.root/'config/schedule/crontab').write_text('# concurrent change')
        with self.assertRaises(Conflict):self.jobs.submit(payload)

    def test_old_interrupted_request_remains_visible_beyond_recent_limit(self):
        old=self.payload();self.jobs.submit(old);self.jobs.update(old['id'],'running',{})
        for _ in range(101):self.jobs.submit(self.payload())
        self.assertIn(old['id'], [row['id'] for row in self.jobs.list()])
        restored=Jobs(self.settings,self.jobs.state,'runner','codex','home')
        self.assertIn(old['id'],[row['id'] for row in restored.list()])
        self.assertFalse(restored.run_one())
