"""Independent Raw admission cases, using only fictional temporary data."""
import copy
import json
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import raw_admission as admission
import publication

HERE = Path(__file__).resolve().parent


def review_for(packets, notes=None):
    """Test-only approval constructor; never usable as real financial approval."""
    rows = []
    for packet in packets:
        for record in packet['records']:
            limits = [{'note_id': n['id'], 'note_sha256': admission.digest(n)}
                      for n in (notes or {}).get('notes', [])
                      if n['category'] is not None and record['id'] in n['record_ids']]
            rows.append({'id': record['id'], 'category': 'use_limited' if limits else 'uncontested',
                         'disposition': 'save', 'record_sha256': admission.raw_digest(packet, record),
                         'approval_ref': '虚构用户批准，仅合成验证', 'limitations': limits})
    return {'schema_version': '1.0', 'kind': 'raw_admission',
            'subject_id': packets[0]['subject']['id'], 'review_ref': '虚构分类核查', 'records': rows,
            'source_roles': {p['source']['id']: {'role': 'excluded' if p['source']['source_type'] in
                {'user_input', 'third_party', 'derived'} else 'reported',
                'basis': '虚构来源核定', 'source_sha256': admission.common.raw_source_digest(p)} for p in packets}}


def inputs():
    packet = admission.load_json(HERE / 'research-data/v0.2.0/examples/minimal.json')
    packet['subject']['name'] = '虚构主体'
    packet['source']['source_type'] = 'company_filing'
    record = packet['records'][0]
    record['context'] = {'period': {'label': 'FY2024', 'start': '2024-01-01', 'end': '2024-12-31'},
                         'unit': 'USD', 'scale': '1', 'currency': 'USD'}
    return packet, review_for([packet])


def notes_for(packet):
    return {'schema_version': '0.1.0', 'kind': 'reading_notes', 'subject': packet['subject'],
            'covered_sources': [{'source_id': packet['source']['id'], 'content_sha256': '0' * 64}],
            'source_availability': [], 'notes': [{
                'id': 'N1', 'category': '其它未解释披露差异',
                'record_ids': [packet['records'][0]['id']], 'source_ids': [],
                'scope': '本条虚构记录', 'summary': '原值已核实，跨报差额未解释',
                'basis': [{'kind': 'review_conclusion', 'text': '虚构原文核验', 'reference': '虚构证据'}]}]}


class RawAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.raw, self.review = inputs()
        self.entry = self.review['records'][0]
        self.notes = None

    def check(self):
        return admission.check([self.raw], self.review, self.notes)

    def limited(self):
        self.notes = notes_for(self.raw)
        self.entry.update(category='use_limited', limitations=[{
            'note_id': 'N1', 'note_sha256': admission.digest(self.notes['notes'][0])}])

    def test_uncontested_readonly_and_all_four_limits_are_eligible(self):
        before = copy.deepcopy(self.raw)
        self.assertEqual(1, self.check()['admitted_count'])
        self.limited()
        for category in sorted(admission.LIMITATIONS):
            self.notes['notes'][0]['category'] = category
            self.entry['limitations'][0]['note_sha256'] = admission.digest(self.notes['notes'][0])
            with self.subTest(category=category):
                self.assertEqual(1, self.check()['admitted_count'])
        self.assertEqual(self.raw, before)

    def test_blanket_approval_does_not_allow_pending_or_excluded(self):
        self.entry['category'] = 'pending'
        with self.assertRaisesRegex(ValueError, '待判断事项禁止'):
            self.check()
        self.entry['category'] = 'uncontested'
        for disposition in ('hold', 'exclude'):
            self.entry['disposition'] = disposition
            with self.subTest(disposition=disposition), self.assertRaisesRegex(ValueError, '暂缓或排除'):
                self.check()

    def test_partial_admission_keeps_pending_outside_actual_collection(self):
        held = copy.deepcopy(self.entry)
        held.update(id='data_00000000-0000-4000-8000-000000000999', category='pending',
                    disposition='hold', record_sha256=None, approval_ref=None)
        self.review['records'].append(held)
        receipt = self.check()
        self.assertEqual((2, 1), (receipt['reviewed_count'], receipt['admitted_count']))

    def test_empty_packet_after_full_withdrawal(self):
        self.raw['records'] = []
        self.entry.update(category='pending', disposition='hold', approval_ref=None)
        self.assertEqual(0, self.check()['admitted_count'])

    def test_no_approval_or_missing_review_rejected(self):
        self.entry['approval_ref'] = None
        with self.assertRaisesRegex(ValueError, '批准入口'):
            self.check()
        self.review['records'] = []
        with self.assertRaisesRegex(ValueError, '缺入库资格'):
            self.check()

    def test_duplicate_review_ids_and_actual_ids_rejected(self):
        self.review['records'].append(copy.deepcopy(self.entry))
        with self.assertRaisesRegex(ValueError, '条目重复'):
            self.check()
        self.review['records'].pop()
        self.raw['records'].append(copy.deepcopy(self.raw['records'][0]))
        with self.assertRaisesRegex(ValueError, '重复记录'):
            self.check()

    def test_approved_save_scope_cannot_silently_lose_a_record(self):
        self.raw['records'] = []
        with self.assertRaisesRegex(ValueError, '漏存或多存'):
            self.check()

    def test_value_context_and_source_are_bound(self):
        for change in ('value', 'period', 'unit', 'source', 'freeze'):
            self.raw, self.review = inputs()
            record = self.raw['records'][0]
            if change == 'value':
                record['value'].update(raw='99', decimal='99')
            elif change == 'period':
                record['context']['period']['end'] = '2024-12-30'
            elif change == 'unit':
                record['context']['currency'] = 'HKD'
            elif change == 'source':
                self.raw['source']['title'] = '另一来源'
            else:
                record['freeze'] = True
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, '核定.*版本'):
                self.check()

    def test_subject_mismatch_rejected(self):
        self.review['subject_id'] = 'entity_00000000-0000-4000-8000-000000000999'
        with self.assertRaisesRegex(ValueError, '主体不符'):
            self.check()

    def test_limitations_cannot_be_omitted_or_replaced_by_other_record(self):
        self.limited()
        note = self.notes['notes'][0]
        self.notes = None
        with self.assertRaisesRegex(ValueError, '缺少正式四类'):
            self.check()
        self.notes = notes_for(self.raw)
        self.notes['notes'][0]['record_ids'] = ['data_00000000-0000-4000-8000-000000000999']
        with self.assertRaisesRegex(ValueError, '不适用于'):
            self.check()
        self.notes['notes'][0] = note
        self.notes['notes'][0]['summary'] = 'changed'
        with self.assertRaisesRegex(ValueError, '附注与核定版本'):
            self.check()

    def test_record_limitation_cannot_be_renamed_uncontested(self):
        self.limited()
        self.entry.update(category='uncontested', limitations=[])
        with self.assertRaisesRegex(ValueError, '未完整承接'):
            self.check()

    def test_multiple_limits_and_source_scope(self):
        self.limited()
        note2 = copy.deepcopy(self.notes['notes'][0])
        note2.update(id='N2', category='有重大影响的其他使用限制', record_ids=[],
                     source_ids=[self.raw['source']['id']])
        self.notes['notes'].append(note2)
        self.entry['limitations'].append({'note_id': 'N2', 'note_sha256': admission.digest(note2)})
        self.check()
        # An explicit other-record scope cannot be expanded using its source ID.
        note2['record_ids'] = ['data_00000000-0000-4000-8000-000000000999']
        with self.assertRaisesRegex(ValueError, '不适用于'):
            self.check()

    def test_source_context_does_not_automatically_reclassify_all_records(self):
        self.notes = notes_for(self.raw)
        self.notes['notes'][0].update(record_ids=[], source_ids=[self.raw['source']['id']])
        self.check()

    def test_invalid_or_duplicate_limitations_are_rejected(self):
        self.limited()
        self.notes['notes'][0]['category'] = None
        with self.assertRaisesRegex(ValueError, '缺少正式四类'):
            self.check()
        self.limited()
        self.entry['limitations'] *= 2
        with self.assertRaisesRegex(ValueError, '引用重复'):
            self.check()

    def test_source_roles_are_complete_explicit_and_do_not_exempt_excluded_raw(self):
        sid = self.raw['source']['id']
        role = self.review['source_roles'].pop(sid)
        with self.assertRaisesRegex(ValueError, '完整来源角色'):
            self.check()
        self.review['source_roles'][sid] = role
        self.raw['source']['source_type'] = 'user_input'
        self.entry['record_sha256'] = admission.raw_digest(self.raw, self.raw['records'][0])
        role['source_sha256'] = admission.common.raw_source_digest(self.raw)
        with self.assertRaisesRegex(ValueError, '不得核定为公司原披露'):
            self.check()
        role['role'] = 'excluded'
        self.check()
        self.entry['category'] = 'pending'
        with self.assertRaisesRegex(ValueError, '待判断'):
            self.check()

    def test_cli_binds_notes_and_review_to_one_raw_read(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / 'raw.json'
            path.write_text(json.dumps(self.raw))
            a_bytes = path.read_bytes()
            b = copy.deepcopy(self.raw)
            b['records'][0]['value'].update(raw='93', decimal='93')
            b_bytes = json.dumps(b).encode()
            notes = notes_for(self.raw)
            notes['covered_sources'][0]['content_sha256'] = hashlib.sha256(a_bytes).hexdigest()
            (root / 'notes.json').write_text(json.dumps(notes))
            (root / 'review.json').write_text(json.dumps(review_for([b], notes)))
            original = Path.read_bytes
            reads = []
            def alternating(p):
                if p == path:
                    reads.append(p)
                    return a_bytes if len(reads) == 1 else b_bytes
                return original(p)
            with patch.object(Path, 'read_bytes', alternating):
                result = admission.main(['--raw', str(path), '--review', str(root / 'review.json'),
                                         '--reading-notes', str(root / 'notes.json')])
            self.assertEqual(1, result)
            self.assertEqual(1, len(reads))

    def test_strict_cli_input_and_readonly(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, data in [('raw', self.raw), ('review', self.review)]:
                (root / (name + '.json')).write_text(json.dumps(data))
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            call = [sys.executable, str(HERE / 'raw_admission.py'), '--raw', str(root / 'raw.json'),
                    '--review', str(root / 'review.json')]
            result = subprocess.run(call, capture_output=True, text=True)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})
            path = root / 'review.json'
            path.write_text(path.read_text().replace('"category":', '"category":"pending","category":', 1))
            result = subprocess.run(call, capture_output=True, text=True)
            self.assertEqual(1, result.returncode)
            self.assertIn('重复 JSON', result.stderr)


class RawPublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'data'
        self.raw, self.review = inputs()
        self.tx = publication.begin(self.root, 'EXAMPLE', {}, '虚构授权', initialize=True)
        self.path = self.root / 'EXAMPLE/raw.json'
        self.path.parent.mkdir()
        self.path.write_text(json.dumps(self.raw))
        self.checks = {k: '虚构通过证据' for k in ('forward', 'reverse', 'data_only')}

    def publish(self, review):
        return publication.publish(self.root, 'EXAMPLE', self.tx['transaction_id'],
                                   publication.snapshot(self.root, 'EXAMPLE'), self.checks, raw_review=review)

    def test_raw_only_has_mandatory_gate_and_pending_cannot_publish(self):
        for review in (None, {**self.review, 'records': []}):
            with self.subTest(review=review), self.assertRaises(ValueError):
                self.publish(review)
            self.assertEqual('pending', publication.load_record(
                publication.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'])
        self.review['records'][0]['category'] = 'pending'
        with self.assertRaisesRegex(ValueError, '待判断事项'):
            self.publish(self.review)

    def test_self_contained_read_and_repeated_publish(self):
        result = self.publish(self.review)
        self.assertEqual(result, self.publish(self.review))
        with patch.object(publication.raw_admission, 'check', side_effect=AssertionError('no audit reread')):
            self.assertEqual(result, publication.verify(self.root, 'EXAMPLE'))

    def test_reader_rejects_missing_or_inconsistent_receipt(self):
        result = self.publish(self.review)
        path = publication.publication_path(self.root, 'EXAMPLE')
        for kind in ('missing', 'files', 'raw', 'count', 'version'):
            bad = copy.deepcopy(result)
            if kind == 'missing':
                bad.pop('raw_admission')
            else:
                key = {'files': 'files_sha256', 'raw': 'raw_sha256', 'count': 'admitted_count', 'version': 'version'}[kind]
                bad['raw_admission'][key] = '0' * 64 if kind in ('files', 'raw') else -1
            path.write_text(json.dumps(bad))
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'Raw 入库资格'):
                publication.verify(self.root, 'EXAMPLE')

    def test_mutation_during_check_leaves_pending(self):
        original = publication.raw_admission.check
        def mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            self.path.write_text('{}')
            return result
        with patch.object(publication.raw_admission, 'check', side_effect=mutate):
            with self.assertRaisesRegex(ValueError, '核查期间正式文件变化'):
                self.publish(self.review)
        self.assertEqual('pending', publication.load_record(
            publication.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'])

    def test_stale_notes_coverage_or_dangling_reference_cannot_publish(self):
        notes = notes_for(self.raw)
        path = self.root / 'reading_notes/EXAMPLE.json'
        path.parent.mkdir()
        path.write_text(json.dumps(notes))
        self.review = review_for([self.raw], notes)
        with self.assertRaisesRegex(ValueError, '来源内容已变化'):
            self.publish(self.review)
        notes['covered_sources'][0]['content_sha256'] = hashlib.sha256(self.path.read_bytes()).hexdigest()
        notes['notes'][0]['record_ids'].append('data_00000000-0000-4000-8000-000000000999')
        path.write_text(json.dumps(notes))
        self.review = review_for([self.raw], notes)
        with self.assertRaisesRegex(ValueError, '目标记录不在'):
            self.publish(self.review)

    def test_four_limitations_publish_and_read_value_without_audit_files(self):
        from src.finance_display.reader import PublishedCompany
        self.raw['source'].update(source_type='company_filing', published_at='2025-01-01')
        self.path.write_text(json.dumps(self.raw))
        notes = notes_for(self.raw)
        notes['covered_sources'][0]['content_sha256'] = hashlib.sha256(self.path.read_bytes()).hexdigest()
        path = self.root / 'reading_notes/EXAMPLE.json'
        path.parent.mkdir()
        for category in sorted(admission.LIMITATIONS):
            with self.subTest(category=category):
                notes['notes'][0]['category'] = category
                path.write_text(json.dumps(notes))
                self.review = review_for([self.raw], notes)
                self.publish(self.review)
                reader = PublishedCompany(self.root, 'EXAMPLE', '2025-02-01', 'Asia/Shanghai', {
                    self.raw['source']['id']: {'role': 'reported', 'basis': '虚构已核来源'}})
                cell = reader.read({'record_id': self.raw['records'][0]['id'],
                                    'selection_basis': '虚构明确选值', 'comparability': 'same'},
                                   {'id': '2024FY', 'start': '2024-01-01', 'end': '2024-12-31'},
                                   unit='money', currency='USD', kind='flow')
                self.assertEqual(92, cell.value)
                self.assertIsNone(cell.reason)
                self.assertIn(category, [n.get('category') for n in cell.notes])
                self.tx = publication.begin(self.root, 'EXAMPLE', publication.snapshot(self.root, 'EXAMPLE'),
                                            '虚构下一次附注授权')

    def test_mixed_and_official_supplement_scopes_still_read(self):
        from src.finance_display.reader import PublishedCompany
        self.raw['source']['published_at'] = '2025-01-01'
        self.path.write_text(json.dumps(self.raw))
        notes = notes_for(self.raw)
        notes['covered_sources'][0]['content_sha256'] = hashlib.sha256(self.path.read_bytes()).hexdigest()
        path = self.root / 'reading_notes/EXAMPLE.json'
        path.parent.mkdir()
        path.write_text(json.dumps(notes))
        supplement = copy.deepcopy(self.raw)
        sid = 'source_00000000-0000-4000-8000-000000000999'
        supplement['source']['id'] = sid
        supplement['records'][0]['id'] = 'data_00000000-0000-4000-8000-000000000999'
        for kind in ('user_input', 'third_party', 'derived', 'company_filing'):
            with self.subTest(kind=kind):
                supplement['source']['source_type'] = kind
                # Derived formation stays separate from provided facts.
                if kind == 'derived':
                    supplement['records'][0]['origin'] = 'derived'
                else:
                    supplement['records'][0]['origin'] = 'source'
                (self.path.parent / 'supplement.json').write_text(json.dumps(supplement))
                self.review = review_for([self.raw, supplement], notes)
                self.review['source_roles'][sid].update(role='excluded', basis='独立核定仅补充证据')
                self.publish(self.review)
                reader = PublishedCompany(self.root, 'EXAMPLE', '2025-02-01', 'Asia/Shanghai', {
                    self.raw['source']['id']: {'role': 'reported', 'basis': '虚构公司披露'},
                    sid: {'role': 'excluded', 'basis': '虚构补充来源'}})
                self.assertEqual([], reader.notes_errors)
                self.tx = publication.begin(self.root, 'EXAMPLE', publication.snapshot(self.root, 'EXAMPLE'),
                                            '虚构下一次补充范围')

    def test_normalize_confirmed_dependency_cannot_override_raw_pending(self):
        from test_normalize_admission import fictional_inputs
        package, self.raw, normalize_review = fictional_inputs()
        self.path.write_text(json.dumps(self.raw))
        path = self.root / 'normalize/EXAMPLE.json'
        path.parent.mkdir()
        path.write_text(json.dumps(package))
        self.review = review_for([self.raw])
        self.review['records'][0]['category'] = 'pending'
        with self.assertRaisesRegex(ValueError, 'Raw 待判断'):
            publication.publish(self.root, 'EXAMPLE', self.tx['transaction_id'],
                                publication.snapshot(self.root, 'EXAMPLE'), self.checks,
                                raw_review=self.review, normalize_review=normalize_review)

    def test_publication_cli_does_not_accept_duplicate_classification(self):
        params = {'transaction_id': self.tx['transaction_id'],
                  'audited_files': publication.snapshot(self.root, 'EXAMPLE'),
                  'checks': self.checks, 'raw_review': self.review}
        path = self.root.parent / 'params.json'
        path.write_text(json.dumps(params).replace('"category":', '"category":"pending","category":', 1))
        call = [sys.executable, str(HERE / 'publication.py'), 'publish', '--company', 'EXAMPLE',
                '--data-root', str(self.root), '--input', str(path)]
        result = subprocess.run(call, capture_output=True, text=True)
        self.assertNotEqual(0, result.returncode)
        self.assertIn('重复 JSON', result.stderr)
        self.assertEqual('pending', publication.load_record(
            publication.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'])

    def test_even_empty_collection_needs_explicit_scope(self):
        self.path.unlink()
        self.review['source_roles'] = {}
        with self.assertRaisesRegex(ValueError, 'raw_review'):
            self.publish(None)
        self.review['records'][0].update(disposition='hold', category='pending')
        result = self.publish(self.review)
        self.assertEqual(0, result['raw_admission']['admitted_count'])
        self.assertEqual(result, publication.verify(self.root, 'EXAMPLE'))


if __name__ == '__main__':
    unittest.main()
