import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.research_tools.documents import (
    check_markdown, check_paragraph_coverage, check_translation_ids, main, markdown_counts,
)


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.final = self.root / "output" / "报告.md"
        self.final.parent.mkdir()

    def test_explicit_json_references_paths_anchors_and_pointer_escapes(self):
        from src.research_tools.documents import check_json_references
        (self.final.parent / 'evidence.md').write_text('# Evidence\n')
        value = {'refs': ['evidence.md#evidence', 'missing.md#evidence',
                          'evidence.md#absent', 'https://example.invalid/unfetched'],
                 'a/b': {'~key': 'evidence.md#evidence'}, 'not_a_reference': 'unknown.md'}
        result = check_json_references(value, ['/refs/0', '/refs/1', '/refs/2', '/refs/3',
                                              '/a~1b/~0key', '/refs/9'], document_path=self.final)
        self.assertEqual([r['status'] for r in result['references']],
                         ['checked', 'missing_local_target', 'missing_anchor', 'not_checked_remote',
                          'checked', 'invalid_reference_pointer_or_value'])
        self.assertEqual(len(result['issues']), 3)
        with self.assertRaises(ValueError):
            check_json_references(value, ['/a~2'], document_path=self.final)
        selfref = check_json_references({'r': self.final.name}, ['/r'], document_path=self.final)
        self.assertEqual(selfref['references'][0]['status'], 'missing_local_target')

    def test_fragment_indexes_and_target_reads_are_once_per_invocation(self):
        from src.research_tools import documents
        from src.research_tools.tests.pdf_fixtures import make_pdf
        other = self.root / "other.md"
        other.write_text("# Other\n")
        html = self.root / "other.html"
        html.write_text('<p id="other">Other</p>')
        pdf_path = self.root / "source.pdf"
        make_pdf(pdf_path)
        text = "# Here\n" + (f"[self](#here) [md]({other}#other) "
                f"[html]({html}#other) [pdf]({pdf_path}#page=1)\n") * 12
        with patch.object(documents, "_anchors", wraps=documents._anchors) as anchors, \
                patch.object(documents, "read_bytes_checked", wraps=documents.read_bytes_checked) as read:
            report = check_markdown(text, document_path=self.final)
        self.assertEqual(report["issues"], [])
        self.assertEqual(anchors.call_count, 3)
        self.assertEqual(read.call_count, 3)
        self.assertEqual(len(report["links"]), 48)
        other.write_text("# Changed\n")
        fresh = check_markdown(text, document_path=self.final)
        self.assertEqual(sum(i["code"] == "missing_anchor" for i in fresh["issues"]), 12)
        old_id = next(r["target_identity"] for r in report["links"] if r.get("resolved_path") == str(other.resolve()))
        new_id = next(r["target_identity"] for r in fresh["links"] if r.get("resolved_path") == str(other.resolve()))
        self.assertNotEqual(old_id["sha256"], new_id["sha256"])

    def test_empty_whitespace_and_fully_excluded_text_are_uncheckable(self):
        for source, whitespace, exclusions in [
            ("", "exact", []), (" \n\t", "ignore", []),
            ("footer", "exact", [{"start": 0, "end": 6, "text": "footer", "reason": "synthetic exclusion"}]),
        ]:
            with self.subTest(source=source):
                result = check_paragraph_coverage(source, [], whitespace=whitespace, exclusions=exclusions)
                self.assertEqual(result["comparison_status"], "no_comparable_text")
                codes = [item["code"] for item in result["issues"]]
                self.assertIn("no_comparable_source_text", codes)
                self.assertIn("no_paragraph_records", codes)

    def test_blank_paragraph_not_masked_by_other_matching_text(self):
        result = check_paragraph_coverage("正文", [{"id": "p1", "text": ""}, {"id": "p2", "text": "正文"}])
        self.assertTrue(result["coverage_equal"])
        self.assertIn("empty_paragraph_text", [item["code"] for item in result["issues"]])

    def test_cli_empty_input_saves_gap_and_nonzero_exit(self):
        source = self.root / "empty.txt"
        source.write_text("")
        records = self.root / "paragraphs.json"
        records.write_text("[]")
        translations = self.root / "translations.json"
        translations.write_text("{}")
        report = self.root / "empty_check.json"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = main(["paragraphs", str(source), "--paragraphs", str(records),
                         "--translations", str(translations), "--report", str(report)])
        self.assertEqual(code, 1)
        checked = json.loads(report.read_text())
        self.assertEqual(checked["comparison_status"], "no_comparable_text")
        self.assertIn("empty_source_text", [item["code"] for item in checked["issues"]])

    def test_visible_characters_preserve_chinese_signs_code_and_link_labels(self):
        source = '# 中文\n\n-12 [收入](https://example.test/long) `-5`\n\n```text\n<!-- 原文 -->\n```\n'
        expected = len('中文-12收入-5<!--原文-->')
        counts = markdown_counts(source)
        self.assertEqual(counts['full_visible_nonwhitespace'], expected)
        self.assertEqual(counts['default_visible_nonwhitespace'], expected)

    def test_closed_open_and_nested_details(self):
        source = '<details><summary>收起</summary>秘密<details open><summary>内</summary>层</details></details>\n\n<details open><summary>展开</summary>正文<details><summary>内闭</summary>隐藏</details></details>'
        counts = markdown_counts(source)
        self.assertEqual(counts['full_visible_nonwhitespace'], len('收起秘密内层展开正文内闭隐藏'))
        self.assertEqual(counts['default_visible_nonwhitespace'], len('收起展开正文内闭'))

    def test_alternate_image_sources(self):
        for text in ('<img srcset="x.png 2x">','<picture><source srcset="x.png"></picture>','<img>'):
            result=check_markdown(text,document_path=self.final,image_reviews=[])
            self.assertTrue(result['issues'])

    def test_comments_hidden_but_code_not_diagnosed(self):
        source = '<!-- 元数据 -->\n\n`<!-- inline -->`\n\n```html\n<!-- unfinished\n```\n'
        allowed = check_markdown(source, document_path=self.final)
        self.assertEqual(allowed['comment_count'], 1)
        self.assertEqual(allowed['issues'], [])
        forbidden = check_markdown(source, document_path=self.final, comment_policy='forbid')
        self.assertEqual([v['code'] for v in forbidden['issues']], ['html_comments_forbidden'])

    def test_nested_and_unclosed_comments(self):
        nested = check_markdown('<!-- outer <!-- inner -->', document_path=self.final)
        self.assertIn('nested_html_comment', [v['code'] for v in nested['issues']])
        unclosed = check_markdown('文字\n\n<!-- unfinished', document_path=self.final)
        self.assertIn('unclosed_html_comment', [v['code'] for v in unclosed['issues']])

    def test_attribute_and_escaped_comment_text_are_not_html_comments(self):
        source = '<span title="<!-- attribute -->">文</span>\n\n&lt;!-- 文字 --&gt;'
        result = check_markdown(source, document_path=self.final, comment_policy='forbid')
        self.assertEqual(result['comment_count'], 0)
        self.assertEqual(result['issues'], [])

    def test_final_relative_base_encoded_reference_links_and_remote_unchecked(self):
        local = self.final.parent / '中文 (资料).txt'
        local.write_text('x')
        text = '[相对](<中文 (资料).txt>) [引用][ref] [远端](https://example.test)\n\n[ref]: %E4%B8%AD%E6%96%87%20%28%E8%B5%84%E6%96%99%29.txt'
        result = check_markdown(text, document_path=self.final)
        self.assertEqual([v['status'] for v in result['links']], ['checked', 'checked', 'not_checked_remote'])
        self.assertEqual(result['issues'], [])

    def test_current_document_anchors_do_not_need_file_already_published(self):
        text = '# 标题\n\n<a id="原件"></a>\n\n[标题](#标题) [原件](#原件) [坏](#不存在)'
        result = check_markdown(text, document_path=self.final)
        self.assertEqual([v['status'] for v in result['links']], ['checked', 'checked', 'missing_anchor'])

    def test_duplicate_explicit_anchors_and_heading_numbering(self):
        text = '# Same\n\n# Same\n\n<a id="x"></a><a id="x"></a>\n\n[后](#same-1)'
        result = check_markdown(text, document_path=self.final)
        self.assertEqual(result['links'][0]['status'], 'checked')
        self.assertIn('duplicate_anchor', [v['code'] for v in result['issues']])

    def test_cross_markdown_html_fragments_and_missing_target(self):
        (self.final.parent / 'other.md').write_text('# 他文\n')
        (self.final.parent / 'web.html').write_text('<p id="table">表</p>')
        result = check_markdown('[一](other.md#他文) [二](web.html#table) [三](web.html#wrong) [四](absent.md)', document_path=self.final)
        self.assertEqual([v['status'] for v in result['links']], ['checked', 'checked', 'missing_anchor', 'missing_local_target'])

    def test_pdf_pages_are_physical_and_checked(self):
        from src.research_tools.tests.pdf_fixtures import make_pdf
        make_pdf(self.final.parent / 'source.pdf')
        (self.final.parent / 'source.html').write_text('text')
        result = check_markdown('[好](source.pdf#page=1) [越界](source.pdf#page=2) [零](source.pdf#page=0) [坏](source.pdf#page=no) [错类型](source.html#page=1)', document_path=self.final)
        self.assertEqual([v['status'] for v in result['links']], ['checked', 'pdf_page_out_of_range', 'invalid_pdf_page_fragment', 'invalid_pdf_page_fragment', 'invalid_pdf_page_target'])

    def test_damaged_pdf_is_a_diagnostic(self):
        (self.final.parent / 'source.pdf').write_text('not pdf')
        result = check_markdown('[坏](source.pdf#page=1)', document_path=self.final)
        self.assertEqual(result['links'][0]['status'], 'local_target_unreadable')

    def test_comments_script_style_and_html_entities_in_counts(self):
        result = markdown_counts('A &amp; B\n\n<!--hidden--><script>no</script><style>no</style>')
        self.assertEqual(result['full_visible_nonwhitespace'], 3)

    def test_coverage_whitespace_must_be_explicit(self):
        paragraphs = [{'id': 'p1', 'text': '中文-12'}, {'id': 'p2', 'text': '费用−3'}]
        exact = check_paragraph_coverage('中文-12\n费用−3', paragraphs)
        self.assertFalse(exact['coverage_equal'])
        ignored = check_paragraph_coverage('中文-12\n费用−3', paragraphs, whitespace='ignore')
        self.assertTrue(ignored['coverage_equal'])
        joined = check_paragraph_coverage('中文-12\n费用−3', paragraphs, separator='\n')
        self.assertTrue(joined['coverage_equal'])

    def test_coverage_does_not_drop_chinese_minus_or_numeric_lines(self):
        for source, rebuilt in [('收入-12', '收入12'), ('收入−12', '收入-12'), ('中文', ''), ('10\n20', '20')]:
            with self.subTest(source=source):
                result = check_paragraph_coverage(source, [{'id': 'p1', 'text': rebuilt}], whitespace='ignore')
                self.assertFalse(result['coverage_equal'])

    def test_exclusions_match_exact_offsets_and_reason(self):
        source = '10\n20\n页脚1'
        result = check_paragraph_coverage(source, [{'id': 'p1', 'text': '10\n20\n'}], exclusions=[{'start': 6, 'end': 9, 'text': '页脚1', 'reason': 'fixture explicit footer'}])
        self.assertTrue(result['coverage_equal'])
        self.assertEqual(result['source_characters'], len(source))
        for exclusion in [{'start': 6, 'end': 9, 'text': 'wrong', 'reason': 'why'}, {'start': -1, 'end': 3, 'text': '', 'reason': 'why'}, {'start': 6, 'end': 9, 'text': '页脚1', 'reason': ''}]:
            with self.subTest(exclusion=exclusion), self.assertRaises(ValueError):
                check_paragraph_coverage(source, [], exclusions=[exclusion])

    def test_overlapping_exclusions_rejected(self):
        with self.assertRaises(ValueError):
            check_paragraph_coverage('abc', [], exclusions=[{'start': 0, 'end': 2, 'text': 'ab', 'reason': 'x'}, {'start': 1, 'end': 3, 'text': 'bc', 'reason': 'x'}])

    def test_duplicate_ids_and_missing_paragraph_are_distinct(self):
        duplicate = check_paragraph_coverage('AB', [{'id': 'p', 'text': 'A'}, {'id': 'p', 'text': 'B'}])
        self.assertTrue(duplicate['coverage_equal'])
        self.assertEqual(duplicate['duplicate_ids'], ['p'])
        missing = check_paragraph_coverage('ABC', [{'id': 'p', 'text': 'A'}, {'id': 'q', 'text': 'C'}])
        self.assertFalse(missing['coverage_equal'])
        self.assertEqual(missing['issues'][0]['compared_character_index'], 1)

    def test_translation_missing_duplicate_extra_and_order(self):
        result = check_translation_ids(['p1', 'p2'], [{'id': 'p2', 'text': '二'}, {'id': 'p2', 'text': '二'}, {'id': 'p3', 'text': '三'}])
        self.assertEqual(result['missing_ids'], ['p1'])
        self.assertEqual(result['duplicate_translation_ids'], ['p2'])
        self.assertEqual(result['extra_ids'], ['p3'])
        self.assertFalse(result['order_matches'])
        reordered = check_translation_ids(['p1', 'p2'], {'p2': '二', 'p1': '一'})
        self.assertFalse(reordered['order_matches'])

    def test_translation_expected_subset_and_no_language_inference(self):
        result = check_translation_ids(['en1'], {'en1': 'translation with no Chinese'})
        self.assertEqual(result['issues'], [])
        empty = check_translation_ids(['p'], {'p': ''})
        self.assertEqual(empty['issues'][0]['code'], 'empty_or_invalid_translation_text')

    def test_cli_same_path_does_not_overwrite_source(self):
        source = self.root / 'input.md'
        source.write_text('# 原件')
        with contextlib.redirect_stderr(io.StringIO()):
            result = main(['markdown', str(source), '--report', str(source)])
        self.assertEqual(result, 2)
        self.assertEqual(source.read_text(), '# 原件')

    def test_cli_records_hashes_and_final_path_and_never_overwrites_report(self):
        source, report = self.root / 'draft.md', self.root / 'result.json'
        source.write_text('[未取得](https://example.test)')
        self.assertEqual(main(['markdown', str(source), '--document-path', str(self.final), '--report', str(report)]), 0)
        result = json.loads(report.read_text())
        self.assertEqual(result['maturity'], 'trial_candidate')
        self.assertEqual(result['document_path'], str(self.final.resolve()))
        self.assertEqual(result['links'][0]['status'], 'not_checked_remote')
        self.assertEqual(len(result['input_identities'][0]['sha256']), 64)
        before = report.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(['markdown', str(source), '--report', str(report)]), 2)
        self.assertEqual(report.read_bytes(), before)

    def test_cli_rejects_duplicate_json_keys(self):
        source, paragraphs, translations = self.root / 'source.txt', self.root / 'p.json', self.root / 't.json'
        source.write_text('A')
        paragraphs.write_text('[{"id":"p1","text":"A"}]')
        translations.write_text('{"p1":"甲","p1":"乙"}')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(['paragraphs', str(source), '--paragraphs', str(paragraphs), '--translations', str(translations)]), 2)

    def test_cli_paragraph_diagnostic_keeps_failed_result(self):
        source, paragraphs, report = self.root / 'source.txt', self.root / 'p.json', self.root / 'r.json'
        source.write_text('A-12中文')
        paragraphs.write_text('[{"id":"p1","text":"A12中文"}]')
        self.assertEqual(main(['paragraphs', str(source), '--paragraphs', str(paragraphs), '--report', str(report)]), 1)
        self.assertFalse(json.loads(report.read_text())['coverage_equal'])

    def test_cli_selected_translation_ids_must_belong_to_paragraphs(self):
        source, paragraphs, translations = self.root / 'source.txt', self.root / 'p.json', self.root / 't.json'
        selected, report = self.root / 'ids.json', self.root / 'result.json'
        source.write_text('中文')
        paragraphs.write_text('[{"id":"real","text":"中文"}]')
        translations.write_text('{"invented":"text"}')
        selected.write_text('["invented"]')
        args = ['paragraphs', str(source), '--paragraphs', str(paragraphs), '--translations', str(translations), '--translation-ids', str(selected)]
        self.assertEqual(main(args + ['--report', str(report)]), 1)
        self.assertIn('expected_translation_ids_not_in_paragraphs', [v['code'] for v in json.loads(report.read_text())['issues']])
        translations.write_text('{}')
        selected.write_text('[]')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)

    def test_translation_selection_preserves_the_source_order(self):
        source, paragraphs, translations = self.root / 'source.txt', self.root / 'p.json', self.root / 't.json'
        selected, report = self.root / 'ids.json', self.root / 'result.json'
        source.write_text('A中B')
        paragraphs.write_text('[{"id":"a","text":"A"},{"id":"c","text":"中"},{"id":"b","text":"B"}]')
        translations.write_text('{"b":"乙","a":"甲"}')
        selected.write_text('["b","a"]')
        args = ['paragraphs', str(source), '--paragraphs', str(paragraphs), '--translations', str(translations),
                '--translation-ids', str(selected), '--report', str(report)]
        self.assertEqual(main(args), 1)
        self.assertFalse(json.loads(report.read_text())['translations']['order_matches'])

    def test_tables_have_visible_cell_text(self):
        text = '| 项目 | 值 |\n| --- | --- |\n| 收入 | -12.5 |\n'
        self.assertEqual(markdown_counts(text)['full_visible_nonwhitespace'], len('项目值收入-12.5'))


if __name__ == '__main__':
    unittest.main()
