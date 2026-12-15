"""Build the public transcript examples without using the checkout's local data."""

import json
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parents[3]


class TranscriptSiteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for path in ("src/web_transcript", "schemas/web-transcript"):
            shutil.copytree(ROOT / path, self.root / path,
                            ignore=shutil.ignore_patterns("tests", "__pycache__"))
        theme = Path("src/website/static/theme.css")
        (self.root / theme.parent).mkdir(parents=True)
        shutil.copyfile(ROOT / theme, self.root / theme)
        self.local = self.root / "config/web_transcript.json"
        self.local.parent.mkdir()
        self.sample = Path("config/web_transcript.sample.json")
        shutil.copyfile(ROOT / self.sample, self.root / self.sample)
        self.config = json.loads((self.root / self.sample).read_bytes())
        self.out = self.root / "orch/web/transcript-demo"

    def cli(self, *args, success=True):
        result = subprocess.run([sys.executable, "src/web_transcript/site.py", *args],
                                cwd=self.root, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, result.stderr or result.stdout)
        return result.stdout

    def test_legacy_commands_cannot_overwrite_library(self):
        self.config["site"]["outDir"] = "output/web/dayu-research-site"
        self.local.write_text(json.dumps(self.config))
        for command in ("parse", "render", "all"):
            self.cli(command, success=False)
        self.assertFalse((self.root / "output").exists())

    def test_standalone_checks_each_output_including_server_script(self):
        self.config["site"]["outDir"] = "output/web"
        for dest in ("public-events/index.html", "dayu-research-site/index.html", "serve.py"):
            self.config["reports"][0]["html"] = dest
            self.local.write_text(json.dumps(self.config))
            self.cli("all", success=False)
            self.assertFalse((self.root / "output").exists())

    def test_standalone_output_cannot_replace_formal_config(self):
        self.config["site"]["outDir"] = "config"
        self.config["reports"][0]["data"] = self.local.name
        (self.root / "standalone.json").write_text(json.dumps(self.config))
        self.local.write_text("preserve")
        self.cli("all", "--config", "standalone.json", success=False)
        self.assertEqual(self.local.read_text(), "preserve")

    def test_conflict_before_write(self):
        first,second=self.config["reports"]
        for key,target in (("html","index.html"),("html",first["html"]),("data",first["data"]),("id",first["id"])):
            original=second[key]
            second[key]=target
            self.local.write_text(json.dumps(self.config))
            self.cli("all",success=False)
            self.assertFalse(self.out.exists())
            second[key]=original

    def test_final_payload_and_declared_audio_identity(self):
        first = self.config["reports"][0]
        audio = self.root / "sample.m4a"
        audio.write_bytes(b"fictional audio")
        first["audio"] = audio.name
        valid = hashlib.sha256(audio.read_bytes()).hexdigest()
        bad = "0" * 64
        first["meta"]["audioHash"] = bad
        self.local.write_text(json.dumps(self.config))
        self.cli("all", success=False)
        target = self.out / first["html"]
        self.assertFalse(target.exists())
        first["meta"]["audioHash"] = valid
        self.local.write_text(json.dumps(self.config))
        self.cli("all")
        original = target.read_bytes()
        self.assertIn(valid.encode(), original)
        for key, value in (("segments", "not an array"), ("audioHash", bad)):
            first["ui"][key] = value
            self.local.write_text(json.dumps(self.config))
            self.cli("render", success=False)
            self.assertEqual(original, target.read_bytes())
            del first["ui"][key]
        first["ui"]["segments"] = []
        self.local.write_text(json.dumps(self.config))
        self.cli("render", success=False)
        self.assertEqual(original, target.read_bytes())
        del first["ui"]["segments"]
        data = self.out / first["data"]
        previous = data.read_bytes()
        published = target.parent / json.loads(previous)["audioFile"]
        audio.write_bytes(b"another audio")
        first["meta"]["audioHash"] = hashlib.sha256(audio.read_bytes()).hexdigest()
        first["ui"]["audioHash"] = valid
        self.local.write_text(json.dumps(self.config))
        self.cli("all", success=False)
        self.assertEqual(data.read_bytes(), previous)
        self.assertEqual(hashlib.sha256(published.read_bytes()).hexdigest(), valid)

    def test_hour_and_incomplete_source(self):
        first=self.config["reports"][0]
        src=self.root/first["sourceMd"]
        prefix=src.read_text().split("## 全文")[0]+"## 全文\n"
        segment="### 01:00:00-01:00:15 Host\n\nEN\n\n中文\n"
        src.write_text(prefix+segment)
        self.cli("all")
        data=self.out/first["data"]
        original=data.read_bytes()
        self.assertEqual(json.loads(original)["segments"][0]["startSec"],3600)
        for body in ("",segment+"### bad\n",segment.split("中文")[0]):
            src.write_text(prefix+body)
            self.cli("all",success=False)
            self.assertEqual(data.read_bytes(),original)

    def test_clean_checkout_builds_two_bilingual_reports(self):
        for command in ("demo", "all", "render"):
            with self.subTest(command=command):
                self.cli(command)
                home = BeautifulSoup((self.out / "index.html").read_text(encoding="utf-8"), "html.parser")
                links = [a["href"] for a in home.select("a.item")]
                self.assertEqual(links, ["example-harbor.html", "example-orchard.html"])
                for name in links:
                    page = BeautifulSoup((self.out / name).read_text(encoding="utf-8"), "html.parser")
                    data = json.loads(page.select_one("#payload").string)
                    self.assertIn("虚构", data["title"])
                    self.assertEqual(data["audioFile"], "")
                    self.assertGreaterEqual(len(data["segments"]), 2)
                    for seg in data["segments"]:
                        self.assertTrue(seg["en"] and seg["cn"])
                self.assertFalse(self.local.exists())
                self.assertFalse((self.root / "output").exists())
                self.assertFalse((self.root / "1财报").exists())
                shutil.rmtree(self.out)

    def test_demo_ignores_local_configuration_and_existing_output(self):
        self.local.write_text("{invalid", encoding="utf-8")
        sentinel = self.root / "output/existing.html"
        sentinel.parent.mkdir()
        sentinel.write_bytes(b"keep")
        self.cli("demo")
        self.assertTrue((self.out / "index.html").is_file())
        self.assertEqual(sentinel.read_bytes(), b"keep")
        self.assertEqual(self.local.read_bytes(), b"{invalid")

    def test_missing_explicit_or_bad_local_configuration_is_not_a_demo(self):
        self.cli("all", "--config", "config/missing.json", success=False)
        self.local.write_text("{invalid", encoding="utf-8")
        self.cli("all", success=False)
        self.assertFalse(self.out.exists())

    def test_local_render_needs_data_and_preserves_existing_json(self):
        self.config["site"]["outDir"] = "output/custom"
        self.local.write_text(json.dumps(self.config), encoding="utf-8")
        self.cli("render", success=False)
        self.cli("parse")
        directory = self.root / "output/custom"
        self.assertFalse((directory / "index.html").exists())
        data = directory / self.config["reports"][0]["data"]
        content = json.loads(data.read_bytes())
        content["title"] = "Custom title"
        data.write_text(json.dumps(content), encoding="utf-8")
        before = data.read_bytes()
        self.cli("render")
        self.assertEqual(data.read_bytes(), before)
        self.assertIn("Custom title", (directory / "index.html").read_text(encoding="utf-8"))
        self.assertFalse(self.out.exists())

    def test_explicit_sample_takes_precedence_over_local_config(self):
        self.local.write_text("{invalid", encoding="utf-8")
        self.cli("all", "--config", str(self.sample))
        self.assertTrue((self.out / "index.html").is_file())
