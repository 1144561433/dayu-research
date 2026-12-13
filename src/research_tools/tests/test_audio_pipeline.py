"""Synthetic integration and literal-export checks; no real company or model run."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src.research_tools import audio_pipeline as pipeline, transcription
from src.research_tools.artifacts import sha256_bytes
from src.research_tools.tests.test_media import make_wave


class ProductsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.source = self.root / "asr.json"
        self.result = {"schema": "transcription_result.v1", "status": "completed_unreviewed",
                       "source": {"path": "/caller/audio.wav", "sha256": "a" * 64},
                       "audio": {"duration_seconds": 61}, "job": {"audio_sha256": "a" * 64},
                       "segments": [{"start": 59.9995, "end": 61, "text": "Keep -17.5% | 中文 <tag> & [link](x)"}],
                       "diagnostics": [], "raw_result": {"engine_private_field": "preserved"},
                       "model_files": {"files": {"weights": {"sha256": "b" * 64}}}}
        self.save()

    def test_qwen_export_labels_chunk_times_and_retains_raw(self):
        self.result["timestamp_basis"] = "audio_chunk_bounds_not_word_alignment"
        self.save()
        self.export()
        output = self.root / "products"
        saved = json.loads((output / "transcript.json").read_text())
        self.assertEqual(saved["asr_result"], self.result)
        self.assertEqual(saved["timestamp_basis"], self.result["timestamp_basis"])
        windows = json.loads((output / "review_windows.json").read_text())
        self.assertEqual(windows["timestamp_basis"], self.result["timestamp_basis"])
        self.assertIn("音频分块", (output / "transcript.md").read_text())
        self.assertIn("逐词位置尚待定位", (output / "transcript.md").read_text())

    def test_canonical_result_requires_model_raw_and_correct_granularity(self):
        for change in ({"model_files": {}}, {"raw_result": None},
                       {"job": {**self.result["job"], "backend": "qwen"}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                pipeline.validate_result({**self.result, **change}, None)
        self.result["status"] = "completed_with_diagnostics"
        self.save()
        self.assertEqual(self.export()["status"], "completed_with_diagnostics")

    def tearDown(self):
        self.tmp.cleanup()

    def save(self):
        self.source.write_text(json.dumps(self.result, ensure_ascii=False))

    def export(self, name="products", **kwargs):
        return pipeline.export_products(self.source, self.root / name, title="Example <title>",
                                        source_description="Caller-selected recording; authority not certified", **kwargs)

    def test_literal_exports_round_srt_carry_and_preserve_full_result(self):
        original = self.source.read_bytes()
        receipt = self.export()
        output = self.root / "products"
        saved = json.loads((output / "transcript.json").read_text())
        self.assertEqual(saved["asr_result"], self.result)
        self.assertEqual(saved["asr_input"]["sha256"], sha256_bytes(original))
        self.assertIn("00:01:00,000 --> 00:01:01,000", (output / "transcript.srt").read_text())
        self.assertIn(self.result["segments"][0]["text"], (output / "transcript.srt").read_text())
        markdown = (output / "transcript.md").read_text()
        self.assertNotIn("<tag>", markdown)
        self.assertIn("&lt;tag&gt;", markdown)
        self.assertIn("\\|", markdown)
        self.assertEqual(saved["listening_review"], "pending")
        self.assertEqual(self.source.read_bytes(), original)
        for item in receipt["files"]:
            self.assertEqual(item["sha256"], sha256_bytes(Path(item["path"]).read_bytes()))

    def test_independent_export_cli_never_uses_media_or_asr(self):
        with patch.object(pipeline.media, "prepare", side_effect=AssertionError("no media")), \
             patch.object(pipeline.transcription, "run_job", side_effect=AssertionError("no ASR")):
            self.export()
        output = self.root / "cli"
        result = subprocess.run([sys.executable, "-m", "src.research_tools.audio_pipeline", "export",
                                 "--input", str(self.source), "--output", str(output),
                                 "--title", "Synthetic", "--source-description", "Synthetic input"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((output / "receipt.json").exists())

    def test_bad_times_are_retained_and_whole_srt_is_withheld(self):
        self.result["segments"] += [{"start": -1, "end": 2, "text": "-9"},
                                    {"start": None, "end": 2, "text": "x"},
                                    {"start": 1, "end": 1.0001, "text": "narrow"}]
        self.save(); receipt = self.export()
        self.assertEqual(receipt["status"], "completed_with_diagnostics")
        self.assertFalse((self.root / "products/transcript.srt").exists())
        saved = json.loads((self.root / "products/transcript.json").read_text())
        self.assertEqual(saved["asr_result"]["segments"], self.result["segments"])
        self.assertEqual(len(saved["srt_issues"]), 3)

    def test_invalid_empty_text_and_subtitle_blank_line_are_not_silently_dropped(self):
        for index, text in enumerate(("", "a\n\nb", "\x00", None)):
            self.result["segments"] = [{"start": 0, "end": 1, "text": text}]
            self.save()
            receipt = self.export(f"case{index}")
            self.assertFalse(receipt["srt_generated"])
            self.assertEqual(receipt["status"], "completed_with_diagnostics")

    def test_nonobject_segments_remain_pending_without_invented_times(self):
        self.result["status"] = "completed_with_diagnostics"
        self.result["audio"]["duration_seconds"] = 2
        invalid = [None, "unstructured text", ["unexpected list"], 7]
        self.result["segments"] = [{"start": 0, "end": 2, "text": "Whole audio"}, *invalid]
        self.result["diagnostics"] = transcription.check_segments(self.result["segments"], 2)["diagnostics"]
        self.save(); original = self.source.read_bytes(); receipt = self.export()
        output = self.root / "products"
        review = json.loads((output / "review_windows.json").read_text())
        self.assertEqual(len(review["windows"]), len(invalid))
        for index, (window, raw) in enumerate(zip(review["windows"], invalid), start=1):
            self.assertEqual(window["segment_index"], index)
            self.assertEqual(window["raw_segment"], raw)
            self.assertEqual(window["reasons"], ["invalid_segment_object"])
            self.assertIsNone(window["start"])
            self.assertIsNone(window["end"])
            self.assertFalse(window["valid_audio_interval"])
            self.assertEqual(window["listening_review"], "pending")
        self.assertFalse(receipt["srt_generated"])
        self.assertEqual(receipt["status"], "completed_with_diagnostics")
        self.assertEqual(json.loads((output / "transcript.json").read_text())["asr_result"], self.result)
        self.assertEqual(self.source.read_bytes(), original)

    def test_failed_bad_schema_and_wrong_media_binding_are_rejected(self):
        self.result["status"] = "failed"; self.save()
        with self.assertRaisesRegex(ValueError, "completed"):
            self.export()
        self.assertFalse((self.root / "products").exists())
        self.result["status"] = "completed_unreviewed"; self.save()
        media = self.root / "media.json"
        media.write_text(json.dumps({"schema": "media_receipt.v1", "operation": "prepare",
            "source": {"path": "/caller/original.mp3", "sha256": "c"*64, "bytes": 100},
            "audio_stream_index": 0, "output_audio": {"path": "/caller/audio.wav", "sha256": "b"*64,
            "bytes": 61*32000+44, "duration_seconds": 61, "sample_rate": 16000,
            "channels": 1, "sample_width_bytes": 2, "sample_count": 61*16000}}))
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.export(media_receipt_path=media)
        media.write_text('null')
        with self.assertRaises(ValueError):
            self.export(media_receipt_path=media)
        self.assertFalse((self.root / "products").exists())

    def test_input_hash_and_output_no_clobber(self):
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.export(expected_sha256="0" * 64)
        self.assertFalse((self.root / "products").exists())
        self.export()
        before = (self.root / "products/receipt.json").read_bytes()
        with self.assertRaises(FileExistsError):
            self.export()
        self.assertEqual((self.root / "products/receipt.json").read_bytes(), before)

    def test_export_failure_retains_partial_outputs_and_can_export_elsewhere(self):
        original = pipeline.write_bytes_new
        def fail_srt(path, data):
            if Path(path).suffix == ".srt":
                raise OSError("simulated full disk")
            return original(path, data)
        with patch.object(pipeline, "write_bytes_new", side_effect=fail_srt), self.assertRaises(OSError):
            self.export()
        self.assertFalse((self.root / "products/receipt.json").exists())
        self.assertEqual(json.loads((self.root / "products/failure.json").read_text())["stage"], "export")
        self.assertTrue((self.root / "products/transcript.json").exists())
        self.export("retry-export")

    def test_review_windows_are_not_capped_or_marked_correct(self):
        self.result["audio"]["duration_seconds"] = 70
        self.result["segments"] = [{"start": i, "end": i+1, "text": f"Amount -{i}.5%"} for i in range(65)]
        self.save(); self.export()
        review = json.loads((self.root / "products/review_windows.json").read_text())
        segments = [row for row in review["windows"] if "segment_index" in row]
        self.assertEqual(len(segments), 65)
        self.assertTrue(all(row["listening_review"] == "pending" for row in review["windows"]))
        self.assertEqual(review["windows"][-1]["start"], 65)
        self.assertEqual(review["windows"][-1]["end"], 70)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe unavailable")
class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name).resolve()
        self.audio = self.root / "original.wav"; make_wave(self.audio, seconds=2)
        self.original = self.audio.read_bytes()
        self.model = self.root / "model"; self.model.mkdir()
        (self.model / "config.json").write_text('{}')
        (self.model / "weights.safetensors").write_bytes(b"test weights; never loaded")
        self.job = {"schema": "audio_pipeline_job.v1", "input": str(self.audio),
                    "input_sha256": sha256_bytes(self.original), "title": "Synthetic recording",
                    "source_description": "Synthetic input, no official authority assertion",
                    "transcription": {"backend": "whisper", "model_dir": str(self.model),
                                      "model_id": "fake", "model_revision": "fixture", "language": "en"}}
        self.raw = {"text": "Keep -12.5%", "segments": [{"start": 0, "end": 2, "text": "Keep -12.5%"}]}

    def tearDown(self):
        self.tmp.cleanup()

    def worker(self, request, timeout):
        self.assertNotEqual(request["audio_snapshot"], str(self.audio))
        self.assertEqual(request["job"]["audio_sha256"], sha256_bytes(Path(request["audio_snapshot"]).read_bytes()))
        return {"raw_result": self.raw, "backend_version": "synthetic", "effective_parameters": request["job"]["parameters"]}

    def test_real_prepare_to_injected_asr_to_products_and_no_source_deletion(self):
        output = self.root / "run"
        with patch.object(transcription, "_call_worker", self.worker):
            receipt = pipeline.run_pipeline(self.job, output)
        self.assertEqual(receipt["status"], "completed_unreviewed")
        saved = json.loads((output / "products/transcript.json").read_text())
        self.assertEqual(saved["asr_result"]["raw_result"], self.raw)
        self.assertEqual(saved["media_receipt"]["value"]["source"]["sha256"], self.job["input_sha256"])
        self.assertEqual(self.audio.read_bytes(), self.original)
        self.assertTrue((output / "products/transcript.srt").exists())
        with patch.object(transcription, "_call_worker", side_effect=AssertionError("no rerun")), self.assertRaises(FileExistsError):
            pipeline.run_pipeline(self.job, output)

    def test_worker_failure_does_not_export_and_retains_audio_and_failed_result(self):
        output = self.root / "failed"
        with patch.object(transcription, "_call_worker", side_effect=RuntimeError("synthetic worker error")), \
             self.assertRaisesRegex(RuntimeError, "ASR failed"):
            pipeline.run_pipeline(self.job, output)
        self.assertTrue((output / "prepared/audio.wav").exists())
        self.assertEqual(json.loads((output / "asr.json").read_text())["status"], "failed")
        self.assertEqual(json.loads((output / "failure.json").read_text())["stage"], "transcription")
        self.assertFalse((output / "receipt.json").exists())
        self.assertFalse((output / "products").exists())

    def test_preflight_rejects_extra_fields_and_invalid_backend_options(self):
        for job in ({**self.job, "delete_source": True},
                    {**self.job, "transcription": {**self.job["transcription"], "parameters": {"temperature": True}}}):
            with patch.object(pipeline.media, "prepare", side_effect=AssertionError("no work")), self.assertRaises(ValueError):
                pipeline.run_pipeline(job, self.root / "bad")
            self.assertFalse((self.root / "bad").exists())

    def test_changed_input_and_interrupt_have_no_success_receipt(self):
        self.audio.write_bytes(self.original + b"changed")
        output = self.root / "mismatch"
        with patch.object(transcription, "_call_worker", side_effect=AssertionError("no ASR")), self.assertRaises(ValueError):
            pipeline.run_pipeline(self.job, output)
        self.assertEqual(json.loads((output / "failure.json").read_text())["stage"], "prepare")
        self.assertFalse((output / "receipt.json").exists())
        interrupted = self.root / "interrupted"
        with patch.object(pipeline.media, "prepare", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            pipeline.run_pipeline(self.job, interrupted)
        self.assertEqual(json.loads((interrupted / "failure.json").read_text())["error"]["type"], "KeyboardInterrupt")


if __name__ == "__main__":
    unittest.main()
