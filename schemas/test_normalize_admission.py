"""Fictional admission scenarios; never access real project company data."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import normalize_admission as admission
import publication
from test_raw_admission import review_for

HERE = Path(__file__).resolve().parent


def fictional_inputs():
    package = admission.load_json(HERE / 'normalize/v0.2.0/examples/adjustments.json')
    raw = admission.load_json(HERE / 'research-data/v0.2.0/examples/complete.json')
    raw['subject'] = copy.deepcopy(package['subject'])
    raw['source']['id'] = package['records'][0]['sources'][0]['source_id']
    base = raw['records'][0]
    raw['records'] = []
    for judgment in package['records']:
        record = copy.deepcopy(base)
        record['id'] = judgment['target_record_id']
        record['context']['period'] = {k: v for k, v in judgment['period'].items() if k != 'basis'}
        raw['records'].append(record)
    review = {'schema_version': '1.0', 'kind': 'normalize_admission',
              'subject_id': package['subject']['id'],
              'timezone': 'Asia/Shanghai',
              'review_ref': '虚构分类核查，不代表实际公司审核', 'records': []}
    for judgment, record in zip(package['records'], raw['records']):
        review['records'].append({
            'id': judgment['id'],
            'category': ('adjust_' if judgment['adjust'] else 'retain_') + judgment['fact_status'],
            'record_sha256': admission.digest(judgment),
            'raw_dependencies': [{'record_id': record['id'], 'status': 'confirmed',
                                  'record_sha256': admission.raw_digest(raw, record)}],
            'approval_ref': '虚构用户批准，仅合成验证'})
    return package, raw, review


class NormalizeAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.package, self.raw, self.review = fictional_inputs()
        self.record = self.package['records'][0]
        self.entry = self.review['records'][0]

    def check(self):
        return admission.check(self.package, [self.raw], self.review)

    def refresh(self):
        self.entry['record_sha256'] = admission.digest(self.record)

    def test_all_four_confirmed_classes_are_admissible(self):
        for adjust in (True, False):
            for facts in ('complete', 'gap'):
                with self.subTest(adjust=adjust, facts=facts):
                    self.record.update(adjust=adjust, fact_status=facts)
                    self.entry['category'] = ('adjust_' if adjust else 'retain_') + facts
                    self.refresh()
                    self.assertEqual(self.check()['admitted_count'], len(self.package['records']))

    def test_both_blocked_categories_cannot_be_disguised_as_retention(self):
        self.record.update(adjust=False, fact_status='complete')
        self.refresh()
        for category in ('unformed', 'pending_choice'):
            self.entry['category'] = category
            with self.subTest(category=category), self.assertRaisesRegex(ValueError, '禁止入库'):
                self.check()

    def test_confirmed_unknown_adjustment_is_eligible_without_fabricated_zero(self):
        self.record.update(fact_status='gap', amount=None, direction=None,
                           execution={'status': 'unavailable', 'reason': 'unquantified',
                                      'detail': '虚构已核事项未单列金额'})
        self.entry['category'] = 'adjust_gap'
        self.refresh()
        self.check()
        self.assertIsNone(self.record['amount'])

    def test_partial_adjustment_and_known_total_with_allocation_gap(self):
        self.record['fact_status'] = 'gap'
        self.entry['category'] = 'adjust_gap'
        self.refresh()
        self.check()
        self.record['execution'] = {'status': 'partial', 'reason': 'unallocated',
                                    'detail': '虚构已核金额30，剩余无法分配'}
        self.refresh()
        self.check()

    def test_approval_and_actual_content_must_match(self):
        self.entry['approval_ref'] = None
        with self.assertRaisesRegex(ValueError, '批准入口'):
            self.check()
        self.entry['approval_ref'] = '虚构批准'
        self.record['amount']['value'] = '31'
        with self.assertRaisesRegex(ValueError, '获批核定版本'):
            self.check()

    def test_categories_are_not_inferred_from_formal_record(self):
        self.entry['category'] = 'retain_complete'
        with self.assertRaisesRegex(ValueError, '分类.*不符'):
            self.check()
        self.review['records'].pop(0)
        with self.assertRaisesRegex(ValueError, '缺入库资格'):
            self.check()

    def test_unconfirmed_raw_and_extra_dependency_block_only_relevant_judgment(self):
        self.entry['raw_dependencies'][0]['status'] = 'pending'
        with self.assertRaisesRegex(ValueError, '取数待判断'):
            self.check()
        self.package['records'].pop(0)
        result = self.check()
        self.assertEqual(result['admitted_count'], len(self.package['records']))
        self.assertEqual(result['reviewed_count'], len(self.review['records']))

    def test_excluded_unformed_and_pending_entries_remain_in_review(self):
        for category in ('unformed', 'pending_choice'):
            self.entry.update(category=category, approval_ref=None, record_sha256=None)
            selected = copy.deepcopy(self.package)
            selected['records'].pop(0)
            admission.check(selected, [self.raw], self.review)
        self.check_blocked_selected()

    def check_blocked_selected(self):
        with self.assertRaisesRegex(ValueError, '禁止入库'):
            self.check()

    def test_target_and_dependency_exactness(self):
        self.entry['raw_dependencies'] = []
        with self.assertRaisesRegex(ValueError, '目标未列入'):
            self.check()
        self.entry['raw_dependencies'] = copy.deepcopy(fictional_inputs()[2]['records'][0]['raw_dependencies'])
        self.raw['records'][0]['value']['raw'] = '93'
        with self.assertRaisesRegex(ValueError, '依赖或来源'):
            self.check()

    def test_non_reported_raw_can_support_but_cannot_be_the_target(self):
        other = admission.load_json(HERE / 'research-data/v0.2.0/examples/minimal.json')
        other['subject'] = self.package['subject']
        record = other['records'][0]
        dependency = {'record_id': record['id'], 'status': 'confirmed',
                      'record_sha256': admission.raw_digest(other, record)}
        self.entry['raw_dependencies'].append(dependency)
        admission.check(self.package, [self.raw, other], self.review,
                        reported_source_ids=[self.raw['source']['id']])
        self.record['target_record_id'] = record['id']
        self.refresh()
        with self.assertRaisesRegex(ValueError, '公司原披露'):
            admission.check(self.package, [self.raw, other], self.review)

    def test_derived_record_in_reported_packet_is_not_a_target(self):
        target = self.raw['records'][0]
        target['origin'] = 'derived'
        self.entry['raw_dependencies'][0]['record_sha256'] = admission.raw_digest(self.raw, target)
        with self.assertRaisesRegex(ValueError, '公司原披露'):
            self.check()

    def test_approval_outside_this_save_scope_and_unavailable_raw_remain_in_review(self):
        self.package['records'].pop(0)
        self.entry['approval_ref'] = None
        self.check()
        self.entry['approval_ref'] = '虚构批准'
        self.raw['records'].pop(0)
        self.check()

    def test_raw_source_identity_and_period_are_bound(self):
        self.raw['source']['title'] = 'changed source'
        with self.assertRaisesRegex(ValueError, '依赖或来源'):
            self.check()
        self.entry['raw_dependencies'][0]['record_sha256'] = admission.raw_digest(self.raw, self.raw['records'][0])
        self.record['period']['end'] = '2024-12-30'
        self.refresh()
        with self.assertRaisesRegex(ValueError, '实际期间'):
            self.check()

    def test_instant_date_and_datetime_follow_explicit_timezone_without_rewriting_raw(self):
        cases = [
            ('2024-12-31', 'Asia/Shanghai', '2024-12-31', True),
            ('2024-12-31T08:00:00+08:00', 'Asia/Shanghai', '2024-12-31', True),
            ('2024-12-31T20:00:00Z', 'Asia/Shanghai', '2025-01-01', True),
            ('2024-12-31T20:00:00Z', 'Asia/Shanghai', '2024-12-31', False),
            ('2025-01-01T01:00:00+08:00', 'America/New_York', '2024-12-31', True),
            ('2025-01-01T01:00:00+08:00', 'America/New_York', '2025-01-01', False),
        ]
        for stamp, zone, expected, valid in cases:
            with self.subTest(stamp=stamp, zone=zone, expected=expected):
                self.record['period'] = {'label': '虚构时点', 'basis': 'instant', 'instant': expected}
                self.raw['records'][0]['context']['period'] = {'label': '虚构时点', 'instant': stamp}
                self.review['timezone'] = zone
                self.refresh()
                self.entry['raw_dependencies'][0]['record_sha256'] = admission.raw_digest(self.raw, self.raw['records'][0])
                before = copy.deepcopy(self.raw)
                if valid:
                    self.check()
                else:
                    with self.assertRaisesRegex(ValueError, '实际期间'):
                        self.check()
                self.assertEqual(before, self.raw)

    def test_missing_or_invalid_timezone_is_rejected_even_for_date_only_targets(self):
        for zone in ('No/Such_Zone', '../Asia/Shanghai', '   '):
            self.review['timezone'] = zone
            with self.subTest(zone=zone), self.assertRaises(ValueError):
                self.check()
        del self.review['timezone']
        with self.assertRaisesRegex(ValueError, 'timezone'):
            self.check()

    def test_missing_and_duplicate_dependencies_rejected(self):
        self.raw['records'].pop(0)
        with self.assertRaisesRegex(ValueError, '未进入本次实际'):
            self.check()
        self.entry['raw_dependencies'] *= 2
        with self.assertRaisesRegex(ValueError, '依赖重复'):
            self.check()

    def test_subject_duplicate_review_id_and_unlisted_extra_dependency(self):
        self.review['subject_id'] = 'entity_00000000-0000-4000-8000-000000000999'
        with self.assertRaisesRegex(ValueError, '主体不符'):
            self.check()
        self.review['subject_id'] = self.package['subject']['id']
        self.review['records'].append(copy.deepcopy(self.entry))
        with self.assertRaisesRegex(ValueError, '条目重复'):
            self.check()
        self.review['records'].pop()
        self.entry['raw_dependencies'].append({
            'record_id': 'data_00000000-0000-4000-8000-000000000999',
            'record_sha256': '0' * 64, 'status': 'confirmed'})
        with self.assertRaisesRegex(ValueError, '未进入本次实际'):
            self.check()

    def test_readonly_cli_and_duplicate_json_rejection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            inputs = {'normalize': self.package, 'raw': self.raw, 'review': self.review}
            for name, value in inputs.items():
                (root / (name + '.json')).write_text(json.dumps(value))
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            result = subprocess.run([sys.executable, str(HERE / 'normalize_admission.py'),
                '--normalize', str(root / 'normalize.json'), '--raw', str(root / 'raw.json'),
                '--review', str(root / 'review.json')], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})
            path = root / 'review.json'
            path.write_text(path.read_text().replace('"category":', '"category": "unformed", "category":', 1))
            with self.assertRaisesRegex(ValueError, '重复 JSON'):
                admission.load_json(path)


class NormalizeAdmissionPublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'data'
        self.package, self.raw, self.review = fictional_inputs()
        self.tx = publication.begin(self.root, 'EXAMPLE', {}, '虚构授权', initialize=True)
        for name, content in [('EXAMPLE/raw.json', self.raw), ('normalize/EXAMPLE.json', self.package)]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(content))
        self.checks = {k: '虚构通过证据' for k in ('forward', 'reverse', 'data_only')}

    def publish(self, review=None):
        return publication.publish(self.root, 'EXAMPLE', self.tx['transaction_id'],
                                   publication.snapshot(self.root, 'EXAMPLE'), self.checks,
                                   normalize_review=review, raw_review=review_for([self.raw]))

    def test_publication_requires_real_current_review_input(self):
        with self.assertRaisesRegex(ValueError, 'normalize_review'):
            self.publish()
        self.assertEqual(publication.load_record(publication.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'], 'pending')
        self.review['records'][0]['category'] = 'unformed'
        with self.assertRaisesRegex(ValueError, '禁止入库'):
            self.publish(self.review)

    def test_publish_rejects_supplemental_target_and_omitted_save(self):
        raw_review = review_for([self.raw])
        raw_review['source_roles'][self.raw['source']['id']]['role'] = 'excluded'
        with self.assertRaisesRegex(ValueError, '公司原披露'):
            publication.publish(self.root, 'EXAMPLE', self.tx['transaction_id'],
                                publication.snapshot(self.root, 'EXAMPLE'), self.checks, self.review, raw_review)
        self.package['records'].pop()
        (self.root / 'normalize/EXAMPLE.json').write_text(json.dumps(self.package))
        with self.assertRaisesRegex(ValueError, '漏存'):
            self.publish(self.review)
        self.assertEqual(publication.load_record(publication.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'], 'pending')

    def test_published_receipt_is_self_contained_and_idempotent(self):
        result = self.publish(self.review)
        self.assertEqual(publication.verify(self.root, 'EXAMPLE'), result)
        self.assertEqual(self.publish(self.review), result)
        self.assertEqual(result['normalize_admission']['admitted_count'], len(self.package['records']))
        self.assertNotIn('records', result['normalize_admission'])

    def test_changes_during_admission_cannot_publish(self):
        real_check = publication.normalize_admission.check

        def changed_after_check(*args, **kwargs):
            receipt = real_check(*args, **kwargs)
            (self.root / 'EXAMPLE/raw.json').write_text('{"changed":true}')
            return receipt

        with patch.object(publication.normalize_admission, 'check', side_effect=changed_after_check):
            with self.assertRaisesRegex(ValueError, '核查期间正式文件变化'):
                self.publish(self.review)
        self.assertEqual(publication.load_record(publication.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'], 'pending')

    def test_a_b_a_file_change_cannot_certify_unread_a_bytes(self):
        # Snapshot sees A, the check's read sees B, the final snapshot would see A.
        # A review for B must never certify the published A byte collection.
        target = (self.root / 'EXAMPLE/raw.json').resolve()
        actual_bytes = target.read_bytes()
        altered = copy.deepcopy(self.raw)
        altered['records'][0]['value'].update(raw='999', decimal='999')
        altered_bytes = json.dumps(altered).encode()
        self.review['records'][0]['raw_dependencies'][0]['record_sha256'] = admission.raw_digest(altered, altered['records'][0])
        audited = publication.snapshot(self.root, 'EXAMPLE')
        real_read = Path.read_bytes
        reads = 0

        def alternating_read(path):
            nonlocal reads
            if path == target:
                reads += 1
                return altered_bytes if reads == 2 else actual_bytes
            return real_read(path)

        with patch.object(Path, 'read_bytes', alternating_read):
            with self.assertRaisesRegex(ValueError, '实际读取字节与核查输入不符'):
                publication.publish(self.root, 'EXAMPLE', self.tx['transaction_id'], audited,
                                    self.checks, normalize_review=self.review, raw_review=review_for([self.raw]))
        self.assertEqual(reads, 2)
        self.assertEqual(publication.load_record(publication.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'], 'pending')

    def test_empty_normalize_still_requires_explicit_checked_collection(self):
        self.package['records'] = []
        (self.root / 'normalize/EXAMPLE.json').write_text(json.dumps(self.package))
        with self.assertRaisesRegex(ValueError, 'normalize_review'):
            self.publish()
        self.review['records'] = []
        result = self.publish(self.review)
        self.assertEqual(result['normalize_admission']['admitted_count'], 0)

    def test_reader_rejects_missing_or_unbound_admission_receipt(self):
        result = self.publish(self.review)
        path = publication.publication_path(self.root, 'EXAMPLE')
        for kind in ('missing', 'wrong_files', 'wrong_content', 'wrong_count'):
            invalid = copy.deepcopy(result)
            if kind == 'missing':
                invalid.pop('normalize_admission')
            elif kind == 'wrong_files':
                invalid['normalize_admission']['files_sha256'] = '0' * 64
            elif kind == 'wrong_content':
                invalid['normalize_admission']['normalize_sha256'] = '0' * 64
            else:
                invalid['normalize_admission']['admitted_count'] -= 1
            path.write_text(json.dumps(invalid))
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, '入库资格'):
                publication.verify(self.root, 'EXAMPLE')


if __name__ == '__main__':
    unittest.main()
