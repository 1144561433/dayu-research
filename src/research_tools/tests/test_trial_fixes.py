"""Small synthetic regressions distilled from the four-company trial failures."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.research_tools.tests.pdf_fixtures import actual, make_pdf, show

from src.research_tools import documents, invocations, pdf
from src.research_tools.artifacts import read_bytes_checked, sha256_bytes
from src.research_tools.tests.test_pdf import first_line_box, make_fixture


class TrialFixes(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        make_fixture(self.source)

    def tearDown(self):
        self.temp.cleanup()

    def call(self, args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pdf.main(args)
        return code, out.getvalue(), err.getvalue()

    def make_actualtext(self):
        make_pdf(self.source, content=b'/Span << /ActualText ' + actual('Wrong text') +
                 b' >> BDC\n' + show('Visible 123', 40, 150) + b'EMC')

    def test_actualtext_mode_changes_text_and_binds_positions_without_global_fallback(self):
        self.make_actualtext()
        original = self.source.read_bytes()
        with pdf.PDFSnapshot(self.source) as default, pdf.PDFSnapshot(self.source, text_mode="ignore_actualtext") as alternate:
            self.assertEqual(default.page_index(1)["text"].strip(), "Wrong text")
            self.assertEqual(alternate.page_index(1)["text"].strip(), "Visible 123")
            self.assertNotEqual(default.text_identity, alternate.text_identity)
            comparison = pdf.compare_text_modes(default, [1])
            self.assertFalse(comparison["pages"][0]["equal"])
            self.assertEqual(default.page_index(1)["text"].strip(), "Wrong text")
            mapping = {"source_sha256": alternate.identity["sha256"], "text_identity": default.text_identity,
                       "cells": [{"cell_id": "a", "physical_page": 1, "bbox": first_line_box(alternate.page_index(1))}]}
            with self.assertRaisesRegex(ValueError, "text_identity"):
                pdf.read_cells(alternate, mapping)
            mapping.pop("text_identity")
            with self.assertRaisesRegex(ValueError, "text_identity"):
                pdf.read_cells(alternate, mapping)
            mapping["text_identity"] = alternate.text_identity
            self.assertEqual(pdf.read_cells(alternate, mapping)["cells"][0]["raw_text"], "Visible 123")
        self.assertEqual(self.source.read_bytes(), original)

    def test_compare_cli_and_parser_version_mismatch(self):
        self.make_actualtext()
        output = self.root / "comparison.json"
        self.assertEqual(self.call(["compare", "--input", str(self.source), "--pages", "1", "--output", str(output)])[0], 0)
        self.assertFalse(json.loads(output.read_text())["pages"][0]["equal"])
        with pdf.PDFSnapshot(self.source) as source:
            identity = source.text_identity
            identity["parser"]["version"] = "old"
            with self.assertRaisesRegex(ValueError, "text_identity"):
                source.check_text_identity({"text_identity": identity})

    def test_malformed_actualtext_has_clear_error_without_global_fallback(self):
        make_pdf(self.source, content=b'/Span << /ActualText 123 >> BDC\n' + show('Visible') + b'EMC')
        for mode, expected in (("default", 2), ("ignore_actualtext", 0)):
            output = self.root / f"{mode}.json"
            code, _, error = self.call(["index", "--input", str(self.source), "--text-mode", mode,
                                       "--output", str(output)])
            self.assertEqual(code, expected)
            if expected:
                self.assertIn("ActualText must be a PDF text string", error)
                self.assertFalse(output.exists())

    def test_crop_plan_includes_explicit_context_and_does_not_silently_expand_existing_crop(self):
        with pdf.PDFSnapshot(self.source) as source:
            regions = {"source_sha256": source.identity["sha256"], "issue_id": "trial", "physical_page": 1,
                       "marks": [{"role": "amount", "bbox": [40, 100, 80, 120]}],
                       "context": [{"role": "unit_and_period", "bbox": [10, 20, 200, 40]}]}
            before = json.dumps(regions)
            plan = pdf.prepare_render_plan(source, regions, padding=6)
            self.assertEqual(plan["crop"], [4, 14, 206, 126])
            self.assertEqual(json.dumps(regions), before)
            result = pdf.render_evidence(source, plan, self.root / "image")
            self.assertEqual(result["context"], regions["context"])
            self.assertEqual(result["visual_review"], "pending")
            with self.assertRaises(ValueError):
                pdf.validate_render_plan(source, {**plan, "crop": [30, 90, 90, 130]})
            with self.assertRaises(ValueError):
                pdf.prepare_render_plan(source, plan)
            with self.assertRaises(ValueError):
                pdf.prepare_render_plan(source, {**regions, "marks": []})

    def test_plan_cli_and_alternate_mode_plan_binding(self):
        with pdf.PDFSnapshot(self.source, text_mode="ignore_actualtext") as source:
            spec = {"source_sha256": source.identity["sha256"], "text_identity": source.text_identity,
                    "issue_id": "plan", "physical_page": 1,
                    "marks": [{"role": "literal", "bbox": first_line_box(source.page_index(1))}]}
        path = self.root / "regions.json"; path.write_text(json.dumps(spec))
        output = self.root / "plan.json"
        args = ["plan", "--input", str(self.source), "--plan", str(path), "--text-mode", "ignore_actualtext", "--output", str(output)]
        self.assertEqual(self.call(args)[0], 0)
        with pdf.PDFSnapshot(self.source) as source:
            with self.assertRaisesRegex(ValueError, "text_identity"):
                pdf.render_evidence(source, json.loads(output.read_text()), self.root / "bad")
        self.assertFalse((self.root / "bad").exists())

    def test_expected_raw_classification_keeps_exact_mismatch_and_cut(self):
        with pdf.PDFSnapshot(self.source) as source:
            page = source.page_index(1); box = first_line_box(page)
            def read(expected, bbox=box):
                return pdf.read_cells(source, {"source_sha256": source.identity["sha256"], "cells": [
                    {"cell_id": "a", "physical_page": 1, "bbox": bbox, "expected_raw": expected}]})["cells"][0]
            row = read("Repeat quote (12.0%) ")
            self.assertEqual(row["expected_raw_difference"], "whitespace_only")
            self.assertFalse(row["expected_raw_equal"])
            self.assertIn("expected_raw_mismatch", row["diagnostics"])
            self.assertEqual(read("Repeat quote (-12.0%)")["expected_raw_difference"], "characters")
            char = next(c for c in page["characters"] if c["bbox"])
            x0, y0, x1, y1 = char["bbox"]
            row = read("", [(x0+x1)/2, y0-1, x1, y1+1])
            self.assertTrue(row["expected_raw_equal"])
            self.assertIn("cut_character_boundary", row["diagnostics"])

    def test_receipt_preserves_success_failure_and_partial_outputs(self):
        output = self.root / "index.json"; receipt = self.root / "index.receipt.json"
        args = ["index", "--input", str(self.source), "--pages", "1", "--output", str(output), "--receipt", str(receipt)]
        code, out, err = self.call(args); r = json.loads(receipt.read_text())
        self.assertEqual(code, 0); self.assertEqual(r["stdout"], out); self.assertEqual(r["stderr"], err)
        self.assertEqual(r["artifact_state"], "complete")
        self.assertEqual(r["inputs"][0]["sha256"], sha256_bytes(self.source.read_bytes()))
        with pdf.PDFSnapshot(self.source) as source:
            plan = pdf.prepare_render_plan(source, {"source_sha256": source.identity["sha256"],
                "issue_id": "partial", "physical_page": 1, "marks": [{"role": "text", "bbox": first_line_box(source.page_index(1))}]})
        plan_path = self.root / "p.json"; plan_path.write_text(json.dumps(plan))
        partial = self.root / "partial"; receipt2 = self.root / "partial.receipt.json"
        original_write = pdf.write_bytes_new
        def fail_second(path, content):
            if Path(path).name == "marked.png":
                raise OSError("simulated disk failure")
            return original_write(path, content)
        with patch.object(pdf, "write_bytes_new", side_effect=fail_second):
            code, _, err = self.call(["render", "--input", str(self.source), "--plan", str(plan_path),
                                     "--output", str(partial), "--receipt", str(receipt2)])
        r = json.loads(receipt2.read_text()); self.assertEqual(code, 2)
        self.assertEqual(r["artifact_state"], "partial"); self.assertIn("simulated disk failure", r["stderr"])
        self.assertTrue((partial / "original.png").exists()); self.assertFalse((partial / "manifest.json").exists())

    def test_invalid_plan_and_parse_error_receive_failure_receipts(self):
        bad = self.root / "bad.json"; bad.write_text('{}'); output = self.root / "absent"
        receipt = self.root / "bad.receipt.json"
        self.assertEqual(self.call(["render", "--input", str(self.source), "--plan", str(bad),
                                   "--output", str(output), "--receipt", str(receipt)])[0], 2)
        r = json.loads(receipt.read_text()); self.assertEqual(r["artifact_state"], "not_generated")
        self.assertFalse(output.exists()); self.assertTrue(r["stderr"])
        parse_receipt = self.root / "parse.json"
        self.assertEqual(self.call(["index", "--receipt", str(parse_receipt)])[0], 2)
        self.assertEqual(json.loads(parse_receipt.read_text())["exit_code"], 2)

    def test_receipt_does_not_claim_another_writers_file(self):
        original = pdf.write_json_new
        def race(path, data):
            original(path, {'origin':'other'})
            return original(path, data)
        output, receipt = self.root/'file.json', self.root/'receipt.json'
        with patch.object(pdf, 'write_json_new', race):
            code, _, _ = self.call(['index','--input',str(self.source),'--output',str(output),
                                    '--receipt',str(receipt)])
        self.assertEqual(code, 2)
        report = json.loads(receipt.read_text())
        self.assertEqual(report['artifact_state'], 'not_generated')
        self.assertEqual(report['outputs'][0]['state'], 'unattributed')
        self.assertEqual(json.loads(output.read_text()), {'origin':'other'})

    def test_receipt_no_clobber_alias_and_existing_artifact(self):
        receipt = self.root / "old.json";receipt.write_text('history')
        output = self.root / "new.json"
        with patch.object(pdf, "PDFSnapshot", side_effect=AssertionError("must not run")):
            self.assertEqual(self.call(["index", "--input", str(self.source), "--output", str(output), "--receipt", str(receipt)])[0], 2)
        self.assertEqual(receipt.read_text(), 'history');self.assertFalse(output.exists())
        alias = self.root / "alias.json"
        self.assertEqual(self.call(["index", "--input", str(self.source), "--output", str(alias), "--receipt", str(alias)])[0], 2)
        self.assertFalse(alias.exists())
        fresh = self.root / "fresh.json"
        self.assertEqual(self.call(["index", "--input", str(self.source), "--output", str(receipt), "--receipt", str(fresh)])[0], 2)
        self.assertEqual(json.loads(fresh.read_text())["outputs"][0]["state"], "preexisting_not_attributed")

    def test_receipt_path_conflicts_are_rejected_before_reading_or_writing(self):
        output = self.root / "new.json"
        missing = self.root / "missing.pdf"
        plan = self.root / "missing-plan.json"
        render = self.root / "render"
        link = self.root / "alias-dir"; link.symlink_to(self.root, target_is_directory=True)
        cases = [
            ["index", "--input", str(missing), "--receipt", str(missing)],
            ["index", "--input", str(missing), "--output", str(output), "--receipt", str(missing)],
            ["render", "--input", str(self.source), "--plan", str(plan), "--output", str(render), "--receipt", str(plan)],
            ["render", "--input", str(self.source), "--plan", str(plan), "--output", str(render), "--receipt", str(render)],
            ["index", "--input", str(self.source), "--output", str(output), "--receipt", str(link / output.name)],
            ["index", "--input", str(missing / "child"), "--output", str(output), "--receipt", str(missing)],
        ]
        with patch.object(pdf, "PDFSnapshot", side_effect=AssertionError("must not run")):
            for args in cases:
                with self.subTest(args=args):
                    code, _, error = self.call(args)
                    self.assertEqual(code, 2)
                    self.assertIn("separate from declared", error)
                    for path in (output, missing, plan, render):
                        self.assertFalse(path.exists())

    def test_failure_receipts_capture_bytes_before_parse_or_hash_failure(self):
        invalid = self.root / "invalid.json"; invalid.write_text('{')
        self.source.write_bytes(b"%PDF-invalid")
        cases = [
            ("broken-pdf", ["index"], self.source),
            ("broken-json", ["render", "--plan", str(invalid)], invalid),
            ("hash", ["index", "--expected-sha256", "0" * 64], self.source),
            ("unreadable", ["index"], None),
        ]
        for name, args, read_path in cases:
            with self.subTest(name=name):
                receipt = self.root / f"{name}.receipt.json"
                source = self.source if name != "unreadable" else self.root / "absent.pdf"
                code, _, _ = self.call(args + ["--input", str(source), "--output", str(self.root / name),
                                              "--receipt", str(receipt)])
                self.assertEqual(code, 2)
                result = json.loads(receipt.read_text())
                expected = [] if read_path is None else [{"path": str(read_path.resolve()),
                    "sha256": sha256_bytes(read_path.read_bytes()), "bytes": read_path.stat().st_size}]
                self.assertEqual(result["inputs"], expected)

    def test_receipt_path_preflight_does_not_depend_on_argument_error_order(self):
        missing = self.root / "missing.pdf"
        output = self.root / "out.json"
        for early in (["--pages", "invalid"], ["--text-mode", "bogus"], ["--help"]):
            for input_args in (["--input", str(missing)], [f"--input={missing}"], ["--inp", str(missing)]):
                with self.subTest(early=early, input_args=input_args):
                    code, _, error = self.call(["index", *early, *input_args, "--output", str(output),
                                               "--receipt", str(missing)])
                    self.assertEqual(code, 2)
                    self.assertIn("separate from declared", error)
                    self.assertFalse(missing.exists())
        for command, option in (("render", "--plan"), ("cells", "--map"), ("index", "--output")):
            args = [command, "--help", "--input", str(self.source), f"{option}={missing}", "--receipt", str(missing)]
            self.assertEqual(self.call(args)[0], 2)
            self.assertFalse(missing.exists())
        # --p abbreviates pages for index, but is ambiguous for plan (padding/plan).
        numeric_receipt = self.root / "pages-receipt.json"
        self.assertEqual(self.call(["index", "--p", "1", "--input", str(self.source), "--output", str(output),
                                   "--receipt", str(numeric_receipt)])[0], 0)
        ambiguous = self.root / "ambiguous.json"
        self.assertEqual(self.call(["plan", "--p", "1", "--receipt", str(ambiguous)])[0], 2)
        self.assertIn("ambiguous option", json.loads(ambiguous.read_text())["stderr"])
        # After -- the spelling is positional text, not a declared input option.
        positional = self.root / "positional.json"
        self.assertEqual(self.call(["index", "--", "--input", str(positional), "--receipt", str(positional)])[0], 2)
        self.assertEqual(json.loads(positional.read_text())["inputs"], [])

    def test_receipt_uses_failed_snapshot_and_observer_does_not_leak(self):
        original = self.source.read_bytes()
        receipt = self.root / "parse.receipt.json"
        def mutate_then_fail(*args, **kwargs):
            self.source.write_bytes(b"replacement after snapshot")
            raise ValueError("simulated parser failure")
        with patch.object(pdf.pdf_backend, "PDFDocument", side_effect=mutate_then_fail):
            self.assertEqual(self.call(["index", "--input", str(self.source), "--output", str(self.root / "index.json"),
                                       "--receipt", str(receipt)])[0], 2)
        self.assertEqual(json.loads(receipt.read_text())["inputs"][0]["sha256"], sha256_bytes(original))
        observed = []
        def entry(args, record):
            observed.append(record.inputs)
            read_bytes_checked(self.source)
            raise ValueError("failed invocation")
        with redirect_stderr(StringIO()):
            for index in range(2):
                self.assertEqual(invocations.run_cli(entry, ["--receipt", str(self.root / f"scope{index}.json")],
                                                    code_paths=[]), 2)
                read_bytes_checked(receipt)
        self.assertEqual([len(rows) for rows in observed], [1, 1])
        self.assertIsNot(observed[0], observed[1])

    def test_current_image_review_binding_rejects_missing_pending_and_changed_images(self):
        image = self.root / "current.png";image.write_bytes(b'current-image')
        draft = self.root / "draft.md"; draft.write_text('![evidence](current.png)\n![same](current.png)')
        row = {"path": "current.png", "sha256": sha256_bytes(image.read_bytes()), "status": "reviewed",
               "reviewer": "fixture reviewer", "reviewed_at": "2026-11-05T12:00:00+08:00"}
        def check(rows): return documents.check_markdown(draft.read_text(), document_path=draft, image_reviews=rows)
        self.assertEqual(check([row])["issues"], [])
        self.assertEqual(len(check([row])["image_review_bindings"]["images"]), 1)
        self.assertEqual(check([])["issues"][0]["code"], "image_review_missing")
        self.assertEqual(check([{**row, "status": "pending"}])["issues"][0]["code"], "image_review_pending")
        image.write_bytes(b'new version')
        self.assertEqual(check([row])["issues"][0]["code"], "image_review_hash_mismatch")
        with self.assertRaises(ValueError): check([row, row])
        with self.assertRaises(ValueError): check([{**row, "reviewer": ""}])

    def test_image_review_cli_records_actual_review_input_and_remote_limit(self):
        image = self.root / "current.png";image.write_bytes(b'current')
        draft = self.root / "draft.md";draft.write_text('![x](current.png)\n![remote](https://example.com/a.png)')
        records = self.root / "reviews.json";records.write_text(json.dumps([{
            "path": "current.png", "sha256": sha256_bytes(image.read_bytes()), "status": "reviewed",
            "reviewer": "reviewer", "reviewed_at": "2026-11-05"}]))
        output = self.root / "review.json"
        self.assertEqual(documents.main(["markdown", str(draft), "--image-reviews", str(records), "--report", str(output)]), 1)
        result=json.loads(output.read_text())
        self.assertEqual(result["issues"][0]["code"], "image_identity_not_checked")
        self.assertEqual(result["input_identities"][1]["sha256"], sha256_bytes(records.read_bytes()))

    def test_explicit_null_image_reviews_is_invalid_but_empty_list_checks_images(self):
        image = self.root / "image.png"; image.write_bytes(b"current")
        draft = self.root / "draft.md"; draft.write_text('![evidence](image.png)')
        records = self.root / "reviews.json"; records.write_text("null")
        output = self.root / "review.json"
        args = ["markdown", str(draft), "--image-reviews", str(records), "--report", str(output)]
        error = StringIO()
        with redirect_stderr(error):
            self.assertEqual(documents.main(args), 2)
        self.assertIn("JSON list", error.getvalue())
        self.assertFalse(output.exists())
        records.write_text("[]")
        self.assertEqual(documents.main(args), 1)
        self.assertEqual(json.loads(output.read_text())["issues"][0]["code"], "image_review_missing")


if __name__ == "__main__":
    unittest.main()
