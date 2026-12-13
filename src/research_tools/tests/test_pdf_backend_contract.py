"""Migration acceptance tests, independent of any PDF extraction backend."""

from pathlib import Path
import tempfile
import unittest
from PIL import Image

from src.research_tools import pdf, source_files
from src.research_tools.tests.pdf_fixtures import actual, make_pdf, show


class PDFBackendContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "synthetic.pdf"

    def test_actualtext_named_nested_empty_unicode_and_restored_scope(self):
        content = (
            b"/Span /Replacement BDC\n"
            + show("AB")
            + b"/Span << /ActualText "
            + actual("inner")
            + b" >> BDC\n"
            + show("CD", 60)
            + b"EMC EMC\n"
            + show("Tail", 100)
            + b"/Span << /ActualText <> >> BDC\n"
            + show("Hidden", 30, 100)
            + b"EMC\n"
        )
        make_pdf(self.path, content=content, properties={"Replacement": "现金 (−12%)"})
        with pdf.PDFSnapshot(self.path) as source:
            default = source.page_index(1)
            visible = source.page_index(1, text_mode="ignore_actualtext")
            self.assertIn("现金 (−12%)", default["text"])
            self.assertIn("Tail", default["text"])
            self.assertNotIn("inner", default["text"])
            self.assertNotIn("Hidden", default["text"])
            self.assertIn("Hidden", visible["text"])
            self.assertIn("AB", visible["text"])
            chars = [c for c in default["characters"] if c.get("geometry") == "actualtext_span"]
            self.assertEqual("".join(c["char"] for c in chars), "现金 (−12%)")
            self.assertEqual(len({tuple(c["bbox"]) for c in chars}), 1)
            box = chars[0]["bbox"]
            # A replacement has only a span bbox; no invented per-character positions.
            self.assertLessEqual(box[0], 30)
            self.assertGreater(box[2], 70)

    def test_rotations_offset_boxes_fractional_crop_and_pixel_alignment(self):
        hashes = []
        for rotation in (0, 90, 180, 270):
            make_pdf(
                self.path,
                content=show("Amount -25.00", 110, 150),
                size=(420, 300),
                media=(20, 30, 440, 330),
                crop=(50, 60, 350, 260),
                rotation=rotation,
            )
            raw = self.path.read_bytes()
            with pdf.PDFSnapshot(self.path) as source:
                page = source.page_index(1)
                self.assertEqual(page["bounds"], [0, 0, 300, 200])
                self.assertEqual(page["original_rotation"], rotation)
                quote = pdf.locate_quote(source.index([1]), "Amount -25.00")
                self.assertEqual(quote["status"], "found")
                box = quote["matches"][0]["line_bboxes"][0]["bbox"]
                self.assertAlmostEqual(box[0], 60, places=3)
                self.assertLess(box[1], 110)
                self.assertGreater(box[3], 110)
                plan = {
                    "source_sha256": source.identity["sha256"],
                    "text_identity": source.text_identity,
                    "issue_id": "rotation",
                    "physical_page": 1,
                    "scale": 1.5,
                    "crop": [40.25, 80.25, 200.25, 140.25],
                    "marks": [{"role": "literal", "bbox": box}],
                }
                result = pdf.render_evidence(source, plan, self.root / f"rotation-{rotation}")
                self.assertEqual(result["marked_image"]["size"], [241, 91])
                self.assertEqual(result["marked_image"]["pixel_origin"], [60, 120])
                with Image.open(result["original_image"]["path"]) as image:
                    self.assertEqual(image.size, (450, 300))
                    self.assertLess(image.crop((85, 140, 225, 180)).convert("L").getextrema()[0], 128)
                hashes.append(result["marked_image"]["sha256"])
            self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(len(set(hashes)), 1)

    def test_recovery_is_diagnostic_and_source_check_rejects_it(self):
        make_pdf(self.path, pages=[[(30, 60, "Synthetic")]])
        raw = self.path.read_bytes()
        start = raw.rfind(b"startxref\n") + len(b"startxref\n")
        end = raw.index(b"\n", start)
        self.path.write_bytes(raw[:start] + b"0" + raw[end:])
        before = self.path.read_bytes()
        with pdf.PDFSnapshot(self.path) as source:
            index = source.index()
            self.assertTrue(index["parser_diagnostics"]["xref_reconstructed"])
            self.assertIn("Synthetic", index["pages"][0]["text"])
        checked = source_files.inspect_format(self.path, "pdf")
        self.assertEqual(checked["status"], "failed")
        self.assertTrue(checked["details"]["parser_repaired"])
        self.assertTrue(checked["details"]["parser_diagnostics"]["xref_reconstructed"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_truncated_fake_and_encrypted_fail_with_actionable_errors(self):
        make_pdf(self.path, pages=[[(30, 60, "Synthetic")]])
        raw = self.path.read_bytes()
        for content in (raw[:-70], b"%PDF-not a document"):
            self.path.write_bytes(content)
            with self.assertRaisesRegex(ValueError, "PDF.*(parse|invalid|truncated|damaged)"):
                pdf.PDFSnapshot(self.path)
            self.assertEqual(source_files.inspect_format(self.path, "pdf")["status"], "failed")
        make_pdf(self.path, password="synthetic-only")
        with self.assertRaisesRegex(ValueError, "Password-protected"):
            pdf.PDFSnapshot(self.path)

    def test_explicit_legacy_engine_identity_rejected(self):
        make_pdf(self.path, pages=[[(30, 60, "Synthetic")]])
        with pdf.PDFSnapshot(self.path) as source:
            self.assertEqual(source.parser_identity()["name"], "pdfplumber")
            self.assertIn("pdfminer.six", source.parser_identity()["dependencies"])
            with self.assertRaisesRegex(ValueError, "text_identity"):
                source.check_text_identity(
                    {
                        "text_identity": {
                            "source_sha256": source.identity["sha256"],
                            "parser": {
                                "name": "legacy-engine",
                                "version": "1.28.2",
                                "text_mode": "default",
                                "flags": 199,
                            },
                        }
                    }
                )

    def test_layout_space_survives_cell_read_and_is_identified_as_inferred(self):
        make_pdf(self.path, content=show("Cash", 30, 140) + show("25.00", 80, 140))
        with pdf.PDFSnapshot(self.path) as source:
            indexed = source.page_index(1)
            self.assertEqual(indexed["text"].strip(), "Cash 25.00")
            result = pdf.read_cells(
                source,
                {
                    "source_sha256": source.identity["sha256"],
                    "cells": [{"cell_id": "spaced", "physical_page": 1, "bbox": [20, 40, 130, 80]}],
                },
            )
            cell = result["cells"][0]
            self.assertEqual(cell["raw_text"], "Cash 25.00")
            self.assertTrue(any(c.get("synthetic_layout_whitespace") for c in cell["characters"]))

            for box, expected in (([20, 40, 70, 80], "Cash"), ([70, 40, 130, 80], "25.00")):
                cell = pdf.read_cells(
                    source,
                    {
                        "source_sha256": source.identity["sha256"],
                        "cells": [{"cell_id": "part", "physical_page": 1, "bbox": box}],
                    },
                )["cells"][0]
                self.assertEqual(cell["raw_text"], expected)

    def test_actualtext_literal_blank_line(self):
        make_pdf(self.path,content=b"/Span << /ActualText "+actual("1\n\n2")+b" >> BDC\n"+show("123")+b"EMC")
        with pdf.PDFSnapshot(self.path) as source:
            page=source.page_index(1)
            self.assertIn("1\n\n2",page["text"])
            self.assertTrue(page["characters"][1]["bbox"])
            self.assertNotIn("synthetic_line_separator",page["characters"][1])

    def test_actualtext_whole_span_is_excluded_when_cell_cuts_it(self):
        make_pdf(
            self.path,
            content=b"/Span << /ActualText "
            + actual("Replacement")
            + b" >> BDC\n"
            + show("Visible 123")
            + b"EMC",
        )
        with pdf.PDFSnapshot(self.path) as source:
            page = source.page_index(1)
            box = next(c["bbox"] for c in page["characters"] if c["bbox"])
            clipped = [box[0], box[1], (box[0] + box[2]) / 2, box[3]]
            cell = pdf.read_cells(
                source,
                {
                    "source_sha256": source.identity["sha256"],
                    "cells": [{"cell_id": "cut", "physical_page": 1, "bbox": clipped}],
                },
            )["cells"][0]
            self.assertEqual(cell["raw_text"], "")
            self.assertIn("cut_character_boundary", cell["diagnostics"])
            self.assertEqual(len(cell["partially_intersected_characters"]), len("Replacement"))

    def test_no_geometry_and_unbalanced_actualtext_fail_without_silent_fallback(self):
        for content, message in (
            (b"/Span << /ActualText " + actual("Only semantics") + b" >> BDC EMC", "no text glyph geometry"),
            (
                b"/Span << /ActualText " + actual("Unclosed") + b" >> BDC\n" + show("Visible"),
                "Unclosed marked-content",
            ),
        ):
            make_pdf(self.path, content=content)
            with pdf.PDFSnapshot(self.path) as source:
                with self.assertRaisesRegex(ValueError, message):
                    source.index()
                self.assertIn("pdfplumber", source.parser_identity()["name"])

    def test_recovery_diagnostic_survives_search_cells_compare_and_source_index(self):
        from src.research_tools import source_index

        make_pdf(self.path, pages=[[(30, 60, "Synthetic")]])
        raw = self.path.read_bytes()
        start = raw.rfind(b"startxref\n")
        self.path.write_bytes(raw[:start] + b"%%EOF\n")
        with pdf.PDFSnapshot(self.path) as source:
            found = pdf.locate_quote(source.index(), "Synthetic")
            cells = pdf.read_cells(
                source,
                {
                    "source_sha256": source.identity["sha256"],
                    "cells": [{"cell_id": "whole", "physical_page": 1, "bbox": [0, 0, 300, 200]}],
                },
            )
            compare = pdf.compare_text_modes(source, [1])
            for result in (found, cells, compare):
                self.assertTrue(result["parser_diagnostics"]["xref_reconstructed"])
        indexed = source_index.build_index(self.path, source_format="pdf")
        self.assertTrue(indexed["scope"]["parser_diagnostics"]["xref_reconstructed"])
        self.assertTrue(indexed["diagnostics_summary"]["pdf_parser_diagnostics"]["xref_reconstructed"])

    def test_nondefault_userunit_is_rejected_before_coordinates_or_render(self):
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import NameObject, NumberObject

        make_pdf(self.path, pages=[[(30, 60, "Synthetic")]])
        writer = PdfWriter(clone_from=PdfReader(self.path))
        writer.pages[0][NameObject("/UserUnit")] = NumberObject(2)
        writer.write(self.path)
        with pdf.PDFSnapshot(self.path) as source:
            with self.assertRaisesRegex(ValueError, "UserUnit"):
                source.index()

    def test_pdf2_utf8_and_invalid_unicode_never_silently_drop_digits(self):
        encoded = "−12".encode("utf-8-sig").hex().encode()
        for data in (encoded, b"feff003100"):
            make_pdf(self.path, content=b"/Span << /ActualText <" + data + b"> >> BDC " + show("12") + b"EMC")
            with pdf.PDFSnapshot(self.path) as source:
                if data == encoded:
                    self.assertEqual(source.page_index(1)["text"].strip(), "−12")
                else:
                    with self.assertRaisesRegex(ValueError, "ActualText"):
                        source.page_index(1)
                self.assertEqual(source.page_index(1, text_mode="ignore_actualtext")["text"].strip(), "12")

    def test_missing_named_property_does_not_block_explicit_glyph_mode(self):
        make_pdf(self.path, content=b"/Span /Missing BDC " + show("Visible") + b"EMC")
        with pdf.PDFSnapshot(self.path) as source:
            with self.assertRaisesRegex(ValueError, "Unresolved"):
                source.page_index(1)
            self.assertEqual(source.page_index(1, text_mode="ignore_actualtext")["text"].strip(), "Visible")

    def test_missing_eof_with_intact_xref_is_not_a_clean_source(self):
        make_pdf(self.path, pages=[[(30, 60, "Synthetic")]])
        normal = source_files.inspect_format(self.path, "pdf")
        self.assertEqual(normal["status"], "passed")
        self.assertFalse(normal["details"]["parser_repaired"])
        self.path.write_bytes(self.path.read_bytes().rsplit(b"%%EOF", 1)[0])
        checked = source_files.inspect_format(self.path, "pdf")
        self.assertEqual(checked["status"], "failed")
        self.assertIn("EOF", checked["error"])
        from src.research_tools.documents import check_markdown

        result = check_markdown("[page](synthetic.pdf#page=1)", document_path=self.root / "doc.md")
        self.assertTrue(result["links"][0]["parser_diagnostics"]["missing_eof"])
