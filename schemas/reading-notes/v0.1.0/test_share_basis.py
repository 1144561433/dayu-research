"""Behavior tests for split basis, original-data preservation and cutoff boundaries."""
import copy
from contextlib import redirect_stdout, redirect_stderr
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('share_basis', HERE / 'share_basis.py')
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
freeze_spec = importlib.util.spec_from_file_location('split_freeze', HERE.parents[1] / 'frozen_records.py')
freeze = importlib.util.module_from_spec(freeze_spec)
freeze_spec.loader.exec_module(freeze)


class ShareBasisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.packet = reader.validator.load_json(HERE / 'examples/original.json')
        self.packet['source']['published_at'] = '2024-03-01'
        self.record = self.packet['records'][0]
        self.record.update(label='Weighted average basic shares', freeze=True,
                           value={'kind': 'decimal', 'raw': '2.5', 'decimal': '2.5'})
        self.record['context'].update(unit='shares', scale='millions', currency=None)
        self.basis = {'kind': 'company_disclosure', 'text': 'Fictional 25-for-1 split.',
                      'reference': 'Fictional issuer / 2025 report / stock split note'}
        self.note = {
            'id': 'fictional-shares', 'category': '其他使用限制', 'freeze': True,
            'record_ids': [self.record['id']], 'source_ids': [],
            'summary': 'Fictional stock split; actual figures are not company data.',
            'scope': 'Ordinary shares; complete events from 2020 through 2026-10-28.',
            'basis': [self.basis],
            'share_basis': {
                'security_id': 'ordinary', 'coverage_start': '2020-01-01',
                'coverage_end': '2026-10-28', 'known_by': '2026-10-28',
                'events': [{'id': 'split', 'effective_date': '2025-04-01',
                            'new_shares': 25, 'old_shares': 1, 'basis': [self.basis]}],
                'bindings': [{'record_id': self.record['id'], 'measure': 'shares',
                              'reflected_event_ids': []}],
            },
        }
        self.notes = {'schema_version': '0.1.0', 'kind': 'reading_notes',
                      'subject': self.packet['subject'], 'covered_sources': [],
                      'notes': [self.note], 'source_availability': []}
        self.packet_path = Path(self.tmp.name) / 'financial.json'
        self.notes_path = Path(self.tmp.name) / 'notes.json'
        self.sync()

    def sync(self):
        self.packet_path.write_text(json.dumps(self.packet))
        self.notes['covered_sources'] = [{
            'source_id': self.packet['source']['id'],
            'content_sha256': hashlib.sha256(self.packet_path.read_bytes()).hexdigest()}]
        self.notes_path.write_text(json.dumps(self.notes))

    def errors(self):
        return reader.validator.validate_package(self.notes, [self.packet_path])

    def convert(self, **kwargs):
        return reader.convert_record(self.record, self.note, kwargs.pop('as_of', '2026-10-28'), **kwargs)

    def cli(self, as_of='2026-10-28', timezone=None):
        out, err = io.StringIO(), io.StringIO()
        args = [str(self.notes_path), '--data-files', str(self.packet_path),
                '--record-id', self.record['id'], '--as-of', as_of]
        if timezone is not None:
            args.extend(['--timezone', timezone])
        with redirect_stdout(out), redirect_stderr(err):
            code = reader.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_exact_json_integers_with_decimal_notation_in_both_directions(self):
        share = self.note['share_basis']
        share['events'][0].update(new_shares=25.0, old_shares=1.0)
        self.sync()
        self.assertEqual([], self.errors())
        self.assertEqual('62.5', self.convert()['decimal'])
        share['bindings'][0]['reflected_event_ids'] = ['split']
        self.assertEqual('0.1', self.convert(basis_date='2024-12-31')['decimal'])
        share['events'][0]['old_shares'] = 1.2
        with self.assertRaises(ValueError):
            self.convert(basis_date='2024-12-31')

    def test_shares_in_millions_preserve_scale_period_and_frozen_inputs(self):
        before = [p.read_bytes() for p in (self.packet_path, self.notes_path)]
        self.assertEqual([], self.errors())
        code, out, err = self.cli()
        self.assertEqual(0, code, err)
        result = json.loads(out)
        self.assertEqual('62.5', result['decimal'])
        self.assertEqual('millions', result['context']['scale'])
        self.assertEqual('FY2023', result['context']['period']['label'])
        self.assertEqual('derived', result['origin'])
        self.assertEqual(before, [p.read_bytes() for p in (self.packet_path, self.notes_path)])

    def test_rfc3339_lowercase_publication_keeps_cutoff_semantics(self):
        self.packet['source']['published_at'] = '2026-10-27t18:00:00z'
        self.sync()
        self.assertEqual([], self.errors())
        code, out, err = self.cli(as_of='2026-10-28')
        self.assertEqual(0, code, err)
        self.assertEqual('62.5', json.loads(out)['decimal'])
        code, _, err = self.cli(as_of='2026-10-27')
        self.assertEqual(1, code)
        self.assertIn('截止日前公开', err)

    def test_old_eps_and_reported_recast_are_not_adjusted_twice(self):
        self.record.update(label='Basic EPS', value={'kind': 'decimal', 'raw': '10.07', 'decimal': '10.07'})
        self.record['context'].update(unit='USD per share', scale='1', currency='USD')
        binding = self.note['share_basis']['bindings'][0]
        binding['measure'] = 'per_share'
        result = self.convert()
        self.assertEqual('0.4028', result['decimal'])
        self.assertEqual('derived', result['origin'])
        self.record['value'] = {'kind': 'decimal', 'raw': '0.40', 'decimal': '0.40'}
        binding['reflected_event_ids'] = ['split']
        result = self.convert()
        self.assertEqual('0.40', result['decimal'])
        self.assertEqual('source', result['origin'])
        self.assertEqual([], result['added_event_ids'])

    def test_multiple_split_and_reverse_split_and_historical_basis(self):
        share = self.note['share_basis']
        share['events'].append({'id': 'reverse', 'effective_date': '2026-01-01',
                                'new_shares': 1, 'old_shares': 5, 'basis': [self.basis]})
        self.assertEqual([], self.errors())
        self.assertEqual('12.5', self.convert()['decimal'])
        self.record['value'] = {'kind': 'decimal', 'raw': '62.5', 'decimal': '62.5'}
        share['bindings'][0]['reflected_event_ids'] = ['split']
        self.assertEqual('12.5', self.convert()['decimal'])
        historical = self.convert(basis_date='2024-12-31')
        self.assertEqual('2.5', historical['decimal'])
        self.assertEqual(['split'], historical['reversed_event_ids'])

    def test_later_actual_period_can_use_earlier_share_basis(self):
        self.record['context']['period'] = {'label': 'FY2025', 'start': '2025-01-01', 'end': '2025-12-31'}
        self.note['share_basis']['bindings'][0]['reflected_event_ids'] = ['split']
        self.record['value'] = {'kind': 'decimal', 'raw': '100', 'decimal': '100'}
        result = self.convert(basis_date='2024-12-31')
        self.assertEqual('4', result['decimal'])
        self.assertEqual('2025-12-31', result['context']['period']['end'])
        self.assertEqual('2024-12-31', result['share_basis_date'])
        self.assertEqual('derived', result['origin'])
        self.note['share_basis']['coverage_end'] = '2025-06-30'
        with self.assertRaisesRegex(ValueError, '事件覆盖'):
            self.convert(basis_date='2024-12-31')

    def test_unknown_basis_missing_value_or_unknown_unit_never_become_zero(self):
        self.note['share_basis']['bindings'][0]['reflected_event_ids'] = None
        self.assertEqual([], self.errors())
        with self.assertRaisesRegex(ValueError, '未核定'):
            self.convert()
        self.note['share_basis']['bindings'][0]['reflected_event_ids'] = []
        self.record['value'] = {'kind': 'missing', 'raw': '—', 'reason': 'unknown'}
        with self.assertRaisesRegex(ValueError, '非数值'):
            self.convert()
        self.record['value'] = {'kind': 'decimal', 'raw': '2.5', 'decimal': '2.5'}
        self.record['context']['scale'] = None
        with self.assertRaisesRegex(ValueError, '数量级未知'):
            self.convert()

    def test_coverage_and_evidence_cutoff_are_enforced(self):
        for kwargs, message in [({'as_of': '2026-10-29'}, '超出已核'),
                                ({'as_of': '2026-10-27'}, '必要证据'),
                                ({'basis_date': '2026-10-29'}, '晚于信息截止日'),
                                ({'basis_date': '2019-12-31'}, '超出已核')]:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, message):
                self.convert(**kwargs)

    def test_explicit_scale_preserves_original_context_and_only_applies_share_events(self):
        self.record['context']['scale'] = None
        before = json.dumps(self.record, sort_keys=True)
        conversion = {'reported_scale': None, 'factor': '1000000', 'basis': '合成原文百万单位'}
        for measure, expected in [('shares', '62.5'), ('per_share', '0.1')]:
            self.note['share_basis']['bindings'][0]['measure'] = measure
            with self.subTest(measure=measure):
                result = self.convert(scale_conversion=conversion)
                self.assertEqual(result['decimal'], expected)
                self.assertIsNone(result['context']['scale'])
                self.assertEqual(result['scale_conversion'], conversion)
        self.assertEqual(json.dumps(self.record, sort_keys=True), before)
        self.note['share_basis']['bindings'][0]['measure'] = 'shares'
        self.note['share_basis']['events'].append({'id': 'reverse', 'effective_date': '2026-01-01',
            'new_shares': 1, 'old_shares': 5, 'basis': [self.basis]})
        self.assertEqual(self.convert(scale_conversion=conversion)['decimal'], '12.5')
        self.assertEqual(self.convert(scale_conversion=conversion, basis_date='2024-12-31')['decimal'], '2.5')

    def test_explicit_scale_requires_matching_source_evidence_and_valid_factor(self):
        self.record['context']['scale'] = None
        for conversion in ({'factor': '1', 'basis': '合成依据'},
                           {'reported_scale': '1', 'factor': '1', 'basis': '错原值'},
                           {'reported_scale': None, 'factor': '1', 'basis': ' '},
                           *({'reported_scale': None, 'factor': f, 'basis': '合成依据'}
                             for f in ('0', '-1', 'NaN', 'Infinity', 'unknown', None))):
            with self.subTest(conversion=conversion), self.assertRaises(ValueError):
                self.convert(scale_conversion=conversion)
        self.record['context']['unit'] = None
        with self.assertRaisesRegex(ValueError, '原单位'):
            self.convert(scale_conversion={'reported_scale': None, 'factor': '1', 'basis': '仅数量级'})

    def test_source_publication_and_local_timezone_cutoff(self):
        self.packet['source']['published_at'] = '2026-10-28T23:00:00Z'
        self.sync()
        code, out, err = self.cli()
        self.assertEqual(1, code)
        self.assertEqual('', out)
        self.assertIn('截止日前公开', err)
        self.packet['source']['published_at'] = None
        self.notes['source_availability'] = [{'source_id': self.packet['source']['id'],
                                             'public_by': '2026-10-28', 'basis': [self.basis]}]
        self.sync()
        self.assertEqual(0, self.cli()[0])

    def test_actual_instant_and_incomplete_period_boundaries(self):
        self.record['context']['period'] = {'label': 'Actual instant',
                                            'instant': '2026-10-28T23:00:00Z'}
        with self.assertRaisesRegex(ValueError, '晚于信息截止日'):
            self.convert()
        self.record['context']['period']['instant'] = '2026-10-28T15:00:00Z'
        self.assertEqual('62.5', self.convert()['decimal'])
        for period, message in [
            ({'label': 'Unknown end', 'start': '2023-01-01'}, '不完整'),
            ({'label': 'Unknown start', 'end': '2023-12-31'}, '不完整'),
            ({'label': 'Inverted', 'start': '2023-12-31', 'end': '2023-01-01'}, '倒置'),
            ({'label': 'Ambiguous', 'start': '2023-01-01', 'instant': '2023-12-31'}, '同时'),
        ]:
            self.record['context']['period'] = period
            with self.subTest(period=period), self.assertRaisesRegex(ValueError, message):
                self.convert()

    def test_explicit_timezone_controls_source_publication(self):
        for published, zone, expected in [
            ('2026-10-28T20:00:00-04:00', 'America/New_York', 0),
            ('2026-10-28T20:00:00-04:00', None, 1),
            ('2026-10-29T00:30:00+09:00', 'Asia/Tokyo', 1),
            ('2026-10-29T00:30:00+09:00', None, 0),
        ]:
            with self.subTest(published=published, timezone=zone):
                self.packet['source']['published_at'] = published
                self.sync()
                before = [p.read_bytes() for p in (self.packet_path, self.notes_path)]
                code, out, err = self.cli(timezone=zone)
                self.assertEqual(expected, code, err)
                if code == 0:
                    result = json.loads(out)
                    self.assertEqual(zone or 'Asia/Shanghai', result['information_timezone'])
                    self.assertEqual(published, result['source']['published_at'])
                else:
                    self.assertEqual('', out)
                    self.assertIn('截止日前公开', err)
                self.assertEqual(before, [p.read_bytes() for p in (self.packet_path, self.notes_path)])

    def test_explicit_timezone_also_controls_actual_instant(self):
        for instant, zone, expected in [
            ('2026-10-28T20:00:00-04:00', 'America/New_York', 0),
            ('2026-10-28T20:00:00-04:00', None, 1),
            ('2026-10-29T00:30:00+09:00', 'Asia/Tokyo', 1),
            ('2026-10-29T00:30:00+09:00', None, 0),
        ]:
            with self.subTest(instant=instant, timezone=zone):
                self.record['context']['period'] = {'label': 'Actual instant', 'instant': instant}
                self.sync()
                code, out, err = self.cli(timezone=zone)
                self.assertEqual(expected, code, err)
                if code == 0:
                    self.assertEqual(instant, json.loads(out)['context']['period']['instant'])
                else:
                    self.assertEqual('', out)
                    self.assertIn('实际期间晚于', err)

    def test_date_only_evidence_and_events_do_not_shift_with_timezone(self):
        self.packet['source']['published_at'] = None
        self.notes['source_availability'] = [{'source_id': self.packet['source']['id'],
                                             'public_by': '2026-10-28', 'basis': [self.basis]}]
        self.note['share_basis']['events'][0]['effective_date'] = '2026-10-28'
        self.sync()
        for zone in ('America/New_York', 'Asia/Tokyo'):
            with self.subTest(timezone=zone):
                code, out, err = self.cli(timezone=zone)
                self.assertEqual(0, code, err)
                self.assertEqual('62.5', json.loads(out)['decimal'])
                self.assertEqual(['split'], json.loads(out)['added_event_ids'])
                self.assertEqual('2026-10-28', reader.public_day('2026-10-28', zone).isoformat())
                self.assertEqual([], self.convert(basis_date='2026-10-27', timezone=zone)['added_event_ids'])
        self.note['share_basis']['known_by'] = '2026-10-29'
        with self.assertRaisesRegex(ValueError, '必要证据'):
            self.convert(timezone='America/New_York')

    def test_invalid_timezone_is_rejected_even_for_date_only_inputs(self):
        code, out, err = self.cli(timezone='Invalid/Timezone')
        self.assertEqual(1, code)
        self.assertEqual('', out)
        self.assertIn('Invalid/Timezone', err)
        with self.assertRaises((KeyError, ValueError)):
            self.convert(timezone='Invalid/Timezone')

    def test_invalid_event_chain_and_duplicate_binding_are_rejected(self):
        original = copy.deepcopy(self.note)
        for mutation, expected in [
            (lambda s: s['events'][0].update(new_shares=0), 'minimum'),
            (lambda s: s['events'][0].update(new_shares=1), '比例不得'),
            (lambda s: s['bindings'][0].update(reflected_event_ids=['missing']), '未知事件'),
            (lambda s: s['bindings'].append(copy.deepcopy(s['bindings'][0])), '重复绑定'),
            (lambda s: s.update(coverage_end='2019-01-01'), '倒置'),
        ]:
            self.notes['notes'][0] = self.note = copy.deepcopy(original)
            mutation(self.note['share_basis'])
            with self.subTest(expected=expected):
                self.assertIn(expected, '\n'.join(self.errors()))
        self.notes['notes'][0] = self.note = copy.deepcopy(original)
        share = self.note['share_basis']
        share['events'].append({'id': 'later', 'effective_date': '2026-01-01',
                                'new_shares': 2, 'old_shares': 1, 'basis': [self.basis]})
        share['bindings'][0]['reflected_event_ids'] = ['later']
        self.assertIn('遗漏较早', '\n'.join(self.errors()))

    def test_currency_amount_is_not_transformed_without_explicit_binding(self):
        self.notes['notes'] = []
        self.sync()
        code, out, err = self.cli()
        self.assertEqual(1, code)
        self.assertEqual('', out)
        self.assertIn('缺少唯一适用', err)

    def test_coverage_hash_change_and_frozen_note_modification_are_rejected(self):
        self.packet_path.write_text(self.packet_path.read_text() + '\n')
        self.assertIn('内容已变化', '\n'.join(self.errors()))
        candidate = copy.deepcopy(self.notes)
        candidate['notes'][0]['share_basis']['events'][0]['new_shares'] = 30
        with self.assertRaisesRegex(ValueError, '须用户明确指令'):
            freeze.check_update(self.notes, candidate)

    def test_nonterminating_decimal_keeps_exact_result(self):
        self.note['share_basis']['events'][0].update(new_shares=1, old_shares=3)
        result = self.convert()
        self.assertEqual({'numerator': '5', 'denominator': '6'}, result['exact_result'])
        self.assertTrue(result['decimal_rounded'])


if __name__ == '__main__':
    unittest.main()
