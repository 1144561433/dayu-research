"""Synthetic protocol substeps through real CLIs; no live sources or company run.

The assertions concern mechanical outputs only. Financial review, translation
meaning, source authority and user approval are deliberately outside this test.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from src.research_tools.tests.pdf_fixtures import make_pdf


ROOT = Path(__file__).resolve().parents[3]


class CLIWalkthrough(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)

    def save(self, name, value):
        path = self.work / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path

    def cli(self, module, *args, expected=0):
        command = [sys.executable, "-m", f"src.research_tools.{module}", *map(str, args)]
        result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, expected, f"{command}\n{result.stdout}\n{result.stderr}")
        return result

    def load(self, name):
        return json.loads((self.work / name).read_text(encoding="utf-8"))

    def test_disclosure_response_not_mistaken_for_complete_business_scope(self):
        columns = {"accessionNumber": ["0000000001-26-000001"], "filingDate": ["2026-10-20"],
                   "reportDate": ["2026-09-30"], "form": ["10-Q"], "primaryDocument": ["trial.htm"]}
        source = self.save("submissions.json", {"filings": {"recent": columns, "files": [
            {"name": "CIK0000000001-submissions-001.json", "filingCount": 1}]}})
        self.cli("disclosures", "sec-parse", "--input", source, "--output", self.work / "sec.json")
        result = self.load("sec.json")
        self.assertFalse(result["all_declared_shards_loaded"])
        self.assertEqual(len(result["unread_shards"]), 1)
        self.assertEqual(result["business_coverage"], "unreviewed")
        self.assertEqual(result["inputs"]["main"]["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
        self.cli("disclosures", "cninfo-target", "--name", "synthetic", "--stock-code", "000001",
                 "--org-id", "trial_org", "--column", "szse", "--plate", "sz",
                 "--start-date", "2026-01-01", "--end-date", "2026-09-30",
                 "--page-num", "1", "--page-size", "30", "--output", self.work / "target.json")
        target = self.load("target.json")[0]
        self.assertEqual(target["data"]["stock"], "000001,trial_org")
        self.assertEqual(target["method"], "POST")
        hkex = self.save("hkex.json", {"result": [{"FILE_LINK": "/trial.pdf", "TITLE": "Synthetic"}],
                                       "recordCnt": 2, "loadedRecord": 1, "hasNextRow": True, "lang": "E"})
        self.cli("disclosures", "hkex-parse", "--input", hkex, "--expected-language", "E",
                 "--page-mode", "single", "--output", self.work / "hkex-check.json")
        self.assertFalse(self.load("hkex-check.json")["supplied_response_coverage_complete"])

    def test_pdf_extraction_evidence_and_research_links_remain_separate(self):
        source = self.work / "source.pdf"
        make_pdf(source, pages=[[(45,60,'Cash 25.00')], []])
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        self.cli("pdf", "index", "--input", source, "--pages", "1-2", "--output", self.work / "index.json")
        self.assertEqual(self.load("index.json")["pages"][1]["native_text_status"], "no_native_text")
        self.cli("pdf", "locate", "--input", source, "--pages", "1", "--quote", "Cash 25.00",
                 "--expected-sha256", digest, "--output", self.work / "quote.json")
        self.assertEqual(self.load("quote.json")["status"], "found")
        self.cli("pdf", "locate", "--input", source, "--pages", "2", "--quote", "Cash 25.00",
                 "--output", self.work / "wrong-page.json")
        self.assertEqual(self.load("wrong-page.json")["status"], "not_found")
        mapping = self.save("cells.json", {"source_sha256": digest, "cells": [
            {"cell_id": "explicit-region", "physical_page": 1, "bbox": [40, 40, 150, 70],
             "expected_raw": "Cash 25.00"}]})
        self.cli("pdf", "cells", "--input", source, "--map", mapping, "--output", self.work / "cells-check.json")
        result = self.load("cells-check.json")
        self.assertEqual(result["cells"][0]["raw_text"], "Cash 25.00")
        self.assertEqual(result["financial_interpretation"], "not_performed")
        plan = self.save("render.json", {"source_sha256": digest, "issue_id": "synthetic-cell",
            "physical_page": 1, "crop": [30, 30, 180, 85], "scale": 2,
            "marks": [{"role": "label_and_literal", "bbox": [40, 40, 150, 70]}]})
        self.cli("pdf", "render", "--input", source, "--plan", plan, "--output", self.work / "evidence")
        self.assertEqual(self.load("evidence/manifest.json")["visual_review"], "pending")
        draft = self.work / "report.md"
        draft.write_text("# 检查\n[原文](../source.pdf#page=1)\n[远程](https://example.invalid/)\n"
                         "<details><summary>来源</summary>补充文字</details>\n", encoding="utf-8")
        self.cli("documents", "markdown", draft, "--document-path", self.work / "final" / "report.md",
                 "--report", self.work / "document-check.json")
        result = self.load("document-check.json")
        self.assertEqual([item["status"] for item in result["links"]], ["checked", "not_checked_remote"])
        self.assertGreater(result["counts"]["full_visible_nonwhitespace"],
                           result["counts"]["default_visible_nonwhitespace"])
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
        self.cli("pdf", "index", "--input", source, "--output", source, expected=2)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)

    def test_call_transcript_signed_text_and_explicit_translation_subset(self):
        source = self.work / "transcript.txt"
        # newline="\n": write_text would emit os.linesep on Windows and the tool
        # compares the source bytes against the paragraph text.
        source.write_text("Revenue -25.00\n中文原话 −25", encoding="utf-8", newline="\n")
        paragraphs = self.save("paragraphs.json", [
            {"id": "EN-1", "text": "Revenue -25.00\n"}, {"id": "ZH-1", "text": "中文原话 −25"}])
        ids = self.save("translation-ids.json", ["EN-1"])
        translations = self.save("translations.json", {"EN-1": "收入 -25.00"})
        self.cli("documents", "paragraphs", source, "--paragraphs", paragraphs,
                 "--translation-ids", ids, "--translations", translations,
                 "--report", self.work / "call-check.json")
        self.assertTrue(self.load("call-check.json")["coverage_equal"])
        bad = self.save("lost-sign.json", [{"id": "EN-1", "text": "Revenue 25.00\n"},
                                          {"id": "ZH-1", "text": "中文原话 −25"}])
        self.cli("documents", "paragraphs", source, "--paragraphs", bad,
                 "--report", self.work / "bad-call-check.json", expected=1)
        self.assertFalse(self.load("bad-call-check.json")["coverage_equal"])


if __name__ == "__main__":
    unittest.main()
