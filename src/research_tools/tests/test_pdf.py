"""Synthetic mechanical-contract tests, not company financial acceptance."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from src.research_tools.tests.pdf_fixtures import make_pdf

from src.research_tools import pdf
from src.research_tools.artifacts import sha256_bytes


def make_fixture(path):
    make_pdf(path, pages=[[(30,40,'Repeat quote (12.0%)'), (30,80,'Repeat quote (12.0%)'),
                          (30,120,'Amount (100) -10 20%'), (30,150,'Across'), (30,170,'lines')],
                         [(30,40,'Rotated text')], []], rotations=[0,90,0])


def first_line_box(index):
    line = index["blocks"][0]["lines"][0]
    x0, y0, x1, y1 = line["bbox"]
    return [x0 - 1, y0 - 1, x1 + 1, y1 + 1]


class PDFTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.path = self.folder / "source.pdf"
        make_fixture(self.path)
        self.content = self.path.read_bytes()
        self.digest = sha256_bytes(self.content)

    def tearDown(self):
        self.temporary.cleanup()

    def test_caller_cannot_rewrite_snapshot_via_extracted_records(self):
        with pdf.PDFSnapshot(self.path) as source:
            index = source.index([1])
            box = first_line_box(index['pages'][0])
            spec = {'source_sha256': self.digest, 'cells':[{'cell_id':'x','physical_page':1,'bbox':box}]}
            index['source']['sha256'] = '0' * 64
            index['pages'][0]['characters'][0]['char'] = '!'
            first = pdf.read_cells(source, spec)['cells'][0]
            self.assertTrue(first['raw_text'].startswith('Repeat'))
            first['characters'][0]['bbox'][0] = -1
            self.assertTrue(pdf.read_cells(source, spec)['cells'][0]['raw_text'].startswith('Repeat'))

    def test_overflow_is_per_item_and_zero_padding_preserves_all_sides(self):
        with pdf.PDFSnapshot(self.path) as source:
            plan = pdf.prepare_render_plan(source, dict(source_sha256=self.digest, issue_id='x', scale=1,
                    physical_page=1, marks=[dict(role='number', bbox=[20,20,100,100])]), padding=0)
            result = pdf.render_evidence_batch(source, [dict(plan,scale=10**333),
                dict(plan,crop=[0,0,10**333,10]), plan], self.folder/'batch')
            self.assertEqual((result['failed'],result['generated']), (2,1))
            with Image.open(result['items'][2]['marked_image']['path']) as marked:
                for point in ((0,20),(20,0),(79,20),(20,79)):
                    self.assertEqual(marked.convert('RGB').getpixel(point), (220,0,0))

    def test_snapshot_reads_source_once_and_does_not_reopen(self):
        original = pdf.read_bytes_checked
        with patch.object(pdf, "read_bytes_checked", wraps=original) as read:
            with pdf.PDFSnapshot(self.path, self.digest) as source:
                self.path.write_bytes(b"changed after snapshot; not a PDF")
                indexed = source.index([1, 2, 3])
                self.assertIn("Repeat quote", indexed["pages"][0]["text"])
                self.assertEqual(indexed["source"]["sha256"], self.digest)
                self.assertEqual(indexed["pages"][2]["native_text_status"], "no_native_text")
                result = pdf.render_evidence(source, self.plan(source), self.folder / "snapshot_render")
                self.assertEqual(result["source"]["sha256"], self.digest)
        self.assertEqual(read.call_count, 1)

    def test_changed_source_hash_rejected(self):
        self.path.write_bytes(self.content + b"\n%changed")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            pdf.PDFSnapshot(self.path, self.digest)

    def test_index_preserves_characters_offsets_and_rotation(self):
        with pdf.PDFSnapshot(self.path) as source:
            indexed = source.index([1, 2])
            for page in indexed["pages"]:
                self.assertEqual(page["text"], "".join(c["char"] for c in page["characters"]))
                self.assertEqual(list(range(len(page["text"]))), [c["offset"] for c in page["characters"]])
            rotated = indexed["pages"][1]
            self.assertEqual(rotated["original_rotation"], 90)
            self.assertEqual(rotated["bounds"], [0, 0, 300, 200])
            self.assertLess(first_line_box(rotated)[0], 40)
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_page_validation_precedes_cache_lookup(self):
        with pdf.PDFSnapshot(self.path) as source:
            source.page_index(1)
            for invalid in [True, 1.0, False, 0, 4, None, "1"]:
                with self.subTest(page=invalid), self.assertRaises(ValueError):
                    source.page_index(invalid)
            for pages in [[], [1, 1], [0], [4]]:
                with self.subTest(pages=pages), self.assertRaises(ValueError):
                    source.index(pages)

    def test_quotes_report_all_matches_and_strict_mode(self):
        with pdf.PDFSnapshot(self.path) as source:
            indexed = source.index([1, 2, 3])
            result = pdf.locate_quote(indexed, "Repeat quote")
            self.assertEqual(result["status"], "ambiguous")
            self.assertEqual(len(result["matches"]), 2)
            self.assertEqual([m["original_text"] for m in result["matches"]], ["Repeat quote"] * 2)
            self.assertEqual(pdf.locate_quote(indexed, "Repeatquote")["status"], "not_found")
            self.assertEqual(pdf.locate_quote(indexed, "Repeatquote", "whitespace")["status"], "ambiguous")
            self.assertEqual(pdf.locate_quote(indexed, "-12.0%")["status"], "not_found")
            self.assertEqual(pdf.locate_quote(indexed, "Acrosslines")["status"], "not_found")
            joined = pdf.locate_quote(indexed, "Across lines", "whitespace")
            self.assertEqual(joined["status"], "found")
            self.assertEqual(joined["matches"][0]["original_text"], "Across\nlines")
            self.assertEqual(len(joined["matches"][0]["line_bboxes"]), 2)
            blank = pdf.locate_quote(source.index([3]), "anything")
            self.assertEqual(blank["status"], "not_found")
            self.assertEqual(blank["pages_without_native_text"], [3])
            for quote, mode in [("", "exact"), (" \n", "whitespace"), ("x", "loose")]:
                with self.assertRaises(ValueError):
                    pdf.locate_quote(indexed, quote, mode)

    def test_overlapping_quote_occurrences_are_returned(self):
        with pdf.PDFSnapshot(self.path) as source:
            index = source.index([1])
        # Dedicated synthetic index exercises overlapping occurrences, independent of font shaping.
        page = index["pages"][0]
        page["text"] = "aaaa"
        page["characters"] = [{"char": "a", "offset": i, "line_id": "0:0", "bbox": [i, 0, i + 1, 1]} for i in range(4)]
        result = pdf.locate_quote(index, "aa")
        self.assertEqual([m["start"] for m in result["matches"]], [0, 1, 2])

    def plan(self, source, physical_page=1):
        return {"source_sha256": source.identity["sha256"], "issue_id": "synthetic-issue",
                "physical_page": physical_page, "crop": [10, 10, 230, 100], "scale": 2,
                "marks": [{"role": "explicit_text", "bbox": first_line_box(source.page_index(physical_page))}]}

    def test_render_rotation_crop_red_boxes_and_no_clobber(self):
        output = self.folder / "render"
        with pdf.PDFSnapshot(self.path) as source:
            result = pdf.render_evidence(source, self.plan(source, 2), output)
            self.assertEqual(result["original_rotation"], 90)
            self.assertEqual(result["visual_review"], "pending")
            with Image.open(output / "original.png") as image:
                self.assertEqual(image.size, (600, 400))
            with Image.open(output / "marked.png") as image:
                self.assertEqual(image.size, (440, 180))
                pixels = image.load()
                red = sum(pixels[x, y][0] > 150 and pixels[x, y][1] < 40 and pixels[x, y][2] < 40
                          for y in range(image.height) for x in range(image.width))
                self.assertGreater(red, 30)
            for name in ("original_image", "marked_image"):
                record = result[name]
                self.assertEqual(sha256_bytes(Path(record["path"]).read_bytes()), record["sha256"])
            self.assertEqual(json.loads((output / "manifest.json").read_text()), result)
            with self.assertRaises(FileExistsError):
                pdf.render_evidence(source, self.plan(source), output)
            with self.assertRaises(FileExistsError):
                pdf.render_evidence(source, self.plan(source), self.path)
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_render_rejects_hash_bounds_nonfinite_and_empty_marks_before_output(self):
        with pdf.PDFSnapshot(self.path) as source:
            changes = [{"source_sha256": "0" * 64}, {"crop": [-1, 0, 300, 200]},
                       {"crop": [0, 0, 0, 20]}, {"crop": [0, 0, float("nan"), 20]},
                       {"physical_page": True}, {"marks": []}, {"scale": 0},
                       {"marks": [{"role": "bad", "bbox": [0, 0, 30, 30]}]}]
            for i, change in enumerate(changes):
                plan = {**self.plan(source), **change}
                output = self.folder / f"invalid{i}"
                with self.subTest(change=change), self.assertRaises(ValueError):
                    pdf.render_evidence(source, plan, output)
                self.assertFalse(output.exists())

    def test_batch_shares_only_full_pages_preserves_single_render_and_rotation(self):
        with pdf.PDFSnapshot(self.path) as source:
            first = self.plan(source, 2)
            second = {**first, "issue_id": "second", "crop": [5, 5, 250, 150]}
            third = {**first, "issue_id": "other-scale", "scale": 1}
            plans = [first, second, third]
            originals = [pdf.render_evidence(source, p, self.folder / f"single-{i}")
                         for i, p in enumerate(plans)]
            render = pdf.pdf_backend.render_image
            with patch.object(pdf.pdf_backend, 'render_image', wraps=render) as calls:
                batch = pdf.render_evidence_batch(source, plans, self.folder / "batch")
            self.assertEqual(calls.call_count, 2)
            self.assertEqual([c.args[3] for c in calls.call_args_list], [2, 1])
            self.assertEqual(batch["original_images_written"], 2)
            self.assertEqual((batch["generated"], batch["failed"]), (3, 0))
            for item, old in zip(batch["items"], originals):
                manifest = json.loads(Path(item["manifest"]).read_text())
                self.assertEqual(manifest["visual_review"], "pending")
                self.assertEqual(manifest["original_rotation"], 90)
                for key in ("original_image", "marked_image"):
                    self.assertEqual(Path(manifest[key]["path"]).read_bytes(), Path(old[key]["path"]).read_bytes())
                self.assertEqual(manifest["marks"], old["marks"])
                self.assertEqual(manifest["plan_input"]["sha256"], sha256_bytes(Path(manifest["plan_input"]["path"]).read_bytes()))
            self.assertEqual(batch["items"][0]["original_image"]["path"], batch["items"][1]["original_image"]["path"])
            self.assertNotEqual(batch["items"][0]["marked_image"]["path"], batch["items"][1]["marked_image"]["path"])
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_batch_keeps_item_errors_does_not_reuse_previous_batch(self):
        with pdf.PDFSnapshot(self.path) as source:
            valid = self.plan(source)
            invalid = {**valid, "source_sha256": "0" * 64}
            batch = pdf.render_evidence_batch(source, [invalid, valid], self.folder / "batch")
            self.assertEqual((batch["generated"], batch["failed"]), (1, 1))
            self.assertIn("source_sha256", batch["items"][0]["error"])
            self.assertEqual(batch, json.loads((self.folder / "batch/batch.json").read_text()))
            with self.assertRaises(FileExistsError):
                pdf.render_evidence_batch(source, [valid], self.folder / "batch")
            again = pdf.render_evidence_batch(source, [valid], self.folder / "next")
            self.assertEqual(again["original_images_written"], 1)
            self.assertNotEqual(again["items"][0]["original_image"]["path"], batch["items"][1]["original_image"]["path"])
            for bad in ([], None, {}, "plan"):
                with self.assertRaises(ValueError):
                    pdf.render_evidence_batch(source, bad, self.folder / "bad")

    def test_batch_io_failure_keeps_other_items_and_partial_evidence(self):
        with pdf.PDFSnapshot(self.path) as source:
            original_write = pdf.write_bytes_new
            def fail_first_mark(path, content):
                if Path(path).name == "marked.png" and Path(path).parent.name == "item-000000":
                    raise OSError("synthetic marked-image failure")
                return original_write(path, content)
            with patch.object(pdf, "write_bytes_new", side_effect=fail_first_mark):
                report = pdf.render_evidence_batch(source, [self.plan(source), self.plan(source)], self.folder / "partial")
            self.assertEqual((report["generated"], report["failed"]), (1, 1))
            self.assertEqual(report["original_images_written"], 1)
            self.assertTrue((self.folder / "partial/plans/000000.json").exists())
            self.assertTrue((self.folder / "partial/item-000000").is_dir())
            self.assertEqual(report["items"][1]["visual_review"], "pending")

    def test_cell_map_preserves_raw_and_reports_empty_overlap_and_cut(self):
        with pdf.PDFSnapshot(self.path) as source:
            page = source.page_index(1)
            box = first_line_box(page)
            char = next(c for c in page["characters"] if c["bbox"])
            x0, y0, x1, y1 = char["bbox"]
            cells = [{"cell_id": "label", "physical_page": 1, "bbox": box, "expected_raw": "Repeat quote (12.0%)"},
                     {"cell_id": "duplicate-box", "physical_page": 1, "bbox": box},
                     {"cell_id": "empty", "physical_page": 3, "bbox": [10, 10, 100, 100]},
                     {"cell_id": "cut", "physical_page": 1, "bbox": [(x0 + x1) / 2, y0 - 1, x1, y1 + 1]}]
            result = pdf.read_cells(source, {"source_sha256": self.digest, "cells": cells})
            label, _, empty, cut = result["cells"]
            self.assertEqual(label["raw_text"], "Repeat quote (12.0%)")
            self.assertTrue(label["expected_raw_equal"])
            self.assertIn("overlapping_cell_boxes", label["diagnostics"])
            self.assertEqual(empty["raw_text"], "")
            self.assertIn("empty_native_text", empty["diagnostics"])
            self.assertIn("cut_character_boundary", cut["diagnostics"])
            self.assertTrue(cut["partially_intersected_characters"])
            self.assertEqual(result["financial_interpretation"], "not_performed")

    def test_cell_map_rejects_wrong_hash_bounds_and_duplicate_id(self):
        with pdf.PDFSnapshot(self.path) as source:
            cell = {"cell_id": "one", "physical_page": 1, "bbox": first_line_box(source.page_index(1))}
            maps = [{"source_sha256": "0" * 64, "cells": [cell]},
                    {"source_sha256": self.digest, "cells": [cell, cell]},
                    {"source_sha256": self.digest, "cells": [{**cell, "bbox": [0, 0, 301, 200]}]},
                    {"source_sha256": self.digest, "cells": [{**cell, "physical_page": True}]}]
            for mapping in maps:
                with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                    pdf.read_cells(source, mapping)

    def test_cli_index_locate_cells_and_render(self):
        with pdf.PDFSnapshot(self.path) as source:
            plan = self.plan(source, 2)
            mapping = {"source_sha256": self.digest, "cells": [
                {"cell_id": "x", "physical_page": 2, "bbox": first_line_box(source.page_index(2))}]}
        plan_path, map_path = self.folder / "plan.json", self.folder / "map.json"
        plan_path.write_text(json.dumps(plan))
        map_path.write_text(json.dumps(mapping))
        cases = [("index", ["--pages", "1,2-3"], "index.json"),
                 ("locate", ["--quote", "Repeat quote"], "quotes.json"),
                 ("cells", ["--map", str(map_path)], "cells.json"),
                 ("render", ["--plan", str(plan_path)], "cli-render")]
        for command, arguments, name in cases:
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                status = pdf.main([command, "--input", str(self.path), "--output", str(self.folder / name), *arguments])
            self.assertEqual(status, 0, command)
        self.assertEqual(json.loads((self.folder / "quotes.json").read_text())["status"], "ambiguous")
        manifest = json.loads((self.folder / "cli-render/manifest.json").read_text())
        self.assertEqual(manifest["plan_input"]["sha256"], sha256_bytes(plan_path.read_bytes()))

    def test_cli_refuses_existing_input_and_formal_output(self):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            status = pdf.main(["index", "--input", str(self.path), "--output", str(self.path)])
        self.assertEqual(status, 2)
        self.assertEqual(self.path.read_bytes(), self.content)
        for name in ("data", "1财报"):
            with self.assertRaises(ValueError):
                pdf._output(pdf.PROJECT / name / "unwritten-trial-test.json")


if __name__ == "__main__":
    unittest.main()
