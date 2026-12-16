"""Verify catalog selection and the real library transaction with synthetic inputs."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

from bs4 import BeautifulSoup

from src.tasks.financial_reports import meeting_catalog as meetings
from src.tasks.ir_public_events import catalog
from src.web_transcript import library, site


class EventTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.root / library.OUT.relative_to(library.ROOT)
        self.cfg = self.root / library.CONFIG.relative_to(library.ROOT)
        self.enterContext(patch.multiple(library, ROOT=self.root, CONFIG=self.cfg, OUT=self.out,
                                         WORK=self.root / library.WORK.relative_to(library.ROOT)))
        self.enterContext(patch.object(site, "ROOT", self.root))
        self.src = self.root / "1财报/Example/会场/对照稿.md"
        self.src.parent.mkdir(parents=True)
        self.src.write_text("# Example\n会议日期：2026-03-02。资料：对谈。\n来源：[稿件](https://example.org/a)\n"
                            "\n## 全文\n\n### 00:01-00:02 Speaker\n\nHello\n\n你好。\n")
        self.raw = self.src.with_name("原稿.md")
        self.raw.write_text("Hello")
        self.text = self.item(self.raw, "reading")
        review = "records/reviews/test/check.md"
        (self.root / review).parent.mkdir(parents=True)
        (self.root / review).write_text("核验")
        self.event = dict(event_id="opaque:one", company="Example", display_name="Example", ticker=None,
                          title="对谈", event_date="2026-03-02", latest_added_date="2026-03-03",
                          source_url=None, source_label=None, limitations=None, review_paths=[review],
                          materials=[self.text])
        self.save()

    def item(self, path, kind):
        return dict(path=path.relative_to(self.root).as_posix(), sha256=catalog.digest(path),
                    kind=kind, label=path.name, preferred=True, preference_basis="已核",
                    version=None, source=None)

    def save(self, *other):
        data = dict(schema_version="1.0.0", updated_on="2026-03-03", summary_md="", notes_md="",
                    events=[self.event, *other])
        tracked = {"events": {e["event_id"]: e for e in data["events"]}}
        for name, content in [(catalog.FOLLOWUP, json.dumps(tracked).encode()),
                              (catalog.CATALOG, json.dumps(data).encode()),
                              (catalog.VIEW, catalog.render(data))]:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(content)
        self.args = dict(event_id=self.event["event_id"], reading_sha256=self.text["sha256"],
                         catalog_sha256=catalog.digest(self.root / catalog.CATALOG))

    def row(self):
        return library.catalog([self.event["event_id"]])["events"][0]

    def meeting(self, kind="年度股东大会", *, transfer=False, attachment=False):
        key = self.event["event_id"] if transfer else "meeting:one"
        folder = self.root / "1财报/Example/公司治理" / ("2026-03-02_" + kind)
        folder.mkdir(parents=True, exist_ok=True)
        raw = folder / self.raw.name
        shutil.copyfile(self.raw, raw)
        item = self.item(raw, "attachment" if attachment else "reading")
        entry = dict(self.event, event_id=key, meeting_kind=kind, materials=[item])
        record = dict(company=entry["company"], title=entry["title"], kind=kind,
                      meeting_date=entry["event_date"], eligible_at=None, status="已结",
                      evidence=entry["review_paths"][0])
        followup = dict(schema_version="0.1.0", companies={}, events={key: record})
        data = json.loads((self.root / catalog.CATALOG).read_bytes())
        if transfer:
            data["events"] = []
            (self.root / catalog.CATALOG).write_text(json.dumps(data))
            (self.root / catalog.VIEW).write_bytes(catalog.render(data))
        data["events"] = [entry]
        (self.root / meetings.FOLLOWUP).write_text(json.dumps(followup))
        (self.root / meetings.CATALOG).write_text(json.dumps(data))
        (self.root / meetings.VIEW).write_bytes(meetings.render(data))
        return dict(source="meetings", event_id=key, reading_sha256=item["sha256"],
                    catalog_sha256=catalog.digest(self.root / meetings.CATALOG))

    def test_dual_catalog_query_is_root_scoped(self):
        args = self.meeting(attachment=True)
        other = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        library.apply(library.build([self.src], **self.args))
        shutil.copytree(self.root, other, dirs_exist_ok=True)
        self.src.write_text("只改默认根的对照稿")
        self.assertEqual(self.row()["status"], "旧版")
        combined = library.catalog(root=other, source="all")
        public, meeting = combined["events"]
        self.assertEqual(public["status"], "同版")
        self.assertEqual(public["category"], "公开活动")
        self.assertEqual(meeting["status"], "待核")
        self.assertEqual(meeting["category"], "年度股东大会")
        self.assertEqual(meeting["catalog_sha256"], combined["checks"]["meetings"]["json_sha256"])
        self.assertEqual(library.catalog([args["event_id"]], source="all", root=other)["events"], [meeting])
        with self.assertRaisesRegex(ValueError, "阅读稿"):
            library.build([self.src], **args)
        with self.assertRaisesRegex(ValueError, "没有活动"):
            library.catalog([args["event_id"]])
        (other / self.out.relative_to(self.root) / "index.html").write_text("broken")
        with self.assertRaisesRegex(ValueError, "首页"):
            library.catalog(root=other, source="all")
        self.assertEqual(library.ROOT, self.root)

    def test_reviewed_chinese_attachment_keeps_its_own_identity(self):
        args = self.meeting(attachment=True)
        args["attachment_sha256"] = args.pop("reading_sha256")
        src = self.root / "1财报/Example/问答.md"
        src.write_text("# 问答\n会议日期：2026-03-02。资料：中文纪要。\n正文语言：中文\n"
                       "来源：参会者提供\n\n## 全文\n\n### 未定位 A1 · 第 2 页\n\n第一段。\n\n第二段。")
        with self.assertRaisesRegex(ValueError, "中文原文"):
            library.build([self.src], **args)
        with self.assertRaisesRegex(ValueError, "原件版本"):
            library.build([src], **{**args, "attachment_sha256": "0"*64})
        library.apply(library.build([src], **args))
        report, = json.loads(self.cfg.read_bytes())["reports"]
        self.assertNotIn("reading_sha256", report["publicEvent"])
        self.assertEqual(report["publicEvent"]["chinese_sha256"], catalog.digest(src))
        page = BeautifulSoup((self.out / report["html"]).read_text(), "html.parser")
        data = json.loads(page.select_one("#payload").string)
        self.assertEqual(data["sourceUrl"], "")
        self.assertEqual(data["sourceLabel"], "参会者提供")
        self.assertIsNone(data["segments"][0]["en"])
        self.assertEqual(data["segments"][0]["cn"], "第一段。\n\n第二段。")
        self.assertIn("中文原文", page.get_text())
        self.assertIn("中文原文", (self.out / "index.html").read_text())
        library.apply(library.restyle())
        self.assertEqual(library.catalog(source="meetings")["events"][0]["status"], "同版")
        src.write_text("changed")
        self.assertEqual(library.catalog(source="meetings")["events"][0]["status"], "待核")

    def test_chinese_reading_requires_explicit_language_and_consistent_segments(self):
        self.src.write_text(self.src.read_text().replace("来源：", "正文语言：中文\n来源："))
        with self.assertRaisesRegex(ValueError, "中文原文"):
            library.build([self.src], **self.args)
        self.src.write_text(self.src.read_text().replace("Hello\n\n", ""))
        library.apply(library.build([self.src], **self.args))
        self.assertEqual(self.row()["status"], "同版")
        with self.assertRaisesRegex(ValueError, "仅有附件"):
            library.build([self.src], event_id=self.args["event_id"], catalog_sha256=self.args["catalog_sha256"],
                          attachment_sha256=self.text["sha256"])

    def test_transfer_during_combined_read_requires_retry(self):
        read = catalog.read_catalog

        def transfer(root):
            result = read(root)
            self.meeting(transfer=True)
            return result

        with patch.object(catalog, "read_catalog", transfer), self.assertRaisesRegex(ValueError, "跨清单"):
            library.catalog(source="all")
        row, = library.catalog(source="all")["events"]
        self.assertEqual(row["source"], "meetings")

    def test_transfer_reuses_report_and_restyles_only_html(self):
        library.apply(library.build([self.src], **self.args))
        rep, = json.loads(self.cfg.read_bytes())["reports"]
        page = self.out / rep["html"]
        self.assertEqual(BeautifulSoup(page.read_text(), "html.parser").body["data-category"], "公开活动")
        args = self.meeting(transfer=True)
        row, = library.catalog(source="all")["events"]
        self.assertEqual((row["status"], row["source"]), ("同版", "meetings"))
        self.assertEqual(row["candidates"][0]["id"], rep["id"])
        old = {p: p.read_bytes() for p in (self.cfg, self.out / rep["data"])}
        plan = library.restyle()
        self.assertEqual(set(json.loads(plan.read_bytes())["targets"]), {"index.html", rep["html"]})
        view = self.root / meetings.VIEW
        original = view.read_bytes()
        view.write_bytes(original + b" ")
        with self.assertRaisesRegex(ValueError, "清单版本"):
            library.apply(plan)
        view.write_bytes(original)
        library.apply(plan)
        for p, data in old.items():
            self.assertEqual(p.read_bytes(), data)
        for path, selector in ((page, "body"), (self.out / "index.html", "a.item")):
            tag = BeautifulSoup(path.read_text(), "html.parser").select_one(selector)
            self.assertEqual(tag["data-category"], "年度股东大会")
        with self.assertRaisesRegex(ValueError, "清单版本"):
            library.build([self.src], **dict(args, catalog_sha256=self.args["catalog_sha256"]))
        library.apply(library.build([self.src], **args))
        new, = json.loads(self.cfg.read_bytes())["reports"]
        self.assertEqual((new["id"], new["html"]), (rep["id"], rep["html"]))

    def test_text_only_special_meeting_and_stale_inputs(self):
        args = self.meeting("临时股东大会")
        row, = library.catalog(source="meetings")["events"]
        self.assertEqual((row["status"], row["audio_sha256"]), ("缺篇", None))
        self.src.write_text(self.src.read_text().replace("00:01-00:02", "未定位"))
        plan = library.build([self.src], **args)
        for name in (meetings.CATALOG, meetings.VIEW):
            path = self.root / name
            raw = path.read_bytes()
            path.write_bytes(raw + b" ")
            with self.assertRaisesRegex(ValueError, "清单版本"):
                library.apply(plan)
            path.write_bytes(raw)
        library.apply(plan)
        rep, = json.loads(self.cfg.read_bytes())["reports"]
        data = json.loads((self.out / rep["data"]).read_bytes())
        self.assertFalse(data["audioFile"])
        self.assertIsNone(data["segments"][0]["startSec"])
        self.assertEqual(library.catalog(source="meetings")["events"][0]["status"], "同版")
        page = BeautifulSoup((self.out / rep["html"]).read_text(), "html.parser")
        home = BeautifulSoup((self.out / "index.html").read_text(), "html.parser")
        self.assertEqual(page.body["data-category"], "临时股东大会")
        self.assertEqual(page.select_one("#category").get_text(), "临时股东大会")
        self.assertEqual(page.select_one("#backLink")["href"], "index.html")
        self.assertEqual(home.select_one(".item .category").get_text(), "临时股东大会")
        self.assertEqual([t["href"] for t in home.select(".categories a")],
                         ["#all", "#events", "#agm", "#egm"])

    def test_new_catalog_and_index_are_independent_of_archived_site(self):
        old = self.root / "output/web/dayu-research-site"
        old.mkdir(parents=True)
        (old / "index.html").write_text("archived")
        previous = self.root / "config/web_transcript.json"
        previous.parent.mkdir(exist_ok=True)
        previous.write_text("archived config")
        self.assertEqual(self.row()["status"], "缺篇")
        self.assertFalse(self.out.exists())
        library.apply(library.build([self.src], **self.args))
        self.assertEqual(self.row()["status"], "同版")
        self.assertEqual(self.out, self.root / "output/web/public-events")
        self.assertEqual(self.cfg, self.root / "config/web_public_events.json")
        report, = json.loads(self.cfg.read_bytes())["reports"]
        self.assertEqual({p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()},
                         {"index.html", report["html"], report["data"]})
        self.assertEqual(previous.read_text(), "archived config")
        self.assertEqual(list(old.iterdir()), [old / "index.html"])
        self.assertEqual((old / "index.html").read_text(), "archived")

    def test_missing_bound_relocated_and_updated(self):
        other = dict(self.event, event_id="same-day", title="同日另一场")
        self.save(other)
        self.assertEqual(self.row()["status"], "缺篇")
        self.assertFalse(self.cfg.exists() or self.out.exists() or library.WORK.exists())
        with self.assertRaisesRegex(ValueError, "没有活动"):
            library.catalog(["other"])
        plan = library.build([self.src], **self.args)
        library.apply(plan)
        self.assertEqual([e["status"] for e in library.catalog()["events"]], ["同版", "缺篇"])
        report, = json.loads(self.cfg.read_bytes())["reports"]
        self.assertEqual(report["publicEvent"], {**self.args, "audio_sha256": None,
                                                "bilingual_sha256": catalog.digest(self.src)})
        self.assertNotIn(self.args["event_id"], (self.out / report["html"]).read_text())
        with self.assertRaisesRegex(ValueError, "已关联"):
            library.build([self.src], **dict(self.args, event_id="same-day"))
        with self.assertRaisesRegex(ValueError, "已关联"):
            library.build([self.src])
        second = self.src.with_name("第二场.md")
        second.write_text(self.src.read_text().replace("# Example", "# 第二场"))
        library.apply(library.build([second], **dict(self.args, event_id="same-day")))
        self.assertEqual(len({e["candidates"][0]["html"] for e in library.catalog()["events"]}), 2)
        self.raw = self.raw.rename(self.raw.with_name("迁址.md"))
        self.text.update(self.item(self.raw, "reading"))
        self.save(other)
        self.assertEqual(self.row()["status"], "同版")
        self.raw.write_text("Revised")
        self.text.update(self.item(self.raw, "reading"))
        self.save(other)
        self.assertEqual(self.row()["status"], "旧版")
        moved = self.src.rename(self.src.with_name("新译.md"))
        moved.write_text(moved.read_text().replace("Hello", "Revised"))
        library.apply(library.build([moved], **self.args))
        self.assertEqual(self.row()["status"], "同版")
        self.assertEqual(self.row()["candidates"][0]["html"], report["html"])
        moved.write_text(moved.read_text() + "\n")
        self.assertEqual(self.row()["status"], "旧版")
        moved.unlink()
        self.assertEqual(self.row()["status"], "待核")

    def test_freeze_and_fail_closed(self):
        for key, value in [("catalog_sha256", "0"*64), ("reading_sha256", "1"*64), ("event_id", None)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                library.build([self.src], **{**self.args, key: value})
        plan = library.build([self.src], **self.args)
        for path in (catalog.CATALOG, catalog.VIEW, self.raw, self.src):
            file = self.root / path
            before = file.read_bytes()
            file.write_bytes(before + b" ")
            with self.subTest(path=path), self.assertRaises(ValueError):
                library.apply(plan)
            self.assertFalse(self.cfg.exists() or self.out.exists())
            file.write_bytes(before)
        (self.root / catalog.VIEW).write_text("不同步")
        with self.assertRaisesRegex(ValueError, "Markdown"):
            library.catalog()

    def test_legacy_page_is_a_hint_and_preserves_its_url(self):
        library.apply(library.build([self.src]))
        rep, = json.loads(self.cfg.read_bytes())["reports"]
        path = self.out / rep["data"]
        data = json.loads(path.read_bytes())
        key = data["localId"]
        path.write_text(json.dumps(dict(data, localId=key + "。")))
        self.assertEqual(self.row()["status"], "待核")
        legacy_id = self.row()["candidates"][0]["localId"]
        path.write_text(json.dumps(dict(data, localId="different")))
        with self.assertRaisesRegex(ValueError, "旧页和数据"):
            library.catalog()
        path.write_text(json.dumps(data))
        moved = self.src.rename(self.src.with_name("新版.md"))
        moved.write_text(moved.read_text().replace("# Example", "# Example revision"))
        with self.assertRaisesRegex(ValueError, "候选"):
            library.build([moved], **self.args)
        library.apply(library.build([moved], local_id=legacy_id, **self.args))
        self.assertEqual(self.row()["candidates"], [dict(id=rep["id"], html=rep["html"], localId=key)])

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe required")
    def test_pair_by_hash_not_order_and_reject_changed_track(self):
        audio = []
        for i in (1, 2):
            track = self.src.with_name(f"{i}.wav")
            with wave.open(str(track), "wb") as w:
                w.setparams((1, 2, 8000, 0, "NONE", "NONE"))
                w.writeframes(bytes([i]) * 48000)
            audio.append(self.item(track, "audio"))
        alternate = self.raw.with_name("早期稿.md")
        alternate.write_text("Earlier")
        alt = self.item(alternate, "reading")
        alt.update(audio_sha256=audio[0]["sha256"], preferred=False, preference_basis=None)
        self.event["materials"] = [alt, *audio, self.text]
        self.save()
        self.assertEqual(self.row()["status"], "待核")
        self.text["audio_sha256"] = audio[1]["sha256"]
        self.save()
        self.assertEqual(self.row()["reading_sha256"], self.text["sha256"])
        self.assertEqual(self.row()["audio_sha256"], audio[1]["sha256"])
        body = self.src.read_text().replace("## 全文", "音频：[录音](1.wav)\n\n## 全文")
        self.src.write_text(body)
        with self.assertRaisesRegex(ValueError, "配对"):
            library.build([self.src], **self.args)
        self.src.write_text(body.replace("1.wav", "2.wav"))
        library.apply(library.build([self.src], **self.args))
        self.assertEqual(self.row()["status"], "同版")
        self.text["audio_sha256"] = audio[0]["sha256"]
        self.save()
        self.assertEqual(self.row()["status"], "旧版")
        alt.update(preferred=True, preference_basis="待比较")
        self.save()
        self.assertEqual(self.row()["status"], "待核")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_continuous_playback_is_opt_in_and_keeps_original_identity(self):
        track = self.src.with_name("short.m4a")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "sine=sample_rate=48000:duration=2.4", "-c:a", "aac", "-bsf:a",
                        "setts=ts=STARTPTS+N*768:duration=768", str(track)], check=True)
        item = self.item(track, "audio")
        self.text["audio_sha256"] = item["sha256"]
        self.event["materials"].append(item)
        self.src.write_text(self.src.read_text().replace("## 全文", "音频：[录音](short.m4a)\n\n## 全文")
                            .replace("00:01-00:02", "00:02-00:03"))
        self.save()
        with self.assertRaisesRegex(ValueError, "超出录音时长"):
            library.build([self.src], **self.args)
        library.apply(library.build([self.src], continuous_audio=True, **self.args))
        report, = json.loads(self.cfg.read_bytes())["reports"]
        meta = report["publicEvent"]
        self.assertEqual(catalog.digest(track), item["sha256"])
        self.assertEqual(meta["audio_sha256"], item["sha256"])
        self.assertNotEqual(meta["playback_sha256"], item["sha256"])
        self.assertEqual(meta["playback_sha256"], catalog.digest(self.out / site.audio_target(report)))
        with patch.object(library, "_continuous_copy", side_effect=AssertionError):
            plan = library.restyle()
            self.assertEqual(catalog.digest(plan.parent / "site" / site.audio_target(report)),
                             meta["playback_sha256"])
            library.apply(plan)
        self.assertEqual(self.row()["status"], "同版")

    def test_changed_decoded_content_blocks_playback_copy(self):
        with patch.object(subprocess, "run"), patch.object(subprocess, "check_output",
                                                          side_effect=[b"SHA256=aaaa", b"SHA256=bbbb"]):
            with self.assertRaisesRegex(ValueError, "解码内容不一致"):
                library._continuous_copy(self.src, self.root / "playback.m4a")
