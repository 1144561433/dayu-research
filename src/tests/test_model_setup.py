"""First-use model provisioning with tiny synthetic snapshots, no network or inference."""

from contextlib import redirect_stderr
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from src.research_tools import transcription as t
from src.research_tools.audio_dual import LocalMLXRuntime


class ModelSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.models = json.loads(Path(t.__file__).with_name("asr_models.json").read_text())
        self.audio = self.root / "test.wav"
        with wave.open(str(self.audio), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "uncompressed"))
            out.writeframes(b"\x00\x00" * 16000)
        self.enterContext(patch.object(t, "_MODEL_ROOT", self.root / "models"))
        self.enterContext(patch.dict(os.environ, {"HF_HUB_OFFLINE": "0"}))
        self.enterContext(patch.object(t, "_check_mlx"))
        self.enterContext(redirect_stderr(StringIO()))
        self.fetch = self.enterContext(patch("huggingface_hub.snapshot_download", side_effect=self.download))
        self.read = t.read_json_checked
        self.enterContext(patch.object(t, "read_json_checked", side_effect=self.read_spec))
        for spec in self.models.values():
            for name in spec["sha256"]:
                spec["sha256"][name] = hashlib.sha256(self.content(name)).hexdigest()

    def read_spec(self, path):
        if Path(path).name == "asr_models.json":
            return self.models, None
        return self.read(path)

    def content(self, name):
        if name == "config.json":
            return b'{"model_type":"qwen3_asr"}'
        if name.endswith(".index.json"):
            return b'{"weight_map":{"weight":"model.safetensors"}}'
        return name.encode()

    def download(self, *, repo_id, revision, token, local_dir, allow_patterns):
        self.assertFalse(token)
        spec = next(v for v in self.models.values() if v["id"] == repo_id)
        self.assertEqual(spec["revision"], revision)
        local_dir.mkdir()
        (local_dir / ".cache").mkdir()
        for name in allow_patterns:
            (local_dir / name).write_bytes(self.content(name))

    def job(self, backend="whisper"):
        spec = self.models[backend]
        return {"schema": t.SCHEMA, "audio_path": str(self.audio),
                "audio_sha256": hashlib.sha256(self.audio.read_bytes()).hexdigest(),
                "backend": backend, "model_dir": str(t._MODEL_ROOT / spec["directory"]),
                "model_id": spec["id"], "model_revision": spec["revision"], "language": "en"}

    def test_both_engines_download_once_and_reuse_without_cache_metadata(self):
        for engine in self.models:
            job = self.job(engine)
            options = {k: job[k] for k in ("model_dir", "model_id", "model_revision", "language")}
            runtime = LocalMLXRuntime()
            self.fetch.reset_mock()
            self.assertEqual(runtime.normalize_options(engine, options)["model_dir"], job["model_dir"])
            self.fetch.assert_not_called()
            with patch.object(t, "_call_worker", side_effect=RuntimeError("simulated inference failure")):
                for n in range(2):
                    result = runtime.run(job, self.root / f"{engine}{n}.json")
                    self.assertEqual(result["status"], "failed")
                    self.assertIn("simulated inference failure", str(result["error"]))
                    self.assertEqual(set(result["model_files"]["files"]), set(self.models[engine]["sha256"]))
            self.fetch.assert_called_once()

    def test_invalid_audio_offline_and_unrecognized_targets_never_fetch(self):
        job = self.job()
        for changes in ({"audio_sha256": "0"*64}, {"model_revision": "main"}, {"model_id": "unknown"},
                        {"model_dir": str(self.root / "elsewhere")}):
            with self.assertRaises(ValueError):
                t.run_job({**job, **changes}, self.root / "out.json")
        with patch.dict(os.environ, {"HF_HUB_OFFLINE": "1"}), self.assertRaisesRegex(ValueError, "OFFLINE"):
            t.run_job(job, self.root / "out.json")
        self.fetch.assert_not_called()

    def test_reject_failed_or_corrupt_download_and_preserve_existing_directory(self):
        job = self.job()
        target = Path(job["model_dir"])
        self.models["whisper"]["sha256"]["config.json"] = "0"*64
        with self.assertRaisesRegex(ValueError, "Invalid downloaded"):
            t._ensure_model(job)
        self.assertFalse(target.exists())
        self.fetch.side_effect = RuntimeError("interrupted")
        with self.assertRaisesRegex(OSError, "interrupted"):
            t._ensure_model(job)
        self.assertFalse(target.exists())
        target.mkdir()
        self.fetch.reset_mock()
        with self.assertRaisesRegex(ValueError, "config.json"):
            t.run_job(job, self.root / "out.json")
        self.fetch.assert_not_called()
        self.assertEqual(list(target.iterdir()), [])
