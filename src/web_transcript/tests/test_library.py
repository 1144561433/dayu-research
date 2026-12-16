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
        self.out = root / library.OUT.relative_to(library.ROOT)
        self.cfg = root / library.CONFIG.relative_to(library.ROOT)
        self.enterContext(patch.multiple(library, ROOT=root, CONFIG=self.cfg, OUT=self.out,
                                         WORK=root / library.WORK.relative_to(library.ROOT)))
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

    def test_chinese_and_bilingual_segments_cannot_mix(self):
        data, _ = site.parse_markdown(self.text)
        data["segments"][0]["en"] = None
        for lang in (None, "zh"):
            if lang:
                data["language"] = lang
            with self.assertRaises(ValidationError):
                site.validate_data(data)

    def test_explicit_unlocated_segment_keeps_text_and_no_seek(self):
        self.src.write_text(self.text.replace("00:01-00:02 乙", "未定位 乙"))
        library.apply(self.build())
        report, = read(self.cfg)["reports"]
        data = read(self.out / report["data"])
        one, missing, zero = data["segments"]
        self.assertEqual([one["startSec"], zero["startSec"]], [1, 0])
        self.assertEqual([missing[k] for k in ("start", "end", "startSec")], [None]*3)
        self.assertEqual((missing["speaker"], missing["en"], missing["cn"]), ("乙 · §2", "Two", "二。"))
        for key in ("start", "end", "startSec"):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                site.validate_data(dict(data, segments=[dict(missing, **{key: zero[key]})]))
        with self.assertRaises(ValueError):
            site.parse_markdown(self.src.read_text().replace("未定位 乙", "乙"))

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

    def test_titles_and_card_details_keep_source_identity(self):
        self.src.write_text(self.text.replace("# A & B", "# A & B（中英文对照）"))
        plan = self.build()
        rep, = read(plan.parent / "config.json")["reports"]
        folder = plan.parent / "site"
        home = BeautifulSoup((folder / "index.html").read_text(), "html.parser")
        page = BeautifulSoup((folder / rep["html"]).read_text(), "html.parser")
        self.assertEqual(home.select_one(".item h3").text, "A & B")
        self.assertEqual(page.select_one("#heroTitle").text, "A & B")
        self.assertEqual(json.loads(page.select_one("#payload").string)["title"], "A & B（中英文对照）")
        self.assertEqual(home.select_one(".item time")["datetime"], "2026-03-02")
        self.assertNotIn("可回听", home.select_one(".item").text)
        self.assertEqual(page.select_one(".toc-toggle")["aria-expanded"], "false")

    def test_restyle_keeps_the_reviewed_edition_and_rejects_concurrent_change(self):
        with self.assertRaisesRegex(ValueError, "没有可更新"):
            library.restyle()
        library.apply(self.build())
        rep, = read(self.cfg)["reports"]
        data, page = self.out / rep["data"], self.out / rep["html"]
        self.src.write_text("尚未核验的新稿")
        # A change in presentation must not normalize local configuration bytes.
        self.cfg.write_text(json.dumps(read(self.cfg)))
        original = {p: p.read_bytes() for p in (self.cfg, data, page)}
        theme = self.src.with_name("style.css")
        theme.write_text(":root{--test-color:blue}")
        with patch.object(site, "THEME", theme):
            plan = library.restyle()
        self.assertEqual(set(read(plan)["targets"]), {"index.html", rep["html"]})
        self.assertEqual(page.read_bytes(), original[page])
        data.write_bytes(original[data] + b" ")
        with self.assertRaisesRegex(ValueError, "并发变化"):
            library.apply(plan)
        self.assertEqual(page.read_bytes(), original[page])
        data.write_bytes(original[data])
        with patch.object(library, "write_bytes", wraps=library.write_bytes) as save:
            library.apply(plan)
            self.assertEqual([c.args[0] for c in save.call_args_list], [page, self.out / "index.html"])
        for p in (self.cfg, data):
            self.assertEqual(p.read_bytes(), original[p])
        for p in (page, self.out / "index.html"):
            dom = BeautifulSoup(p.read_text(), "html.parser")
            self.assertIn(theme.read_text(), dom.style.string)
            self.assertFalse(dom.select('link[rel="stylesheet"],script[src]'))
        self.assertEqual(json.loads(BeautifulSoup(page.read_text(), "html.parser").select_one("#payload").string),
                         read(data))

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

    def test_revision_can_move_without_putting_identity_in_the_transcript(self):
        self.src.write_text(self.text.replace("本地文档标识：abc", ""))
        library.apply(self.build())
        old, = read(self.cfg)["reports"]
        key = read(self.out / old["data"])["localId"]
        moved = self.src.with_name("论坛-v2.md")
        moved.write_text(self.src.read_text().replace("A & B", "A and B"))
        with self.assertRaises(ValueError):
            library.build([moved], local_id="unknown")
        with self.assertRaises(ValueError):
            library.build([self.src, moved], local_id=key)
        library.apply(library.build([moved], local_id=key))
        new, = read(self.cfg)["reports"]
        self.assertEqual(new["html"], old["html"])
        self.assertTrue(new["sourceMd"].endswith("论坛-v2.md"))
        self.assertEqual(read(self.out / new["data"])["localId"], key)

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

    def test_source_only_edit_and_interrupted_recovery(self):
        library.apply(self.build())
        rep, = read(self.cfg)["reports"]
        self.src.write_text(self.text.replace("example.org/a_", "example.org/b_"))
        plan = self.build()
        self.src.write_text(self.text.replace("译文。", "下个版本。"))
        with self.assertRaisesRegex(ValueError, "稿件或录音已变化"):
            library.apply(plan, resume=True)
        shutil.copyfile(plan.parent / "site" / rep["data"], self.out / rep["data"])
        with self.assertRaisesRegex(ValueError, "旧页和数据"):
            self.build()
        with self.assertRaisesRegex(ValueError, "稿件或录音已变化"):
            library.apply(plan)
        page = self.out / rep["html"]
        original = page.read_bytes()
        page.write_text("other edit")
        with self.assertRaisesRegex(ValueError, "并发变化"):
            library.apply(plan, resume=True)
        page.write_bytes(original)
        library.apply(plan, resume=True)
        self.assertIn("example.org/b_", page.read_text())
        self.assertIn("下个版本。", self.src.read_text())
        library.apply(self.build())
        self.assertIn("下个版本。", page.read_text())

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
    def test_reader_facing_headers_bind_audio_without_technical_fields(self):
        clip = self.src.with_name("留存 录音.wav")
        with wave.open(str(clip), "wb") as w:
            w.setparams((1, 2, 8000, 0, "NONE", "NONE"))
            w.writeframes(bytes(48000))
        audio = clip.read_bytes()
        link = "[会议录音](留存%20录音.wav)"
        src = "# 甲 2026Q1 业绩电话会\n\n会议日期：2026-03-02。资料：主会。\n\n来源：[公司稿](https://example.org/a)"
        for suffix in ("\n\n音频：" + link, " · " + link):
            text = src + suffix + "\n\n## 全文" + self.text.partition("## 全文")[2]
            self.src.write_text(text)
            plan = self.build()
            rep, = read(plan.parent / "config.json")["reports"]
            data = read(plan.parent / "site" / rep["data"])
            self.assertEqual(data["audioHash"], hashlib.sha256(audio).hexdigest())
            self.assertTrue(data["localId"])
            self.assertEqual((plan.parent / "site" / data["audioFile"]).read_bytes(), audio)
            clip.write_bytes(audio + b"changed")
            with self.assertRaisesRegex(ValueError, "稿件或录音已变化"):
                library.apply(plan)
            clip.write_bytes(audio)
            library.apply(plan)
            self.assertEqual(self.src.read_text(), text)
            self.assertEqual(len(read(self.cfg)["reports"]), 1)
        for addition in ("\n音频：" + link, ""):
            self.src.write_text(text.replace(" · " + link, "\n音频：" + link + (addition or "。SHA-256：bad")))
            with self.assertRaises(ValueError):
                self.build()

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
        # A static host receives just this directory, at an arbitrary location.
        moved = shutil.copytree(self.out, self.src.parents[2] / "standalone")
        index = BeautifulSoup((moved / "index.html").read_text(), "html.parser")
        page = moved / index.select_one("a.item")["href"]
        self.assertEqual(page.parent, moved)
        dom = BeautifulSoup(page.read_text(), "html.parser")
        self.assertEqual(dom.select_one("#backLink")["href"], "index.html")
        recording = page.parent / json.loads(dom.select_one("#payload").string)["audioFile"]
        self.assertTrue(recording.resolve().is_relative_to(moved))
        self.assertEqual(recording.read_bytes(), clip.read_bytes())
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
