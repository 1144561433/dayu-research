"""Real media preparation plus mocked engines: failures, identity and recovery."""
import copy
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import shutil
import tempfile
import types
import unittest
from unittest.mock import patch

from schemas.file_transactions import lock_ex_nb

from src.research_tools import audio_dual as dual, media, transcription as t, transcript_compare as compare
from src.research_tools.artifacts import read_json_checked
from src.research_tools.media_common import file_identity
from src.research_tools.tests.test_media import make_wave


class RuntimeCLITests(unittest.TestCase):
    def test_cli_passes_explicit_portable_adapter_to_coordinator(self):
        adapter = types.SimpleNamespace(runtime_id='synthetic_portable.v1',
            normalize_options=lambda engine, options: options,
            model_identity=lambda engine, options: {}, run=lambda job, output: {})
        module = types.ModuleType('synthetic_asr_adapter')
        module.create_runtime = lambda: adapter
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary) / 'job.json'
            job.write_text('{}')
            with patch.dict('sys.modules', {'synthetic_asr_adapter': module}), \
                 patch.object(dual, 'run_dual', return_value={
                     'status': 'completed_unreviewed', 'receipt': {}}) as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                code = dual.main(['--job', str(job), '--output', temporary,
                                  '--runtime', 'synthetic_asr_adapter:create_runtime'])
            self.assertEqual(code, 0)
            self.assertIs(run.call_args.kwargs['runtime'], adapter)

    def test_bad_runtime_fails_before_job_read_or_output_creation(self):
        for spec in ('not-a-factory', 'missing_synthetic_adapter:create', 'sys:version',
                     'types:SimpleNamespace'):
            with self.subTest(spec=spec), patch.object(dual, 'run_dual') as run, \
                 patch.object(dual, 'read_json_checked') as read, \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(dual.main(['--job', 'not-read.json', '--output', 'not-created',
                                            '--runtime', spec]), 2)
                run.assert_not_called()
                read.assert_not_called()


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'media tools unavailable')
class DualTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve(); self.audio = self.root/'input.wav'
        make_wave(self.audio)
        models = {}
        for engine, weight in [('whisper','weights.safetensors'), ('qwen','model.safetensors')]:
            m = self.root/engine;m.mkdir();(m/weight).write_bytes(b'fake model, never loaded')
            (m/'config.json').write_text(json.dumps({'model_type':'qwen3_asr'} if engine=='qwen' else {}))
            models[engine]={'model_dir':str(m),'model_id':engine,'model_revision':'test','language':'en'}
        self.job={'schema':'audio_dual_job.v1','input':str(self.audio),'input_sha256':file_identity(self.audio)['sha256'],
                  'title':'Synthetic test','source_description':'Synthetic input only','models':models}
        self.output=self.root/'dual'

    def worker(self, request, timeout):
        return {'raw_result':{'text':'Revenue 17 中文.','segments':[{'start':0,'end':1,'text':'Revenue 17 中文.'}]},
                'backend_version':'mock','effective_parameters':request['job']['parameters']}

    def run_job(self):
        return dual.run_dual(self.job,self.output)

    def test_prepare_once_and_resume_without_model_run(self):
        with patch.object(t,'_call_worker',side_effect=self.worker) as worker, patch.object(media,'prepare',wraps=media.prepare) as prepare:
            first=self.run_job();second=self.run_job()
            self.assertEqual(worker.call_count,2);self.assertEqual(prepare.call_count,1)
        self.assertEqual(first['status'],'completed_unreviewed')
        self.assertEqual(second['listening_review'],'pending')
        self.assertEqual(second['comparison_review'],'pending')
        self.assertNotEqual(first['receipt']['path'],second['receipt']['path'])
        a=read_json_checked(second['engines']['whisper']['result']['path'])[0]
        b=read_json_checked(second['engines']['qwen']['result']['path'])[0]
        self.assertEqual(a['source']['sha256'],b['source']['sha256'])
        r=compare.compare_results(a,b,reference_text='Revenue 18 中文.')
        self.assertEqual(len(r['alignments']),3)
        self.assertEqual(r['listening_review'],'pending')
        self.assertTrue(any(x['kind']=='replace' for x in r['alignments'][1]['blocks']))

    def test_interrupted_export_is_evidence_that_recognition_finished(self):
        with patch.object(t, "_call_worker", side_effect=self.worker), \
                patch.object(dual.audio_pipeline, "export_products", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_job()
        (self.output / "whisper/asr/00001/stage.json").unlink()
        with patch.object(t, "_call_worker", side_effect=self.worker) as worker:
            result = self.run_job()
            self.assertEqual(result["status"], "failed")
            self.assertEqual([c.args[0]["job"]["backend"] for c in worker.call_args_list], ["qwen"])

    def test_missing_stage_does_not_repeat_recognition(self):
        with patch.object(t,'_call_worker',side_effect=self.worker) as worker:
            self.assertEqual(self.run_job()['status'],'completed_unreviewed')
            (self.output/'whisper/asr/00001/stage.json').unlink()
            self.assertEqual(self.run_job()['status'],'failed')
            self.assertEqual(worker.call_count,2)

    def test_evidence_survives_interruption_before_export_and_never_copies_pcm(self):
        root = self.root / "evidence"
        with patch.object(t, "_call_worker", side_effect=self.worker), \
                patch.object(dual.audio_pipeline, "export_products", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                dual.run_dual(self.job, self.output, evidence_root=root)
        folder, = root.iterdir()
        self.assertEqual({p.name for p in folder.iterdir()}, {"request.json", "media.json", "whisper.json"})
        with patch.object(t, "_call_worker", side_effect=self.worker) as worker:
            report = dual.run_dual(self.job, self.output, evidence_root=root)
        self.assertEqual(worker.call_count, 1)
        self.assertEqual(report["evidence_dir"], str(folder))
        self.assertEqual(folder.name, report["prepared"]["sha256"])
        shutil.rmtree(self.output)
        self.assertEqual(file_identity(folder / "request.json")["sha256"], report["request"]["sha256"])
        prepared, _ = read_json_checked(folder / "media.json", folder.name)
        for engine in ("whisper", "qwen"):
            asr, _ = read_json_checked(folder / f"{engine}.json", report["engines"][engine]["result"]["sha256"])
            dual.audio_pipeline.validate_result(asr, {"value": prepared})
            self.assertEqual(asr["listening_review"], "pending")

    def test_conflicting_evidence_is_not_overwritten(self):
        root = self.root / "evidence"
        with patch.object(t, "_call_worker", side_effect=self.worker) as worker:
            first = dual.run_dual(self.job, self.output, evidence_root=root)
            path = Path(first["evidence_dir"]) / "whisper.json"
            path.write_text("changed")
            second = dual.run_dual(self.job, self.output, evidence_root=root)
        self.assertEqual(worker.call_count, 2)
        self.assertEqual(second["status"], "failed")
        self.assertIn("differs from checkpoint", second["engines"]["whisper"]["error"])
        self.assertEqual(path.read_text(), "changed")

    def test_one_engine_failure_does_not_skip_other_and_retry_reuses_success(self):
        def failing(request, timeout):
            if request['job']['backend']=='whisper':raise RuntimeError('synthetic failure')
            return self.worker(request,timeout)
        with patch.object(t,'_call_worker',side_effect=failing): first=self.run_job()
        self.assertEqual(first['status'],'failed');self.assertEqual(first['engines']['qwen']['status'],'completed_unreviewed')
        with patch.object(t,'_call_worker',side_effect=self.worker) as worker: second=self.run_job()
        self.assertEqual(worker.call_count,1);self.assertEqual(second['status'],'completed_unreviewed')
        self.assertTrue((self.output/'whisper/asr/00001/asr.json').is_file())

    def test_export_interruption_resumes_asr_without_recompute(self):
        original=dual.audio_pipeline.export_products
        with patch.object(t,'_call_worker',side_effect=self.worker), patch.object(dual.audio_pipeline,'export_products',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):self.run_job()
        reports=[json.loads(p.read_text()) for p in (self.output/'runs').glob('*.json')]
        self.assertEqual(reports[0]['status'],'interrupted')
        with patch.object(t,'_call_worker',side_effect=self.worker) as worker:
            second=self.run_job()
        self.assertEqual(worker.call_count,1);self.assertEqual(second['status'],'completed_unreviewed')

    def test_changed_model_and_export_bytes_refuse_silent_reuse(self):
        with patch.object(t,'_call_worker',side_effect=self.worker): self.run_job()
        (self.root/'whisper/weights.safetensors').write_bytes(b'changed weights')
        with patch.object(t,'_call_worker',side_effect=AssertionError('must not rerun')):
            second=self.run_job()
        self.assertEqual(second['engines']['whisper']['status'],'failed')
        self.assertIn('model changed',second['engines']['whisper']['error'])
        transcript=self.output/'qwen/export/00001/products/transcript.md'
        transcript.write_text('changed transcript')
        with patch.object(t,'_call_worker',side_effect=AssertionError('must not rerun')):
            third=self.run_job()
        self.assertEqual(third['engines']['qwen']['status'],'failed')
        self.assertIn('Checkpoint artifact changed',third['engines']['qwen']['error'])

    def test_changed_request_rejected_before_resuming(self):
        with patch.object(t,'_call_worker',side_effect=self.worker): self.run_job()
        self.job['models']['whisper']['language']='zh'
        with self.assertRaisesRegex(ValueError,'request changed'): self.run_job()

    def test_rewritten_request_and_job_cannot_change_the_identity_of_old_exports(self):
        with patch.object(t, '_call_worker', side_effect=self.worker) as worker:
            self.run_job()
            path = self.output / 'request.json'
            job = dict(json.loads(path.read_text()), title='Changed', source_description='Other source')
            path.write_text(json.dumps(job))
            with self.assertRaisesRegex(ValueError, 'request changed'):
                dual.run_dual(job, self.output)
            self.assertEqual(worker.call_count, 2)

    def test_adapter_cannot_mutate_canonical_options(self):
        class Adapter(dual.LocalMLXRuntime):
            def run(self, job, output):
                job['language'] = 'de'
                return super().run(job, output)
        with patch.object(t, '_call_worker', side_effect=self.worker):
            report = dual.run_dual(self.job, self.output, runtime=Adapter())
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(list(self.output.glob('*/asr/*/stage.json')), [])

    def test_diagnostics_code_is_machine_success_with_review_pending(self):
        def diagnose(request,timeout):
            r=self.worker(request,timeout);r['raw_result']['segments'][0]['start']=-1;return r
        with patch.object(t,'_call_worker',side_effect=diagnose): r=self.run_job()
        self.assertEqual(r['status'],'completed_with_diagnostics')
        self.assertEqual(r['content_review'],'pending')

    def test_lock_conflict_and_invalid_receipt_are_not_success(self):
        self.output.mkdir()
        with (self.output/'.dual.lock').open('a') as lock:
            lock_ex_nb(lock)
            with self.assertRaisesRegex(ValueError,'already in use'):self.run_job()
        with self.assertRaisesRegex(ValueError,'source.path'):
            media.validate_receipt({'operation':'prepare','decoded':{'duration':1}})

    def test_legacy_receipt_uses_output_audio_without_default_duration(self):
        prepared=media.prepare(self.audio,self.root/'prepared')
        del prepared['schema'];media.validate_receipt(prepared)
        del prepared['output_audio']['duration_seconds']
        with self.assertRaises(ValueError):media.validate_receipt(prepared)

    def test_coordinator_accepts_non_mlx_runtime_and_binds_adapter_identity(self):
        class SyntheticRuntime:
            runtime_id='synthetic_portable.v1'
            calls=0
            def normalize_options(self,engine,options):
                if set(options)!={'revision'}:raise ValueError('explicit synthetic revision required')
                return dict(options)
            def model_identity(self,engine,options):
                return {'synthetic_test_identity':options['revision']}
            def run(self,job,output):
                from src.research_tools.artifacts import write_json_new
                self.calls+=1
                result={'schema':'transcription_result.v1','status':'completed_unreviewed','job':job,
                        'source':file_identity(job['audio_path']),'audio':{'duration_seconds':1},
                        'model_files':{'synthetic_test_identity':job['revision']},
                        'raw_result':{'text':'Synthetic.'},
                        'timestamp_basis':('audio_chunk_bounds_not_word_alignment' if job['backend']=='qwen'
                                           else 'backend_segment_timestamps'),
                        'segments':[{'start':0,'end':1,'text':'Synthetic.'}], 'diagnostics':[],
                        'content_review':'pending','listening_review':'pending'}
                write_json_new(output,result);return result
        runtime=SyntheticRuntime()
        job={**self.job,'runtime_id':runtime.runtime_id,'models':{'whisper':{'revision':'test1'},'qwen':{'revision':'test2'}}}
        with patch.object(t,'run_job',side_effect=AssertionError('no built-in model adapter')):
            first=dual.run_dual(job,self.output,runtime=runtime)
            second=dual.run_dual(job,self.output,runtime=runtime)
        self.assertEqual(first['status'],'completed_unreviewed');self.assertEqual(second['status'],'completed_unreviewed')
        self.assertEqual(runtime.calls,2)
        with patch.object(runtime,'model_identity',return_value={'wrong':'model'}):
            self.assertEqual(dual.run_dual(job,self.root/'wrong',runtime=runtime)['status'],'failed')
            self.assertFalse((self.root/'wrong/whisper/asr/00001/stage.json').exists())
        runtime.runtime_id='synthetic_portable.v2'
        with self.assertRaisesRegex(ValueError,'runtime_id'):
            dual.run_dual(job,self.output,runtime=runtime)

    def test_parent_segments_in_paths_are_normalized_before_binding(self):
        (self.root/'extra').mkdir()
        for engine in ('whisper','qwen'):
            self.job['models'][engine]['model_dir']=str(self.root/'extra'/ '..'/engine)
        self.output=self.root/'extra'/'..'/'dual'
        with patch.object(t,'_call_worker',side_effect=self.worker) as worker:
            first=self.run_job();second=self.run_job()
        self.assertEqual(worker.call_count,2)
        self.assertEqual([first['status'],second['status']],['completed_unreviewed']*2)

    def test_sigterm_is_interruption_and_restores_previous_handler(self):
        previous=signal.getsignal(signal.SIGTERM)
        def terminate(request,timeout):os.kill(os.getpid(),signal.SIGTERM)
        with patch.object(t,'_call_worker',side_effect=terminate),self.assertRaises(KeyboardInterrupt):self.run_job()
        self.assertEqual(signal.getsignal(signal.SIGTERM),previous)
        reports=[json.loads(p.read_text()) for p in (self.output/'runs').glob('*.json')]
        self.assertEqual(reports[0]['status'],'interrupted')
        with patch.object(t,'_call_worker',side_effect=self.worker):
            self.assertEqual(self.run_job()['status'],'completed_unreviewed')


class AlignmentTests(unittest.TestCase):
    def test_full_raw_text_differences_are_not_hidden_by_equal_segments(self):
        def result(engine,text):
            raw={'text':text,'segments':[{'start':0,'end':1,'text':'Revenue was'}]}
            return {'schema':'transcription_result.v1','status':'completed_unreviewed','raw_result':raw,
                    'source':{'sha256':'a'*64},'job':{'backend':engine,'audio_sha256':'a'*64},
                    'audio':{'duration_seconds':1},**t._normalize_result(raw,engine,1)}
        r=compare.compare_results(result('whisper','Revenue was 100, not 10.'),result('qwen','Revenue was 10.'))
        self.assertFalse(r['alignments'][0]['literal_text_equal'])
        self.assertTrue(r['segment_alignments'][0]['literal_text_equal'])
        self.assertEqual(len(r['within_source_alignments']),2)
        self.assertEqual(r['sources']['whisper']['raw_text'],'Revenue was 100, not 10.')
        self.assertEqual(r['sources']['whisper']['segment_ranges_apply_to'],'segment_text')

    def test_short_exact_text_has_no_minimum_window_false_positive(self):
        r=compare.align_text('a short sentence','a short sentence')
        self.assertTrue(r['literal_text_equal']);self.assertEqual([x['kind'] for x in r['blocks']],['equal'])

    def test_literals_and_chinese_offsets_are_preserved(self):
        left='收入 1.5 billion，不下降。';right='收入 1.5 million，下降。'
        r=compare.align_text(left,right)
        changes=[(left[x['left_chars'][0]:x['left_chars'][1]],right[x['right_chars'][0]:x['right_chars'][1]])
                 for x in r['blocks'] if x['kind']!='equal']
        self.assertIn(('billion','million'),changes)
        self.assertTrue(any('不' in a for a,b in changes))
        with self.assertRaisesRegex(ValueError,'token limit'):compare.align_text('a b c','a',max_tokens=2)


if __name__=='__main__': unittest.main()
