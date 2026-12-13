"""Format mechanics only; no company taxonomy or financial selection."""
from pathlib import Path
import tempfile
import unittest

from src.research_tools.xbrl import read_facts, XBRLI, IX, XSI


class XbrlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def read(self, body, inline=True, filename='source.html', **kwargs):
        namespaces = (f'xmlns:x="{XBRLI}" xmlns:i="http://www.xbrl.org/2013/inlineXBRL" '
                      f'xmlns:n="{XSI}" xmlns:t="urn:synthetic" '
                      'xmlns:r="http://www.xbrl.org/inlineXBRL/transformation/2020-02-12"')
        resources = ('<x:context id="c"><x:entity><x:identifier scheme="test">entity</x:identifier>'
                     '</x:entity><x:period><x:startDate>2024-01-01</x:startDate><x:endDate>2024-06-30</x:endDate>'
                     '</x:period></x:context><x:unit id="u"><x:measure>t:currency</x:measure></x:unit>')
        content = (f'<html {namespaces}><body>{resources}{body}</body></html>' if inline else
                   f'<x:xbrl {namespaces}>{resources}{body}</x:xbrl>')
        path = self.root / filename
        path.write_text(content)
        return read_facts(path, source_format='ixbrl' if inline else 'xbrl', **kwargs)

    def test_unmarked_text_and_ambiguous_sign(self):
        text='<i:nonNumeric name="t:Label" contextRef="c">投资额</i:nonNumeric>'
        with self.assertRaisesRegex(ValueError,"encoding"):
            self.read(text)
        self.assertEqual(self.read(text,encoding='utf-8')['facts'][0]['value'],'投资额')
        fact=self.read('<i:nonFraction name="t:Amount" contextRef="c" unitRef="u" sign="-">-5</i:nonFraction>')['facts'][0]
        self.assertIn('conflicting_sign',fact['diagnostics'])
        self.assertEqual(self.read('<t:Amount contextRef="c" unitRef="u">-5</t:Amount>',inline=False)['facts'][0]['value'],'-5')

    def test_inline_numeric_sign_scale_context_and_unit(self):
        result = self.read('<i:nonFraction id="f1" name="t:Amount" contextRef="c" unitRef="u" '
                           'format="r:num-dot-decimal" scale="3" sign="-">1,234.50</i:nonFraction>')
        fact = result['facts'][0]
        self.assertEqual(fact['value'], '-1234500')
        self.assertEqual(fact['name_expanded'], '{urn:synthetic}Amount')
        self.assertEqual(fact['literal_text'], '1,234.50')
        self.assertEqual(fact['diagnostics'], [])
        self.assertEqual(result['contexts'][0]['period'][1]['text'], '2024-06-30')
        self.assertEqual(result['units'][0]['measures'][0]['expanded'], '{urn:synthetic}currency')
        self.assertEqual(fact['key']['source_sha256'], result['source']['sha256'])

    def test_xml_decimal_precision_and_source_local_identity(self):
        body = '<t:Amount id="f1" contextRef="c" unitRef="u" decimals="INF">123456789012345678901234567890.123</t:Amount>'
        one = self.read(body, inline=False, filename='one.xml')
        two = self.read(body.replace('890.123', '891.123'), inline=False, filename='two.xml')
        self.assertEqual(one['facts'][0]['value'], '123456789012345678901234567890.123')
        self.assertNotEqual(one['facts'][0]['key'], two['facts'][0]['key'])
        self.assertEqual(one['facts'][0]['key']['local_id'], two['facts'][0]['key']['local_id'])

    def test_continuation_order_exclusion_and_missing_chain(self):
        result = self.read('<i:nonNumeric name="t:Text" contextRef="c" continuedAt="a">First<i:exclude>omit</i:exclude> tail</i:nonNumeric>'
                           '<i:continuation id="a" continuedAt="b"> second</i:continuation>'
                           '<i:continuation id="b"> third</i:continuation>')
        fact = result['facts'][0]
        self.assertEqual(fact['value'], 'First tail second third')
        self.assertEqual([x['local_id'] for x in fact['continuation_nodes']], ['a', 'b'])
        self.assertIn('omit', fact['literal_text'])
        broken = self.read('<i:nonNumeric name="t:Text" contextRef="c" continuedAt="absent">First</i:nonNumeric>')['facts'][0]
        self.assertIsNone(broken['value'])
        self.assertIn('missing_or_ambiguous_continuation', broken['diagnostics'])

    def test_cycles_duplicates_nil_and_unsupported_do_not_select_winner(self):
        result = self.read('<i:nonNumeric id="a" name="t:Text" contextRef="c" continuedAt="b">A</i:nonNumeric>'
                           '<i:continuation id="b" continuedAt="b">B</i:continuation>'
                           '<i:nonFraction id="dup" name="t:Amount" contextRef="c" unitRef="u" n:nil="true"></i:nonFraction>'
                           '<i:nonFraction id="dup" name="t:Amount" contextRef="missing" unitRef="u" format="r:unknown">7</i:nonFraction>')
        self.assertIn('continuation_cycle', result['facts'][0]['diagnostics'])
        self.assertEqual(result['facts'][1]['value_kind'], 'nil')
        self.assertIn('duplicate_local_id', result['facts'][1]['diagnostics'])
        self.assertEqual(result['facts'][2]['value_kind'], 'unsupported')
        self.assertIn('missing_or_ambiguous_contextRef', result['facts'][2]['diagnostics'])
        self.assertEqual(len(result['facts']), 3)

    def test_unsupported_literal_never_guesses_punctuation_or_missing_unit(self):
        for content in ['(1,234)', '1,23', '1−2', 'NaN']:
            fact = self.read(f'<i:nonFraction name="t:A" contextRef="c" format="r:num-dot-decimal">{content}</i:nonFraction>',encoding="utf-8")['facts'][0]
            self.assertIsNone(fact['value'])
            self.assertIn('missing_unitRef', fact['diagnostics'])
        fact = self.read('<i:nonFraction name="t:A" contextRef="c" unitRef="u" scale="1.5">1</i:nonFraction>')['facts'][0]
        self.assertIn('invalid_scale', fact['diagnostics'])

    def test_prefix_case_does_not_change_concept_or_make_an_unsupported_transform_zero(self):
        fact = self.read('<div xmlns:f="urn:other"><i:nonFraction name="t:Num" contextRef="c" unitRef="u" '
                         'xmlns:T="urn:wrong" xmlns:F="http://www.xbrl.org/inlineXBRL/transformation/2020-02-12" '
                         'format="f:fixed-zero">23</i:nonFraction></div>')['facts'][0]
        self.assertEqual(fact['name_expanded'], '{urn:synthetic}Num')
        self.assertIsNone(fact['value'])
        self.assertIn('unsupported_transform_namespace', fact['diagnostics'])

    def test_comma_decimal_and_escaped_text(self):
        result = self.read('<i:nonFraction name="t:A" contextRef="c" unitRef="u" '
                           'format="r:num-comma-decimal">1.234,50</i:nonFraction>'
                           '<i:nonNumeric name="t:B" contextRef="c" escape="true"><b>markup</b></i:nonNumeric>')
        self.assertEqual(result['facts'][0]['value'], '1234.50')
        escaped = result['facts'][1]
        self.assertIsNone(escaped['value'])
        self.assertIn('escaped_nonnumeric_unsupported', escaped['diagnostics'])
        self.assertIn('<b>markup</b>', escaped['parsed_markup'])

    def test_fraction_components_never_become_concatenated_decimal(self):
        bodies = [(False, '<t:Ratio contextRef="c" unitRef="u"><x:numerator>1</x:numerator>'
                          '<x:denominator>2</x:denominator></t:Ratio>'),
                  (True, '<i:fraction name="t:Ratio" contextRef="c" unitRef="u">'
                         '<i:numerator>1</i:numerator><i:denominator>2</i:denominator></i:fraction>')]
        for inline, body in bodies:
            with self.subTest(inline=inline):
                fact = self.read(body, inline=inline)['facts'][0]
                self.assertIsNone(fact['value'])
                self.assertEqual(fact['value_kind'], 'unsupported')
                self.assertEqual(fact['status'], 'diagnostics_present')
                self.assertIn('fraction_unsupported', fact['diagnostics'])
                self.assertIn('numerator>1', fact['parsed_markup'])
                self.assertIn('denominator>2', fact['parsed_markup'])

    def test_hash_and_entity_policy(self):
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.read('<p>no facts</p>', expected_sha256='0' * 64)
        path = self.root / 'dtd.xml'
        path.write_text(f'<!DOCTYPE x:xbrl [<!ENTITY test SYSTEM "file:///etc/hosts">]><x:xbrl xmlns:x="{XBRLI}">&test;</x:xbrl>')
        with self.assertRaisesRegex(ValueError, 'DTD'):
            read_facts(path, source_format='xbrl')
        path.write_text('<XBRL><html xmlns:i="http://www.xbrl.org/2013/inlineXBRL"><body></body></html></XBRL>')
        with self.assertRaisesRegex(ValueError, 'wrapper'):
            read_facts(path, source_format='ixbrl')
