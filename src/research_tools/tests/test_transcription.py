from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import wave

from src.research_tools import transcription as t


class TranscriptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.audio = self.base / "audio.wav"
        with wave.open(str(self.audio), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\0\0" * 32000)
        self.model = self.base / "model"
        self.model.mkdir()
        (self.model / "config.json").write_text("{}")
        (self.model / "weights.safetensors").write_bytes(b"synthetic test weights")
        self.job = {"schema": t.SCHEMA, "audio_path": str(self.audio),
                    "audio_sha256": hashlib.sha256(self.audio.read_bytes()).hexdigest(),
                    "backend": "whisper", "model_dir": str(self.model),
                    "model_id": "synthetic", "model_revision": "test-only", "language": "en"}
        self.raw = {"text": "Keep -17 and 中文.", "language": "en", "segments": [
            {"id": 5, "start": 0.0, "end": 2.0, "text": "Keep -17 and 中文.",
             "words": [{"word": "-17", "start": 0.2, "end": 0.4}], "avg_logprob": -0.5}]}

    def tearDown(self):
        self.tmp.cleanup()

    def response(self, request, timeout):
        self.assertTrue(Path(request["audio_snapshot"]).is_file())
        self.assertNotEqual(request["audio_snapshot"], str(self.audio))
        self.assertEqual(Path(request["audio_snapshot"]).read_bytes(), self.audio.read_bytes())
        self.assertEqual(request["job"]["parameters"], t._WHISPER_DEFAULTS)
        return {"raw_result": self.raw, "backend_version": "fake-for-test",
                "effective_parameters": request["job"]["parameters"]}

    def test_worker_nonfinite_statistics_preserve_text_and_invalid_times_stay_invalid(self):
        import os
        import numpy as np
        self.raw['segments'][0]['avg_logprob'] = np.float32('-inf')
        encoded = t._json_backend_result({'raw_result': self.raw, 'backend_version': 'test', 'effective_parameters': {}})
        with patch.object(t, '_call_worker', return_value=encoded):
            finite_times = t.run_job(self.job, self.base / 'finite-times.json')
        self.assertEqual(finite_times['status'], 'completed_with_diagnostics')
        self.assertEqual(finite_times['timestamp_coverage']['valid_interval_union_seconds'], 2)
        self.raw['segments'][0]['start'] = float('nan')
        request = self.base / 'request.json'
        response = self.base / 'worker-response.json'
        request.write_text('{}')
        with patch.dict(os.environ, {'HF_HUB_OFFLINE': '1'}), patch.object(t, '_run_backend', return_value={
                'raw_result': self.raw, 'backend_version': 'test', 'effective_parameters': {}}):
            self.assertEqual(t.main(['_worker', '--request', str(request), '--response', str(response)]), 0)
        encoded = t.strict_json_loads(response.read_bytes())
        self.assertEqual(encoded['raw_result']['text'], self.raw['text'])
        self.assertIsNone(encoded['raw_result']['segments'][0]['avg_logprob'])
        self.assertEqual({d['original'] for d in encoded['serialization_diagnostics']}, {'-inf', 'nan'})
        with patch.object(t, '_call_worker', return_value=encoded):
            result = t.run_job(self.job, self.base / 'result.json')
        self.assertEqual(result['status'], 'completed_with_diagnostics')
        self.assertEqual(result['listening_review'], 'pending')
        self.assertEqual(result['timestamp_coverage']['valid_interval_union_seconds'], 0)
        self.assertTrue(any(d['code'] == 'backend_nonfinite_number' for d in result['diagnostics']))
        self.assertTrue(any(d['code'] != 'backend_nonfinite_number' for d in result['diagnostics']))

    def test_complete_raw_preservation_and_model_identity(self):
        target = self.base / "result.json"
        with patch.object(t, "_call_worker", self.response):
            result = t.run_job(self.job, target)
        self.assertEqual(result, json.loads(target.read_text()))
        self.assertEqual(result["status"], "completed_unreviewed")
        self.assertEqual(result["raw_result"], self.raw)
        self.assertEqual(result["segments"], self.raw["segments"])
        self.assertEqual(result["listening_review"], "pending")
        self.assertIn("weights.safetensors", result["model_files"]["files"])
        self.assertEqual(result["timestamp_coverage"]["valid_interval_union_seconds"], 2)

    def test_job_rejects_unknown_and_ineffective_fields(self):
        bad = [{**self.job, "surprise": 1}, {**self.job, "schema": "wrong"},
               {**self.job, "parameters": {"language": "zh"}},
               {**self.job, "parameters": {"temperature": True}},
               {**self.job, "parameters": {"temperature": float("nan")}},
               {**self.job, "parameters": {"word_timestamps": 1}},
               {**self.job, "timeout_seconds": 0}, {**self.job, "model_revision": ""},
               {**self.job, "backend": "parakeet", "language": "en"},
               {**self.job, "backend": "parakeet", "language": "auto",
                "parameters": {"chunk_duration": 10, "overlap_duration": 10}},
               {**self.job, "backend": "parakeet", "language": "auto",
                "parameters": {"max_words": True}}]
        for job in bad:
            with self.subTest(job=job), self.assertRaises(ValueError):
                t.validate_job(job)

    def test_existing_output_never_loads_worker(self):
        target = self.base / "old.json"
        target.write_text("old evidence")
        with patch.object(t, "_call_worker") as worker, self.assertRaises(FileExistsError):
            t.run_job(self.job, target)
        worker.assert_not_called()
        self.assertEqual(target.read_text(), "old evidence")

    def test_output_symlink_never_overwritten(self):
        target = self.base / "symlink.json"
        target.symlink_to(self.base / "missing.json")
        with self.assertRaises(FileExistsError):
            t.run_job(self.job, target)
        self.assertTrue(target.is_symlink())

    def test_changed_source_rejected_before_inference(self):
        self.audio.write_bytes(self.audio.read_bytes() + b"changed")
        target = self.base / "result.json"
        with patch.object(t, "_call_worker") as worker, self.assertRaises(ValueError):
            t.run_job(self.job, target)
        worker.assert_not_called()
        self.assertFalse(target.exists())

    def test_empty_wav_and_bad_qwen_metadata_are_failed_preflights(self):
        source = self.base / 'job.json'
        target = self.base / 'result.json'
        for backend in ('qwen', 'whisper'):
            if backend == 'qwen':
                (self.model / 'config.json').write_text('[]')
            else:
                self.audio.write_bytes(b'')
            job = dict(self.job, backend=backend, audio_sha256=hashlib.sha256(self.audio.read_bytes()).hexdigest())
            source.write_text(json.dumps(job))
            with redirect_stderr(io.StringIO()):
                self.assertEqual(t.main(['run', '--job', str(source), '--output', str(target)]), 2)
            self.assertFalse(target.exists())

    def test_weights_cannot_be_metadata_or_empty(self):
        (self.model / 'config.json').write_text('{"model_type":"qwen3_asr"}')
        (self.model / 'model.safetensors.index.json').write_text('{"weight_map":{"x":"config.json"}}')
        with self.assertRaises(ValueError):
            t._model_files(str(self.model), 'qwen')
        (self.model / 'weights.safetensors').write_bytes(b'')
        with self.assertRaises(ValueError):
            t._model_files(str(self.model), 'whisper')

    def test_wrong_wav_format_and_truncation_rejected(self):
        with wave.open(str(self.base / "stereo.wav"), "wb") as wav:
            wav.setparams((2, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\0" * 100)
        with self.assertRaises(ValueError):
            t._wav_info(self.base / "stereo.wav")
        self.audio.write_bytes(self.audio.read_bytes()[:-10])
        with self.assertRaises(ValueError):
            t._wav_info(self.audio)

    def test_no_local_weights_or_model_symlink_rejected(self):
        (self.model / "weights.safetensors").unlink()
        with self.assertRaises(ValueError):
            t.run_job(self.job, self.base / "result.json")
        (self.model / "weights.safetensors").symlink_to(self.audio)
        with self.assertRaises(ValueError):
            t.run_job(self.job, self.base / "result.json")
        with self.assertRaises(ValueError):
            t.run_job({**self.job, "model_dir": "synthetic/not-a-local-model"}, self.base / "result.json")

    def test_changed_model_set_fails_and_preserves_raw(self):
        def mutate(request, timeout):
            result = self.response(request, timeout)
            (self.model / "new-config.json").write_text("{}")
            return result
        with patch.object(t, "_call_worker", mutate):
            result = t.run_job(self.job, self.base / "result.json")
        self.assertEqual(result["status"], "failed")
        self.assertIn("model files changed", result["error"]["message"])
        self.assertEqual(result["raw_result"], self.raw)

    def test_snapshot_mutation_fails(self):
        def mutate(request, timeout):
            result = self.response(request, timeout)
            Path(request["audio_snapshot"]).write_bytes(b"changed")
            return result
        with patch.object(t, "_call_worker", mutate):
            result = t.run_job(self.job, self.base / "result.json")
        self.assertEqual(result["status"], "failed")
        self.assertIn("snapshot changed", result["error"]["message"])

    def test_worker_fatal_exit_receipt(self):
        failure = t.WorkerError({"message": "ASR worker failed", "returncode": -6,
                                 "stderr_tail": "synthetic GPU abort"})
        with patch.object(t, "_call_worker", side_effect=failure):
            result = t.run_job(self.job, self.base / "failure.json")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"]["worker"]["returncode"], -6)
        self.assertNotIn("raw_result", result)

    def test_empty_result_is_diagnostic_not_verified(self):
        self.raw = {"text": "", "segments": []}
        with patch.object(t, "_call_worker", self.response):
            result = t.run_job(self.job, self.base / "empty.json")
        self.assertEqual(result["status"], "completed_with_diagnostics")
        self.assertEqual({d["code"] for d in result["diagnostics"]}, {"no_segments", "empty_or_invalid_transcript_text"})
        self.assertEqual(result["timestamp_coverage"]["uncovered_intervals"], [[0.0, 2.0]])

    def test_text_without_segments_is_diagnostic(self):
        self.raw = {"text": "nonempty"}
        with patch.object(t, "_call_worker", self.response):
            result = t.run_job(self.job, self.base / "missing.json")
        self.assertIn("backend_segment_field_missing", {d["code"] for d in result["diagnostics"]})

    def test_invalid_worker_fields_cannot_override_metadata(self):
        with patch.object(t, "_call_worker", return_value={"status": "success"}):
            result = t.run_job(self.job, self.base / "bad.json")
        self.assertEqual(result["status"], "failed")

    def test_interval_diagnostics_preserve_literal_data(self):
        segments = [{"start": 0, "end": 1, "text": "-9"},
                    {"start": 0, "end": 1, "text": "-9"},
                    {"start": 1.5, "end": 2, "text": ""},
                    {"start": -1, "end": .1, "text": "x"},
                    {"start": True, "end": 1, "text": "x"},
                    {"start": 1.9, "end": 3, "text": "x"}]
        before = json.dumps(segments)
        result = t.check_segments(segments, 2)
        self.assertEqual(json.dumps(segments), before)
        self.assertEqual(result["timestamp_coverage"]["uncovered_intervals"], [[1, 1.5]])
        codes = {d["code"] for d in result["diagnostics"]}
        self.assertTrue({"duplicate_segment", "overlapping_segment", "out_of_order_segment",
                         "segment_time_out_of_range", "invalid_segment_time", "empty_or_invalid_segment_text"} <= codes)

    def test_whisper_adapter_uses_explicit_parameters_and_full_result(self):
        module = types.ModuleType("mlx_whisper")
        captured = {}
        def transcribe(audio, **kwargs):
            captured.update(kwargs)
            return self.raw
        module.transcribe = transcribe
        job = t.validate_job({**self.job, "language": "zh", "parameters": {"initial_prompt": "词汇"}})
        with patch.dict(sys.modules, {"mlx_whisper": module}), patch.object(t.importlib.metadata, "version", return_value="fake"):
            result = t._run_backend({"job": job, "audio_snapshot": str(self.audio)})
        self.assertEqual(captured["language"], "zh")
        self.assertEqual(captured["task"], "transcribe")
        self.assertEqual(captured["initial_prompt"], "词汇")
        self.assertFalse(captured["condition_on_previous_text"])
        self.assertEqual(result["raw_result"], self.raw)

    def test_parakeet_adapter_dataclass_shape_and_effective_parameters(self):
        (self.model / "model.safetensors").write_bytes(b"synthetic parakeet weights")
        @dataclass
        class SentenceConfig:
            max_words: int
            max_duration: float
            silence_gap: float
        @dataclass
        class DecodingConfig:
            sentence: SentenceConfig
        @dataclass
        class Result:
            text: str
            sentences: list = field(default_factory=list)
        captured = {}
        class Model:
            def transcribe(_, audio, **kwargs):
                captured.update(kwargs)
                return Result("literal", [{"start": 0, "end": 2, "text": "literal"}])
        package, alignment, parakeet = [types.ModuleType(n) for n in ("parakeet_mlx", "parakeet_mlx.alignment", "parakeet_mlx.parakeet")]
        package.from_pretrained = lambda path: Model()
        alignment.SentenceConfig, parakeet.DecodingConfig = SentenceConfig, DecodingConfig
        job = t.validate_job({**self.job, "backend": "parakeet", "language": "auto",
                              "parameters": {"chunk_duration": 30, "overlap_duration": 3}})
        with patch.dict(sys.modules, {"parakeet_mlx": package, "parakeet_mlx.alignment": alignment,
                                      "parakeet_mlx.parakeet": parakeet}), patch.object(t.importlib.metadata, "version", return_value="fake"):
            result = t._run_backend({"job": job, "audio_snapshot": str(self.audio)})
        self.assertEqual(captured["chunk_duration"], 30)
        self.assertEqual(captured["overlap_duration"], 3)
        self.assertNotIn("language", captured)
        self.assertEqual(result["effective_parameters"]["language_override"], "not_supported")
        self.assertEqual(result["raw_result"]["sentences"][0]["text"], "literal")

    def test_qwen_local_model_parameters_and_chunk_timestamps(self):
        (self.model / "config.json").write_text('{"model_type":"qwen3_asr"}')
        (self.model / "model.safetensors").write_bytes(b"synthetic Qwen weights")
        @dataclass
        class Result:
            text: str
            segments: list
            generation_tokens: int
        captured = {}
        class Model:
            def generate(_, audio, **kwargs):
                captured.update(kwargs)
                return Result("No change, seventeen percent.",
                              [{"start": 0, "end": 2, "text": "No change, seventeen percent."}], 7)
        module = types.ModuleType("mlx_audio.stt.utils")
        def load_model(path):
            self.assertEqual(path, str(self.model))
            return Model()
        module.load_model = load_model
        job = {**self.job, "backend": "qwen", "language": "auto"}
        with patch.dict(sys.modules, {"mlx_audio.stt.utils": module}), patch.object(t.importlib.metadata, "version", return_value="fake"):
            response = t._run_backend({"job": job, "audio_snapshot": str(self.audio)})
        self.assertIsNone(captured["language"])
        self.assertIsNone(captured["system_prompt"])
        self.assertIsNone(captured["hotwords"])
        self.assertEqual(captured["min_chunk_duration"], 1)
        self.assertEqual(captured["chunk_duration"], 30)
        with patch.object(t, "_call_worker", return_value=response):
            result = t.run_job(job, self.base / "qwen.json")
        self.assertEqual(result["raw_result"]["generation_tokens"], 7)
        self.assertEqual(result["timestamp_basis"], "audio_chunk_bounds_not_word_alignment")
        self.assertEqual(result["listening_review"], "pending")
        self.assertEqual(result["status"], "completed_unreviewed")

    def test_qwen_requires_correct_weights_and_rejects_prompt_or_wrong_parameters(self):
        job = {**self.job, "backend": "qwen"}
        for parameters in ({"initial_prompt": "copied transcript"}, {"chunk_duration": 0},
                           {"chunk_duration": 31}, {"max_tokens": True}, {"temperature": -1}):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                t.validate_job({**job, "parameters": parameters})
        (self.model / "model.safetensors").write_bytes(b"weights")
        with self.assertRaises(ValueError):
            t._model_identity(str(self.model), "qwen")
        (self.model / "config.json").write_text('{"model_type":"qwen3_asr"}')
        (self.model / "model.safetensors.index.json").write_text(
            '{"weight_map":{"layer":"missing-shard.safetensors"}}')
        with self.assertRaises(ValueError):
            t._model_identity(str(self.model), "qwen")
        (self.model / "missing-shard.safetensors").write_bytes(b"shard")
        self.assertIn("missing-shard.safetensors", t._model_identity(str(self.model), "qwen")["files"])

    def test_worker_new_interpreter_offline_and_timeout_reaped(self):
        original = subprocess.Popen
        children = []
        def launch(command, **kwargs):
            self.assertIn("_worker", command)
            self.assertEqual(kwargs["env"]["HF_HUB_OFFLINE"], "1")
            self.assertTrue(kwargs["start_new_session"])
            child = original([sys.executable, "-c", "import time;time.sleep(30)"], **kwargs)
            children.append(child)
            return child
        with patch.object(t.subprocess, "Popen", launch), self.assertRaises(t.WorkerError) as raised:
            t._call_worker({}, .1)
        self.assertIn("timed out", str(raised.exception))
        self.assertIsNotNone(children[0].poll())

    def test_worker_actual_signal_exit_is_captured(self):
        original = subprocess.Popen
        def launch(command, **kwargs):
            return original([sys.executable, "-c",
                             "import os,signal,sys;sys.stderr.write('synthetic terminated worker\\n');sys.stderr.flush();os.kill(os.getpid(),signal.SIGTERM)"], **kwargs)
        with patch.object(t.subprocess, "Popen", launch), self.assertRaises(t.WorkerError) as raised:
            t._call_worker({}, 5)
        self.assertEqual(raised.exception.detail["returncode"], -15)
        self.assertIn("synthetic terminated worker", raised.exception.detail["stderr_tail"])

    def test_cli_checks_actual_file_and_returns_gap_diagnostics(self):
        source, output = self.base / "segments.json", self.base / "check.json"
        source.write_text(json.dumps([{"start": 0, "end": 1, "text": "actual"},
                                      {"start": 1, "end": 3, "text": "outside"}]))
        completed = subprocess.run([sys.executable, "-B", "-m", "src.research_tools.transcription", "check",
                                    "--segments", str(source), "--duration", "2", "--output", str(output)], capture_output=True, text=True)
        self.assertEqual(completed.returncode, 1, completed.stderr)
        report = json.loads(output.read_text())
        self.assertEqual(report["listening_review"], "pending")
        self.assertEqual(report["timestamp_coverage"]["uncovered_intervals"], [[1, 2]])
        self.assertEqual(report["source"]["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())

    def test_cli_failed_execution_exit_two_preserves_receipt(self):
        source, output = self.base / "job.json", self.base / "failed.json"
        source.write_text(json.dumps(self.job))
        with patch.object(t, "_call_worker", side_effect=t.WorkerError({"message": "mock abort", "returncode": -6})), redirect_stdout(io.StringIO()):
            code = t.main(["run", "--job", str(source), "--output", str(output)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output.read_text())["status"], "failed")

    def test_cli_invalid_job_does_not_publish(self):
        source, output = self.base / "job.json", self.base / "bad.json"
        source.write_text('{"schema":"unknown"}')
        with redirect_stderr(io.StringIO()):
            code = t.main(["run", "--job", str(source), "--output", str(output)])
        self.assertEqual(code, 2)
        self.assertFalse(output.exists())

    def test_private_worker_cannot_bypass_output_or_job_checks(self):
        request, target = self.base / "request.json", self.base / "existing.json"
        request.write_text(json.dumps({"job": self.job, "audio_snapshot": str(self.audio)}))
        target.write_text("original")
        with patch.dict(t.os.environ, {"HF_HUB_OFFLINE": "1"}), patch.object(t, "_run_backend") as backend, redirect_stderr(io.StringIO()):
            code = t.main(["_worker", "--request", str(request), "--response", str(target)])
        self.assertEqual(code, 2)
        backend.assert_not_called()
        self.assertEqual(target.read_text(), "original")
        with self.assertRaises(ValueError):
            t._run_backend({"job": {**self.job, "parameters": {"unknown": 1}}, "audio_snapshot": str(self.audio)})


if __name__ == "__main__":
    unittest.main()
