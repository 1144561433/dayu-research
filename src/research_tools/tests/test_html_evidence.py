"""Offline browser regression for source selection, deep-page geometry and failure reporting."""
from pathlib import Path
import tempfile
import unittest

from PIL import Image
from src.research_tools.artifacts import sha256_bytes
from src.research_tools.html_evidence import render_evidence


class HtmlEvidenceTests(unittest.TestCase):
    def setUp(self):
        workpapers = Path(__file__).resolve().parents[3] / 'orch/workpapers'
        workpapers.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix='html-evidence-test-', dir=workpapers)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'input.html'
        self.source.write_text('''<!DOCTYPE html><meta charset="utf-8">
        <style>table {border-collapse:collapse;width:600px} td,th {padding:12px;border:1px solid black}
        #hidden {display:none}</style><div style="height:12000px">Before</div>
        <table id="target"><tr><th>Label</th><th>Amount</th></tr>
        <tr><td>Alpha 中文</td><td id="amount">1,234</td></tr></table>
        <p id="hidden">Hidden 99</p><p class="dup">same</p><p class="dup">same</p>
        <div id="tall" style="height:13000px"><span>X</span></div>
        <img src="https://example.invalid/blocked.png">
        <script>document.querySelector('#amount').textContent='modified';</script>''')

    def plan(self, identity='ok', selector='#target', expected='Label Amount Alpha 中文 1,234', mark='#amount', text='1,234'):
        return {'id': identity, 'selector': selector, 'expected_text': expected,
                'marks': [{'selector': mark, 'expected_text': text}]}

    def test_transparent_parent_or_text_cannot_support_a_mark(self):
        self.source.write_text('<div id="a" style="opacity:0"><span>123</span></div>'
                               '<div id="b"><span><i style="opacity:0">123</i></span></div>')
        plans = [self.plan(key, '#'+key, '123', 'span', '123') for key in ('a','b')]
        plans[1]['marks'][0]['text'] = '123'
        result = render_evidence(self.source, plans, self.root / 'result')
        self.assertEqual([p['status'] for p in result['plans']], ['failed','failed'])

    def test_browser_selects_explicit_region_and_keeps_failures_pending(self):
        plans = [self.plan(), self.plan('wrong', text='9,999'),
                 self.plan('hidden', selector='#hidden', expected='Hidden 99'),
                 self.plan('duplicate', selector='.dup', expected='same'),
                 self.plan('missing', selector='#absent'),
                 self.plan('oversize', selector='#tall', expected='X', mark='span', text='X')]
        result = render_evidence(self.source, plans, self.root / 'result', scale=2)
        self.assertEqual(result['source']['sha256'], sha256_bytes(self.source.read_bytes()))
        self.assertEqual(result['blocked_requests'], ['https://example.invalid/blocked.png'])
        first, *failed = result['plans']
        self.assertEqual(first['status'], 'rendered_pending_review')
        self.assertEqual(first['visual_review'], 'pending')
        self.assertTrue(all(p['status'] == 'failed' for p in failed))
        x, y, right, bottom = first['marks'][0]['pixel_bounds']
        with Image.open(first['annotated']['path']) as picture:
            self.assertEqual(list(picture.size), first['dimensions_pixels'])
            self.assertLess(right, picture.width + 1)
            self.assertLess(bottom, picture.height + 1)
            self.assertEqual(picture.getpixel((int(x), int(y))), (224, 0, 0))
        self.assertEqual(self.source.read_text().count("textContent='modified'"), 1)
        with self.assertRaises(FileExistsError):
            render_evidence(self.source, plans, self.root / 'result')

    def test_invalid_input_and_changed_source_fail_before_browser(self):
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            render_evidence(self.source, [self.plan()], self.root / 'bad-hash', expected_sha256='0' * 64)
        with self.assertRaisesRegex(ValueError, 'unique'):
            render_evidence(self.source, [self.plan(), self.plan()], self.root / 'duplicate')
        self.assertFalse((self.root / 'bad-hash').exists())

    def test_text_marks_cross_inline_nodes_and_wrapped_lines_at_deep_offset(self):
        self.source.write_text('''<!DOCTYPE html><meta charset="utf-8">
        <style>p {font:20px monospace;width:220px} .hidden {display:none}</style>
        <div style="height:16000px">Before</div><section id="region">
        <p id="words">Intro: <span>Alpha <b>中文</b></span> and
        <em>Beta <span class="hidden">Alpha 中文 and Beta amount 123.4</span>amount</em>
        123.4. Ending.</p></section>''')
        expected = 'Intro: Alpha 中文 and Beta amount 123.4. Ending.'
        plan = {'id': 'text', 'selector': '#region', 'expected_text': expected,
                'marks': [{'selector': '#words', 'expected_text': expected,
                           'text': 'Alpha 中文 and Beta amount 123.4'}]}
        result = render_evidence(self.source, [plan], self.root / 'text-result', scale=2)
        first = result['plans'][0]
        self.assertEqual(first['status'], 'rendered_pending_review', first)
        rects = first['marks'][0]['pixel_rects']
        self.assertGreater(len(rects), 2)
        self.assertGreater(len({round(r[1]) for r in rects}), 1)
        with Image.open(first['annotated']['path']) as picture:
            for x, y, right, bottom in rects:
                self.assertGreaterEqual(x, -1)
                self.assertLess(right, picture.width + 1)
                self.assertLess(bottom, picture.height + 1)
                self.assertEqual(picture.getpixel((int(x), int(y))), (224, 0, 0))
        self.assertNotIn('pixel_bounds', first['marks'][0])

    def test_text_marks_reject_ambiguity_missing_and_unmapped_layout(self):
        self.source.write_text('''<!DOCTYPE html><section id="region">
        <p id="duplicates">100 and 100</p><p id="spaced">12 34</p>
        <p id="hidden">Visible<span style="display:none">secret</span></p>
        <div id="blocks"><p>Alpha</p><p>Beta</p></div></section>''')
        def plan(identity, selector, expected, text):
            return {'id': identity, 'selector': '#region',
                    'expected_text': '100 and 100 12 34 Visible Alpha Beta',
                    'marks': [{'selector': selector, 'expected_text': expected, 'text': text}]}
        plans = [plan('duplicate', '#duplicates', '100 and 100', '100'),
                 plan('missing', '#spaced', '12 34', '1234'),
                 plan('hidden', '#hidden', 'Visible', 'secret'),
                 plan('layout', '#blocks', 'Alpha Beta', 'Alpha Beta'),
                 plan('ok', '#duplicates', '100 and 100', '100 and 100')]
        result = render_evidence(self.source, plans, self.root / 'text-failures')
        for entry, message in zip(result['plans'], ['ambiguous', 'missing', 'missing', 'narrower']):
            self.assertEqual(entry['status'], 'failed', entry)
            self.assertIn(message, entry['error'])
        self.assertEqual(result['plans'][-1]['status'], 'rendered_pending_review')
        for invalid in (' ', 123, None):
            plans[0]['marks'][0]['text'] = invalid
            with self.assertRaisesRegex(ValueError, 'nonempty string'):
                render_evidence(self.source, plans, self.root / 'invalid-text')
        self.assertFalse((self.root / 'invalid-text').exists())

    def test_short_fractional_pixel_region_accepts_browser_edge_rounding(self):
        self.source.write_text('''<!DOCTYPE html><div style="height:12000.53px"></div>
        <div id="region" style="font:12px/16px monospace;width:800px">
        <span>Amount 123</span></div>''')
        plan = self.plan(selector='#region', expected='Amount 123', mark='span', text='Amount 123')
        plan['marks'][0]['text'] = '123'
        first = render_evidence(self.source, [plan], self.root/'rounding')['plans'][0]
        self.assertEqual(first['status'], 'rendered_pending_review', first)
        self.assertEqual(first['dimensions_pixels'][1], 17)
