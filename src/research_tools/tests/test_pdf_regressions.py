"""Additional synthetic failure/geometry cases prepared after baseline implementation."""
import hashlib
from io import BytesIO
from pathlib import Path
import tempfile
import unittest

from PIL import Image
from src.research_tools.tests.pdf_fixtures import make_pdf
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.lib.utils import ImageReader

from src.research_tools.pdf import PDFSnapshot, locate_quote, read_cells, render_evidence


class AdditionalPDFTests(unittest.TestCase):
    def test_chinese_ascii_minus_cropbox_and_four_rotations(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            rendered_hashes = []
            for rotation in (0, 90, 180, 270):
                path = folder / f"source_{rotation}.pdf"
                pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
                make_pdf(path, pages=[[(110,100,'现金','STSong-Light'), (110,125,'-25.00')]],
                         size=(420,300), crop=(50,50,350,250), rotation=rotation)
                original_hash = hashlib.sha256(path.read_bytes()).hexdigest()
                with PDFSnapshot(path) as source:
                    index = source.index([1])
                    self.assertEqual(index["pages"][0]["bounds"], [0, 0, 300, 200])
                    self.assertEqual(locate_quote(index, "现金")["status"], "found")
                    self.assertEqual(locate_quote(index, "-25.00")["status"], "found")
                    self.assertEqual(locate_quote(index, "−25.00", mode="whitespace")["status"], "not_found")
                    cell = read_cells(source, {"source_sha256": original_hash, "cells": [
                        {"cell_id": "amount", "physical_page": 1, "bbox": [50, 55, 160, 90],
                         "expected_raw": "-25.00"}]})["cells"][0]
                    self.assertEqual(cell["raw_text"], "-25.00")
                    self.assertEqual(cell["diagnostics"], [])
                    evidence = render_evidence(source, {"source_sha256": original_hash,
                        "issue_id": "synthetic-cropbox", "physical_page": 1, "crop": [40, 30, 170, 100],
                        "marks": [{"role": "literal", "bbox": [50, 55, 160, 90]}]}, folder / f"render_{rotation}")
                    self.assertEqual(evidence["original_rotation"], rotation)
                    self.assertEqual(evidence["visual_review"], "pending")
                    rendered_hashes.append(evidence["marked_image"]["sha256"])
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), original_hash)
            self.assertEqual(len(set(rendered_hashes)), 1)

    def test_image_only_page_is_unread_native_text_not_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image_only.pdf"
            stream = BytesIO()
            Image.new("RGB", (40, 20), color="black").save(stream, format="PNG")
            make_pdf(path, size=(100,100), draw=lambda c: c.drawImage(
                ImageReader(BytesIO(stream.getvalue())), 10, 20, width=80, height=70))
            with PDFSnapshot(path) as source:
                index = source.index([1])
                self.assertEqual(index["pages"][0]["native_text_status"], "no_native_text")
                found = locate_quote(index, "0")
                self.assertEqual(found["status"], "not_found")
                self.assertEqual(found["pages_without_native_text"], [1])
                result = read_cells(source, {"source_sha256": source.identity["sha256"], "cells": [
                    {"cell_id": "image_cell", "physical_page": 1, "bbox": [10, 10, 90, 80]}]})
                self.assertEqual(result["cells"][0]["raw_text"], "")
                self.assertIn("empty_native_text", result["cells"][0]["diagnostics"])
                self.assertEqual(result["ocr"], "not_performed")

    def test_password_protected_and_fake_pdf_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            encrypted = Path(directory) / "encrypted.pdf"
            make_pdf(encrypted, password='synthetic-reader')
            with self.assertRaisesRegex(ValueError, "Password-protected"):
                PDFSnapshot(encrypted)
            fake = Path(directory) / "fake.pdf"
            fake.write_bytes(b"%PDF-this is not a parseable document")
            with self.assertRaisesRegex(ValueError, "PDF parse failed"):
                PDFSnapshot(fake)


if __name__ == "__main__":
    unittest.main()
