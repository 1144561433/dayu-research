"""Run the real library transaction in a disposable project, never the user's site."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import wave

from bs4 import BeautifulSoup
from jsonschema import ValidationError

from src.web_transcript import library, site


def read(path):
    return json.loads(path.read_bytes())


class LibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.out = root / "output/web/dayu-research-site"
        self.cfg = root / "config/web_transcript.json"
        self.enterContext(patch.multiple(library, ROOT=root, CONFIG=self.cfg, OUT=self.out,
                                         WORK=root / "orch/workpapers/web-transcript"))
        self.enterContext(patch.object(site, "ROOT", root))
        self.src = root / "1财报/Example/论坛.md"
        self.src.parent.mkdir(parents=True)
        self.text = """# A & B

会议日期：2026-03-02（上海时间次日）。资料：访谈。
来源：[发言](https://example.org/a_(1))。[文字原件](local.pdf)
本地文档标识：abc

## 阅读说明

局部定位不代表准确边界。

## 全文

### 00:01-00:03 李（主持人） · §1（第 4 页，仅复核窗口 1.23–2.7 秒）

A </script> __BACK_LABEL__

译文。

> 异读。

### 00:01-00:02 乙 · §2

Two

二。

### 00:00-00:02 乙 · §3

Three

三。
"""
        self.src.write_text(self.text)

    def build(self):
        return library.build([self.src])

    def test_source_only_paragraph_never_pairs_with_a_note(self):
        library.apply(self.build())
        report, = read(self.cfg)["reports"]
        page = self.out / report["html"]
        previous = page.read_bytes()
        for source in ("谢谢。", "谢谢。\n\n（校注）", "<!-- 中文原文 -->\n谢谢 Alice。\n\n注释"):
            with self.subTest(source=source):
                self.src.write_text(self.text.replace("Two\n\n二。", source))
                with self.assertRaisesRegex(ValueError, "第 2 段"):
                    self.build()
                self.assertEqual(page.read_bytes(), previous)

    def test_first_build_round_trip_resume_and_rebuild(self):
        plan = self.build()
        self.assertFalse(self.out.exists())
        self.assertFalse(self.cfg.exists())
        rep, = read(plan.parent / "config.json")["reports"]
        page = plan.parent / "site" / rep["html"]
        dom = BeautifulSoup(page.read_text(), "html.parser")
        payload = json.loads(dom.select_one("#payload").string)
        self.assertEqual(payload, read(plan.parent / "site" / rep["data"]))
        self.assertEqual(payload["date"], "2026-03-02")
        self.assertIn("上海时间次日", payload["notes"][0])
        self.assertEqual(payload["sourceUrl"], "https://example.org/a_(1)")
        self.assertNotIn("local.pdf", page.read_text())
        self.assertEqual([s["startSec"] for s in payload["segments"]], [1, 1, 0])
        first = payload["segments"][0]
        self.assertEqual(first["speaker"], "李（主持人） · §1（第 4 页，仅复核窗口 1.23–2.7 秒）")
        self.assertEqual(first["en"], "A </script> __BACK_LABEL__")
        self.assertEqual(first["cn"], "译文。\n> 异读。")
        self.assertFalse(payload["audioFile"])
        write = library.write_bytes
        def interrupt(path, content):
            if path == self.cfg:
                raise InterruptedError
            write(path, content)
        with patch.object(library, "write_bytes", interrupt), self.assertRaises(InterruptedError):
            library.apply(plan)
        self.assertFalse((self.out / "index.html").exists())
        library.apply(plan)
        self.assertEqual((self.out / rep["html"]).read_bytes(), page.read_bytes())
        with patch.object(library, "write_bytes", side_effect=AssertionError):
            library.apply(plan)
            library.apply(self.build())

    def test_incremental_update_preserves_legacy_urls_and_other_pages(self):
        library.apply(self.build())
        cfg = read(self.cfg)
        old, = cfg["reports"]
        del old["sourceMd"]
        custom = "custom.html"
        (self.out / old["html"]).rename(self.out / custom)
        index = self.out / "index.html"
        index.write_text(index.read_text().replace(old["html"], custom))
        old["html"] = custom
        self.cfg.write_text(json.dumps(cfg))
        self.src.write_text(self.text.replace("译文。", "本次修订。"))
        library.apply(self.build())
        self.assertIn("本次修订。", (self.out / custom).read_text())
        before = (self.out / custom).stat().st_mtime_ns
        other = self.src.with_name("another.md")
        other.write_text(self.text.replace("abc", "xyz").replace("03-02", "03-03"))
        self.src.unlink()
        library.apply(library.build([other]))
        self.assertEqual((self.out / custom).stat().st_mtime_ns, before)
        cards = BeautifulSoup(index.read_text(), "html.parser").select("a.item")
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[1]["href"], custom)

    def test_stale_or_changed_preview_never_overwrites(self):
        plan = self.build()
        self.src.write_text(self.text + "\n")
        with self.assertRaises(ValueError):
            library.apply(plan)
        self.assertFalse(self.out.exists())
        plan = self.build()
        (plan.parent / "site/index.html").write_text("changed")
        with self.assertRaises(ValueError):
            library.apply(plan)
        self.assertFalse(self.out.exists())
        older = self.build()
        self.src.write_text(self.text.replace("译文。", "新版。"))
        library.apply(self.build())
        with self.assertRaises(ValueError), patch.object(library, "write_bytes", side_effect=AssertionError):
            self.src.write_text(self.text + "\n")
            library.apply(older)

    def test_reject_incomplete_ambiguous_or_out_of_scope(self):
        with self.assertRaises(ValueError):
            library.build([self.src, self.src])
        outside = self.src.parents[2] / "x.md"
        outside.write_text(self.text)
        with self.assertRaises(ValueError):
            library.build([outside])
        for old, new in (("### 00:00", "###00:00"), ("00:01", "00:65"), ("00:03", "00:00"), ("03-02", "02-30"),
                         ("三。", ""), ("## 全文", "## 全文\n遗漏"), ("## 阅读说明", "orch/tmp"),
                         ("abc", ""), ("https:", "javascript:"), ("## 全文", "## 全文\n## 全文")):
            self.src.write_text(self.text.replace(old, new))
            with self.subTest(key=old), self.assertRaises(ValueError):
                self.build()
        self.assertFalse(self.out.exists())

    def test_public_url_and_mention_of_host_are_not_metadata(self):
        text = self.text.replace("org/a_", "org/home/a_").replace("乙 ·", "乙（与主持人应答） ·")
        self.src.write_text(text)
        plan = self.build()
        rep, = read(plan.parent / "config.json")["reports"]
        data = read(plan.parent / "site" / rep["data"])
        self.assertEqual([s["role"] for s in data["segments"]], ["host", "guest", "guest"])

    def test_conflict_at_home_preflight_and_unsafe_target(self):
        library.apply(self.build())
        self.src.write_text(self.text.replace("译文。", "修订。"))
        plan = self.build()
        (self.out / "index.html").write_text("concurrent edit")
        with self.assertRaises(ValueError), patch.object(library, "write_bytes", side_effect=AssertionError):
            library.apply(plan)
        cfg = read(self.cfg)
        cfg["reports"][0]["html"] = "../other.html"
        self.cfg.write_text(json.dumps(cfg))
        with self.assertRaises(ValueError):
            self.build()

    def test_partial_write_is_not_a_new_baseline(self):
        library.apply(self.build())
        self.src.write_text(self.text.replace("译文。", "修订。"))
        plan = self.build()
        rep, = read(self.cfg)["reports"]
        dest = self.out / rep["data"]
        shutil.copyfile(plan.parent / "site" / rep["data"], dest)
        with self.assertRaisesRegex(ValueError, "旧页和数据"):
            self.build()
        library.apply(plan)
        self.assertIn("修订。", (self.out / rep["html"]).read_text())

    def test_conflicting_company_or_source_does_not_replace_legacy_entry(self):
        library.apply(self.build())
        other = self.src.parents[1] / "Second" / "other.md"
        other.parent.mkdir()
        other.write_text(self.text)
        with self.assertRaisesRegex(ValueError, "公司目录"):
            library.build([other])
        cfg = read(self.cfg)
        del cfg["reports"][0]["sourceMd"]
        self.cfg.write_text(json.dumps(cfg))
        other.write_text(self.text.replace("example.org", "example.com"))
        with self.assertRaisesRegex(ValueError, "来源"):
            library.build([other])

    def test_metadata_and_display_cannot_change_content(self):
        plan = self.build()
        cfg = read(plan.parent / "config.json")
        data = read(plan.parent / "site" / cfg["reports"][0]["data"])
        for section in ("ui", "meta"):
            cfg["reports"][0][section] = {"segments": data["segments"]}
            with self.assertRaises(ValidationError):
                site.validate_config(cfg, self.cfg)
            del cfg["reports"][0][section]
        with self.assertRaises(ValidationError):
            site.validate_data(dict(data, audioFile="missing.mp3"))
        data["segments"][0]["startSec"] = 99
        with self.assertRaises(ValueError):
            site.validate_data(data)
        data["segments"] = []
        with self.assertRaises(ValidationError):
            site.validate_data(data)

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe required for audio inspection")
    def test_audio_bytes_format_duration_and_revalidation(self):
        clip = self.src.with_name("录 音.wav")
        with wave.open(str(clip), "wb") as w:
            w.setparams((1, 2, 8000, 0, "NONE", "NONE"))
            w.writeframes(bytes(48000))
        sha = hashlib.sha256(clip.read_bytes()).hexdigest()
        text = self.text.replace("## 阅读说明", f"音频：[录音](录%20音.wav)。SHA-256：{sha}\n\n## 阅读说明")
        self.src.write_text(text)
        plan = self.build()
        library.apply(plan)
        data = read(self.out / read(self.cfg)["reports"][0]["data"])
        self.assertTrue(data["audioFile"].endswith(".wav"))
        self.assertEqual(clip.read_bytes(), (self.out / data["audioFile"]).read_bytes())
        clip.with_suffix(".mp3").write_bytes(clip.read_bytes())
        for change in (text.replace("00:03", "00:04"), text.replace(sha, "0"*64),
                       text.replace(".wav", ".mp3"), self.text):
            self.src.write_text(change)
            with self.assertRaises(ValueError):
                self.build()
        self.src.write_text(text)
        clip.unlink()
        with self.assertRaises(ValueError):
            self.build()
        with self.assertRaises(ValueError):
            library.apply(plan)
