"""Synthetic structure/hash/query tests; no company financial acceptance."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.research_tools.tests.pdf_fixtures import make_pdf

from src.research_tools import source_index as si
from src.research_tools.artifacts import sha256_bytes

HTML = b'''<!DOCTYPE html><html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
<head><meta charset="UTF-8"></head><body><ix:header><ix:hidden>
<xbrli:context id="c1"><xbrli:entity><xbrli:identifier scheme="issuer">0001</xbrli:identifier>
<xbrli:segment><xbrldi:explicitMember dimension="a:Axis">a:Member</xbrldi:explicitMember></xbrli:segment>
</xbrli:entity><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:unit id="u1"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitNumerator><xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>
<ix:nonNumeric name="a:Hidden" contextRef="c1">hidden literal</ix:nonNumeric>
</ix:hidden></ix:header>
<table id="outer"><tbody><tr><th rowspan="2">  Label\n </th><th colspan="2">Year</th></tr>
<tr><td id="blank">&nbsp; </td><td><ix:nonFraction id="f1" name="a:Amount" contextRef="c1" unitRef="u1" decimals="-3" scale="6" sign="-" format="ixt:num-comma-decimal"> 1,23 </ix:nonFraction></td></tr>
<tr><td rowspan="0" colspan="bad">before<table id="nested"><tr><td>NEST</td></tr></table>after</td><td></td><td>0</td></tr>
</tbody></table>
<p>Paragraph <b>with  space</b> and -10 (10) \n next.</p>
<ix:nonNumeric id="n1" name="a:Text" contextRef="missing" continuedAt="tail">A<ix:exclude> excluded </ix:exclude>B</ix:nonNumeric>
<ix:continuation id="tail"> tail </ix:continuation>
</body></html>'''


class SourceIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.input = self.folder / "source.html"
        self.input.write_bytes(HTML)

    def tearDown(self):
        self.temp.cleanup()

    def build(self):
        return si.build_index(self.input, source_format="html")

    def test_query_many_ids_once_preserves_matching_order_and_rechecks_next_call(self):
        index = self.build()
        ids = [record['record_id'] for record in index['records'][:3]]
        with patch.object(si, '_validate', wraps=si._validate) as validate:
            result = si.query_index(index, record_ids=list(reversed(ids)), limit=2)
            self.assertEqual(validate.call_count, 1)
        self.assertEqual(result['total_matches'], 3)
        self.assertEqual([m['record_id'] for m in result['matches']], ids[:2])
        index['records'][0]['text'] = 'changed'
        with self.assertRaises(ValueError):
            si.query_index(index, record_ids=ids)

    def test_code_file_change_during_build_does_not_publish_mixed_version_cache(self):
        original = si._engine
        initial = original()
        changed = deepcopy(initial)
        changed['code_sha256']['source_index.py'] = '0' * 64
        with patch.object(si, '_engine', side_effect=[initial, changed]):
            with self.assertRaisesRegex(ValueError, 'identity changed during indexing'):
                self.build()

    def one(self, index, **query):
        result = si.query_index(index, full_records=True, **query)
        self.assertEqual(result["total_matches"], 1)
        return result["matches"][0]

    def test_unmarked_encoding(self):
        with self.assertRaisesRegex(ValueError,"encoding"):
            si._html_records('<meta name="description" content="charset=utf-8"><p>投资额 −5</p>'.encode(),None)
        with self.assertRaisesRegex(ValueError,"encoding"):
            si._html_records("<p>投资额</p>".encode(),None)
        for encoding in ("utf-8","gbk"):
            records,_=si._html_records("<p>投资额</p>".encode(encoding),encoding)
            self.assertEqual(records[0]["text"],"投资额")
        records,_=si._html_records("<p>投资额</p>".encode("utf-8-sig"),None)
        self.assertEqual(records[0]["text"],"投资额")

    def test_html_text_spans_and_nested_table_ordinals_are_not_normalized(self):
        index = self.build()
        self.assertEqual(index["counts"]["table"], 2)
        rows = si.query_index(index, kind="row", table_index=0, full_records=True)["matches"]
        self.assertEqual([r["location"]["row_index"] for r in rows], [0, 1, 2])
        self.assertEqual(si.query_index(index, kind="row", table_index=1)["total_matches"], 1)
        for kind in ("table","row"):
            location=self.one(index,kind=kind,table_index=1)["location"]
            self.assertIsNone(location["cell_index"])
            if kind=="table":self.assertIsNone(location["row_index"])
        label = self.one(index, kind="cell", text="Label")
        self.assertEqual(label["text"], "  Label\n ")
        self.assertEqual(label["spans"], {"rowspan": "2", "colspan": None})
        blank = self.one(index, attribute={"id": "blank"})
        self.assertEqual(blank["text"], "\u00a0 ")
        self.assertEqual(self.one(index, kind="cell", text="before")["diagnostics"], ["invalid_colspan_attribute"])
        self.assertEqual(si.query_index(index, kind="cell", text="0")["total_matches"], 1)
        self.assertTrue(any(r["text"] == "" for r in si.query_index(index, kind="cell", full_records=True)["matches"]))
        self.assertIn("/table", label["location"]["dom_path"])
        self.assertEqual(index["source"]["sha256"], sha256_bytes(HTML))

    def test_inline_attributes_context_divide_units_and_exclude_remain_literal(self):
        index = self.build()
        fact = self.one(index, attribute={"id": "f1"})
        self.assertEqual(fact["text"], " 1,23 ")
        self.assertEqual(fact["namespace_bindings"]["xmlns:ix"], "http://www.xbrl.org/2013/inlineXBRL")
        for key, value in {"scale": "6", "sign": "-", "decimals": "-3", "format": "ixt:num-comma-decimal"}.items():
            self.assertEqual(fact["attributes"][key], value)
        context_id = fact["references"]["contextref"]["record_ids"][0]
        context = self.one(index, record_id=context_id)
        self.assertIn('dimension="a:Axis"', context["parsed_outer_html"])
        self.assertIn("2025-01-01", context["text"])
        unit = self.one(index, kind="unit")
        self.assertIn("unitdenominator", unit["parsed_outer_html"])
        self.assertIn("xbrli:shares", unit["text"])
        self.assertTrue(self.one(index, kind="fact", text="hidden literal")["in_ix_hidden"])
        prose = self.one(index, attribute={"id": "n1"})
        self.assertEqual(prose["text"], "A excluded B")
        self.assertEqual(prose["diagnostics"], ["missing_contextref"])
        self.assertEqual(len(prose["references"]["continuedat"]["record_ids"]), 1)
        self.assertNotIn("tail", prose["text"])

    def test_duplicate_contexts_report_all_candidates_without_selecting_first(self):
        duplicate = b'<xbrli:context id="c1"><xbrli:period>Other</xbrli:period></xbrli:context>'
        self.input.write_bytes(HTML.replace(b"</body>", duplicate + b"</body>"))
        fact = self.one(self.build(), attribute={"id": "f1"})
        self.assertEqual(len(fact["references"]["contextref"]["record_ids"]), 2)
        self.assertIn("ambiguous_contextref", fact["diagnostics"])

    def test_unknown_namespace_is_not_treated_as_inline_xbrl(self):
        self.input.write_bytes(HTML.replace(b"http://www.xbrl.org/2013/inlineXBRL", b"https://example.invalid/not-xbrl"))
        index = self.build()
        self.assertNotIn("fact", index["counts"])

    def test_bounded_queries_count_all_records_and_keep_ambiguity(self):
        index = self.build()
        result = si.query_index(index, kind="cell", limit=2, preview_chars=5)
        self.assertGreater(result["total_matches"], 2)
        self.assertTrue(result["truncated"])
        self.assertTrue(result["has_more"])
        self.assertEqual(result["returned_matches"], 2)
        self.assertLessEqual(len(result["matches"][0]["text_preview"]), 5)
        second = si.query_index(index, kind="cell", limit=2, offset=2)
        self.assertNotEqual(result["matches"][0]["record_id"], second["matches"][0]["record_id"])
        self.assertEqual(si.query_index(index, kind="cell", offset=100)["returned_matches"], 0)
        self.assertEqual(si.query_index(index, kind="paragraph", text="with space")["total_matches"], 0)
        self.assertEqual(si.query_index(index, kind="paragraph", text="with  space")["total_matches"], 1)
        table = self.one(index, kind="table", attribute={"id": "outer"})
        self.assertEqual(si.query_index(index, within=table["record_id"], kind="table")["total_matches"], 2)
        self.assertEqual(si.query_index(index, record_id="unknown")["total_matches"], 0)

    def test_current_source_cache_code_and_content_binding(self):
        index = self.build()
        path = self.folder / "index.json"
        saved = si.save_index(index, path)
        loaded, binding = si.load_index(path, self.input, expected_index_sha256=saved["sha256"])
        self.assertEqual(loaded, index)
        self.assertEqual(binding["current_source"]["sha256"], sha256_bytes(HTML))
        moved = self.folder / "same-bytes.html"
        moved.write_bytes(HTML)
        si.load_index(path, moved)
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            si.load_index(path, self.input, expected_index_sha256="0" * 64)
        self.input.write_bytes(HTML + b"\n")
        with self.assertRaisesRegex(ValueError, "Current source differs"):
            si.load_index(path, self.input)
        mutated = deepcopy(index)
        mutated["records"][0]["text"] = "changed"
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            si.query_index(mutated)
        mutated = deepcopy(index)
        mutated["engine"]["lxml"] = [0]
        with self.assertRaisesRegex(ValueError, "identity is stale"):
            si.query_index(mutated)

    def test_span_only_body_text_is_explicitly_outside_index_scope(self):
        self.input.write_bytes(b"<html><body><div><span>not indexed prose</span></div></body></html>")
        index = self.build()
        self.assertEqual(index["records"], [])
        self.assertTrue(index["diagnostics_summary"]["no_indexed_records"])
        result = si.query_index(index, text="not indexed prose")
        self.assertEqual(result["total_matches"], 0)
        self.assertIn("div/span/body", result["scope_omissions"])
        self.assertTrue(result["diagnostics_summary"]["no_indexed_records"])

    def test_receipt_does_not_write_register_or_archive_even_on_parse_failure(self):
        for relative in ("orch/companies/source-index-test.json", "v1_bak/source-index-test.json"):
            output = si.PROJECT / relative
            self.assertFalse(output.exists())
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(si.main(["nonsense", "--receipt", str(output)]), 2)
            self.assertFalse(output.exists())

    def test_build_is_repeatable_and_resource_truncation_is_not_silent(self):
        self.assertEqual(self.build(), self.build())
        self.input.write_bytes(b"<html><body>" + b"<div>" * 300 + b"deep" + b"</div>" * 300 + b"</body></html>")
        with self.assertRaisesRegex(ValueError, "truncation/encoding/resource"):
            self.build()

    def test_source_is_read_once_for_html_build(self):
        original = si.read_bytes_checked
        with patch.object(si, "read_bytes_checked", wraps=original) as reader:
            self.build()
        self.assertEqual(reader.call_count, 1)

    def test_pdf_uses_snapshot_pages_lines_coordinates_and_reports_blank_pages(self):
        path = self.folder / "source.pdf"
        make_pdf(path, pages=[[(30,40,'Exact -10 (10)')], []], size=(200,200), rotation=90)
        index = si.build_index(path, source_format="pdf", pages=[1, 2])
        self.assertEqual(index["scope"]["pages_without_native_text"], [2])
        line = self.one(index, kind="pdf_line", text="-10")
        self.assertEqual(line["location"]["physical_page"], 1)
        self.assertEqual(line["location"]["original_rotation"], 90)
        self.assertEqual(len(line["location"]["bbox"]), 4)
        self.assertEqual(line["text"], "Exact -10 (10)")
        only_blank = si.build_index(path, source_format="pdf", pages=[2])
        self.assertEqual(si.query_index(only_blank, text="Exact")["total_matches"], 0)
        for pages in ([0], [3], [1, 1], []):
            with self.subTest(pages=pages), self.assertRaises(ValueError):
                si.build_index(path, source_format="pdf", pages=pages)

    def test_pdf_index_keeps_alternate_mode_through_query(self):
        from src.research_tools.tests.pdf_fixtures import actual, show
        path = self.folder / "marked.pdf"
        make_pdf(path, content=b"/Span << /ActualText " + actual("Other") + b" >> BDC " + show("Visible") + b"EMC")
        index = si.build_index(path, source_format="pdf", text_mode="ignore_actualtext")
        query = si.query_index(index, kind="pdf_line", text="Visible")
        self.assertEqual(query["total_matches"], 1)
        self.assertEqual(index["engine"]["pdf_parser"], index["scope"]["parser"])
        self.assertEqual(query["text_identity"]["parser"]["text_mode"], "ignore_actualtext")
        self.assertEqual(query["text_identity"]["source_sha256"], index["source"]["sha256"])

    def test_invalid_arguments_and_empty_html_fail_without_outputs(self):
        index = self.build()
        for kwargs in ({"limit": 0}, {"limit": True}, {"limit": 1001}, {"offset": -1}, {"text": ""},
                       {"kind": "financial"}, {"preview_chars": 2001}, {"table_index": -1},
                       {"attribute": {"name": 1}}, {"within": "unknown"}, {"full_records": 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                si.query_index(index, **kwargs)
        for kwargs in ({"source_format": "auto"}, {"source_format": "html", "pages": [1]},
                       {"source_format": "html", "text_mode": "ignore_actualtext"},
                       {"source_format": "pdf", "encoding": "utf-8"},
                       {"source_format": "html", "expected_sha256": "0" * 64}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                si.build_index(self.input, **kwargs)
        self.input.write_bytes(b"")
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(si.main(["build", "--format", "html", "--input", str(self.input),
                                      "--output", str(self.folder / "failed.json")]), 2)
        self.assertFalse((self.folder / "failed.json").exists())

    def test_no_clobber_input_symlinks_and_protected_output_roots(self):
        index = self.build()
        for path in (self.input, self.folder / "link.json"):
            if path != self.input:
                path.symlink_to(self.input)
            with self.subTest(path=path), self.assertRaises(FileExistsError):
                si.save_index(index, path)
        broken = self.folder / "broken.json"
        broken.symlink_to(self.folder / "missing")
        with self.assertRaises(FileExistsError):
            si.save_index(index, broken)
        for relative in ("data/si.json", "1财报/si.json", "orch/companies/si.json", "v1_bak/si.json"):
            with self.subTest(path=relative), self.assertRaises(ValueError):
                si.save_index(index, si.PROJECT / relative)
        alias = self.folder / "source-alias"
        alias.symlink_to(si.PROJECT / "1财报", target_is_directory=True)
        with self.assertRaises(ValueError):
            si.save_index(index, alias / "si.json")
        self.assertEqual(self.input.read_bytes(), HTML)

    def test_cli_receipt_and_cached_query_do_not_dump_full_source(self):
        cache, result, receipt = [self.folder / name for name in ("cache.json", "query.json", "receipt.json")]
        stdout = StringIO()
        with redirect_stdout(stdout), redirect_stderr(StringIO()):
            self.assertEqual(si.main(["build", "--format", "html", "--input", str(self.input),
                                      "--output", str(cache), "--receipt", str(receipt)]), 0)
            self.assertEqual(si.main(["query", "--input", str(self.input), "--index", str(cache),
                                      "--kind", "fact", "--attribute", "name=a:Amount", "--output", str(result)]), 0)
        self.assertLess(len(stdout.getvalue()), 1500)
        self.assertEqual(json.loads(result.read_text())["total_matches"], 1)
        self.assertEqual(json.loads(receipt.read_text())["artifact_state"], "complete")
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            code = si.main(["query", "--input", str(self.input), "--index", str(cache),
                            "--output", str(self.folder / "other.json"), "--receipt", str(cache)])
        self.assertEqual(code, 2)

    def test_malformed_cache_json_is_rejected(self):
        cache = self.folder / "bad.json"
        for content in ('{"schema":1,"schema":2}', '{"v":NaN}', '[]'):
            cache.write_text(content)
            with self.subTest(content=content), self.assertRaises(ValueError):
                si.load_index(cache, self.input)


if __name__ == "__main__":
    unittest.main()
