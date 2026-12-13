"""Synthetic HTML/PDF literal and row-span cases, without company rules."""
from copy import deepcopy
import unittest

from src.research_tools.extraction_primitives import parse_number_literal, table_span_layout


class LiteralTests(unittest.TestCase):
    def test_exact_values_from_different_text_carriers(self):
        for raw, decimal, percent in [
            ('  (1,234.50)  ', '-1234.50', False), ('−0.2300%', '-0.2300', True),
            ('+12', '12', False), ('9007199254740993.123400', '9007199254740993.123400', False),
            ('.5', '0.5', False), ('000.00', '0.00', False), ('(2.50)%', '-2.50', True),
        ]:
            with self.subTest(raw=raw):
                result = parse_number_literal(raw)
                self.assertEqual((result['raw'], result['status'], result['decimal'], result['percent']),
                                 (raw, 'number', decimal, percent))
        self.assertEqual(parse_number_literal('1.234,50', decimal_separator=',', grouping_separator='.')['decimal'], '1234.50')
        self.assertEqual(parse_number_literal('1\u202f234.50', grouping_separator='\u202f')['decimal'], '1234.50')

    def test_blank_markers_and_ambiguities_never_become_zero(self):
        for raw in ['', '  ', '—', '–', '-', '−']:
            result = parse_number_literal(raw)
            self.assertIsNone(result['decimal'])
            self.assertNotIn('reason', result)
        for raw in ['0.23)', '(12', '(12))', '(-12)', '12(a)', '$12', '12*', '1,23', '1 2',
                    'NaN', 'Infinity', '12%%', '(12%)', '1e3', '１２', '--', '− 12']:
            with self.subTest(raw=raw):
                result = parse_number_literal(raw)
                self.assertEqual(result['status'], 'unrecognized')
                self.assertIsNone(result['decimal'])
                self.assertTrue(result['diagnostics'])
                self.assertEqual(result['raw'], raw)
        self.assertEqual(parse_number_literal('1,234', grouping_separator=None)['status'], 'unrecognized')

    def test_invalid_configuration_and_nontext(self):
        with self.assertRaises(TypeError):
            parse_number_literal(12)
        with self.assertRaises(ValueError):
            parse_number_literal('12', decimal_separator=',', grouping_separator=',')


class SpanTests(unittest.TestCase):
    def test_multirow_header_and_body_preserve_cell_identities(self):
        groups = [[
            [{'cell_id': 'name', 'rowspan': '2'}, {'cell_id': 'group', 'colspan': '2'}],
            [{'cell_id': 'a'}, {'cell_id': 'b'}]],
            [[{'cell_id': 'label'}, {'cell_id': 'x'}, {'cell_id': 'y'}]]]
        original = deepcopy(groups)
        layout = table_span_layout(groups)
        self.assertEqual((layout['row_count'], layout['column_count']), (3, 3))
        cells = {p['cell_id']: p for p in layout['placements']}
        self.assertEqual((cells['a']['row'], cells['a']['column']), (1, 1))
        self.assertEqual((cells['label']['row'], cells['label']['column']), (2, 0))
        self.assertEqual((cells['name']['row_end'], cells['group']['column_end']), (2, 3))
        self.assertEqual(original, groups)

    def test_rowspan_zero_respects_actual_group_and_sparse_rows(self):
        layout = table_span_layout([[[{'cell_id': 'a', 'rowspan': 0}], [], [{'cell_id': 'b'}]],
                                    [[{'cell_id': 'c'}]]])
        self.assertEqual([(p['row'], p['row_end'], p['column']) for p in layout['placements']],
                         [(0, 3, 0), (2, 3, 1), (3, 4, 0)])

    def test_failures_do_not_repair_or_infer_financial_columns(self):
        for rows in [
            [[{'cell_id': 'a', 'rowspan': 2}]],
            [[{'cell_id': 'a', 'colspan': 0}]],
            [[{'cell_id': 'a', 'rowspan': True}]],
            [[{'cell_id': 'a', 'colspan': '-2'}]],
            [[{'cell_id': 'a'}, {'cell_id': 'a'}]],
            [[{'cell_id': 'a'}, {'cell_id': 'b', 'rowspan': 2}], [{'cell_id': 'c', 'colspan': 2}]],
        ]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                table_span_layout([rows])
        with self.assertRaises(ValueError):
            table_span_layout([[[{'cell_id': 'huge', 'colspan': 100_001}]]])
        self.assertEqual(table_span_layout([])['placements'], [])


if __name__ == '__main__':
    unittest.main()
