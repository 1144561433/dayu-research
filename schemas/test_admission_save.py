"""Save command boundary tests: fictional data in temporary directories only."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import Mock, patch

import publication as pub
from test_normalize_admission import fictional_inputs
from test_raw_admission import review_for, notes_for


class AdmissionSaveTests(unittest.TestCase):
    def test_collection_reuses_structure_only_and_starts_fresh_on_each_check(self):
        package, raw, norm_review = fictional_inputs()
        notes = notes_for(raw)
        notes['notes'] = []
        raw_hash = hashlib.sha256(self.encode(raw)).hexdigest()
        notes['covered_sources'][0]['content_sha256'] = raw_hash
        documents = {'EXAMPLE/source.json': raw, 'normalize/EXAMPLE.json': package,
                     'reading_notes/EXAMPLE.json': notes}
        hashes = {name: hashlib.sha256(self.encode(value)).hexdigest() for name, value in documents.items()}
        review = review_for([raw])
        raw_receipt = pub.raw_admission.bind_receipt(pub.raw_admission.check([raw], review, notes), hashes)
        norm_receipt = pub.normalize_admission.bind_receipt(
            pub.normalize_admission.check(package, [raw], norm_review,
                                          reported_source_ids=raw_receipt['reported_sources']), hashes)
        sessions, session_class = [], pub.raw_admission.RAW.ValidationSession
        def session():
            value = session_class()
            value._validator = Mock(wraps=value._validator)
            value.validate_bundles = Mock(wraps=value.validate_bundles)
            sessions.append(value)
            return value
        with patch.object(pub.raw_admission.RAW, 'ValidationSession', side_effect=session):
            for _ in range(2):
                self.assertEqual(pub._check_collection('EXAMPLE', documents, hashes, review, norm_review),
                                 (raw_receipt, norm_receipt))
        self.assertEqual(len(sessions), 2)
        for value in sessions:
            self.assertEqual(value.validate_bundles.call_count, 3)
            self.assertEqual(value._validator.iter_errors.call_count, 1)

    def test_shared_validation_rechecks_mutations_identities_and_approval(self):
        package, raw, norm_review = fictional_inputs()
        raw_review = review_for([raw])
        session = pub.raw_admission.RAW.ValidationSession()
        pub.raw_admission.check([raw], raw_review, raw_validation_session=session)
        pub.normalize_admission.check(package, [raw], norm_review, raw_validation_session=session)
        with self.assertRaisesRegex(ValueError, '数据包重复|重复记录'):
            pub.raw_admission.check([raw, raw], raw_review, raw_validation_session=session)
        raw_review['records'][0]['approval_ref'] = None
        with self.assertRaisesRegex(ValueError, '批准入口'):
            pub.raw_admission.check([raw], raw_review, raw_validation_session=session)
        raw_review['records'][0]['approval_ref'] = 'fictional scoped approval'
        norm_review['records'][0]['raw_dependencies'][0]['status'] = 'pending'
        with self.assertRaisesRegex(ValueError, '取数待判断'):
            pub.normalize_admission.check(package, [raw], norm_review, raw_validation_session=session)
        norm_review['records'][0]['raw_dependencies'][0]['status'] = 'confirmed'
        raw['records'][0]['value']['kind'] = 'invalid'
        for check in (lambda **kw: pub.raw_admission.check([raw], raw_review, **kw),
                      lambda **kw: pub.normalize_admission.check(package, [raw], norm_review, **kw)):
            with self.assertRaises(ValueError) as fresh:
                check()
            with self.assertRaises(ValueError) as reused:
                check(raw_validation_session=session)
            self.assertEqual(str(fresh.exception), str(reused.exception))

    def test_package_and_display_share_publication_without_custom_pythonpath(self):
        env = dict(os.environ)
        env.pop('PYTHONPATH', None)
        process = subprocess.run([sys.executable, '-c', 'from schemas import publication; '
                                  'from src.finance_display import reader; '
                                  'assert reader.publication is publication and callable(publication.save)'],
                                 cwd=Path(pub.__file__).resolve().parent.parent, env=env,
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'data'
        self.raw_name = 'EXAMPLE/source.json'
        self.norm_name = 'normalize/EXAMPLE.json'
        self.notes_name = 'reading_notes/EXAMPLE.json'
        self.package, self.raw, self.norm_review = fictional_inputs()
        self.raw_review = review_for([self.raw])
        path = self.root / self.raw_name
        path.parent.mkdir(parents=True)
        path.write_bytes(self.encode(self.raw))
        self.txn = pub.begin(self.root, 'EXAMPLE', pub.snapshot(self.root, 'EXAMPLE'),
                             'fictional scoped approval', initialize=True)
        self.expected = pub.snapshot(self.root, 'EXAMPLE')
        self.plan = {}

    def encode(self, value):
        return (json.dumps(value, ensure_ascii=False, indent=4) + '\n').encode()

    def candidate(self, name, value):
        source = self.base / ('candidate-' + str(len(list(self.base.glob('candidate-*')))) + '.json')
        source.write_bytes(self.encode(value))
        self.plan[name] = {'path': str(source), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}
        return source

    def save(self, **overrides):
        params = dict(transaction_id=self.txn['transaction_id'], expected_files=self.expected,
                      replacements=self.plan, raw_review=self.raw_review,
                      normalize_review=self.norm_review if self.norm_name in self.plan else None)
        params.update(overrides)
        return pub.save(self.root, 'EXAMPLE', **params)

    def assert_rejected_without_business_write(self, expression, **overrides):
        before = pub.snapshot(self.root, 'EXAMPLE')
        control = pub.publication_path(self.root, 'EXAMPLE').read_bytes()
        with patch.object(pub, 'write_bytes', wraps=pub.write_bytes) as writer:
            with self.assertRaisesRegex(ValueError, expression):
                self.save(**overrides)
            writer.assert_not_called()
        self.assertEqual(before, pub.snapshot(self.root, 'EXAMPLE'))
        self.assertEqual(control, pub.publication_path(self.root, 'EXAMPLE').read_bytes())

    def test_all_three_forbidden_classes_reject_before_any_business_write(self):
        self.candidate(self.raw_name, self.raw)
        self.candidate(self.norm_name, self.package)
        self.raw_review['records'][0]['category'] = 'pending'
        self.assert_rejected_without_business_write('待判断事项禁止入库')
        self.raw_review['records'][0]['category'] = 'uncontested'
        original = self.norm_review['records'][-1]['category']
        for category in ('unformed', 'pending_choice'):
            self.norm_review['records'][-1]['category'] = category
            with self.subTest(category=category):
                self.assert_rejected_without_business_write('未决或尚未形成')
        self.norm_review['records'][-1]['category'] = original

    def test_missing_manifest_approval_or_pending_raw_dependency_rejects(self):
        self.candidate(self.norm_name, self.package)
        self.assert_rejected_without_business_write('raw_review', raw_review=None)
        self.assert_rejected_without_business_write('normalize_review', normalize_review=None)
        self.norm_review['records'][0]['approval_ref'] = None
        self.assert_rejected_without_business_write('批准入口')
        self.norm_review['records'][0]['approval_ref'] = 'fictional approval'
        self.norm_review['records'][0]['raw_dependencies'][0]['status'] = 'pending'
        self.assert_rejected_without_business_write('依赖取数待判断')

    def test_unchanged_current_records_also_require_admission(self):
        self.candidate(self.norm_name, self.package)
        self.raw_review['records'].pop()
        self.assert_rejected_without_business_write('缺入库资格')

    def test_changed_candidate_current_version_or_wrong_transaction_rejects(self):
        source = self.candidate(self.norm_name, self.package)
        source.write_bytes(source.read_bytes() + b' ')
        self.assert_rejected_without_business_write('候选内容')
        self.plan[self.norm_name]['sha256'] = hashlib.sha256(source.read_bytes()).hexdigest()
        self.assert_rejected_without_business_write('实际文件已变化', expected_files={})
        self.assert_rejected_without_business_write('指定 pending 事务', transaction_id='wrong')

    def test_paths_are_scoped_and_symlink_targets_rejected(self):
        source = self.candidate(self.raw_name, self.raw)
        value = self.plan.pop(self.raw_name)
        for name in ('OTHER/raw.json', 'EXAMPLE/../outside.json', '/EXAMPLE/raw.json',
                     'EXAMPLE//raw.json', 'publications/EXAMPLE.json'):
            self.plan = {name: value}
            with self.subTest(name=name):
                self.assert_rejected_without_business_write('保存路径')
        outside = self.base / 'outside'
        outside.mkdir()
        (self.root / 'EXAMPLE/link').symlink_to(outside, target_is_directory=True)
        self.plan = {'EXAMPLE/link/new.json': value}
        self.assert_rejected_without_business_write('符号链接')
        self.assertEqual(list(outside.iterdir()), [])

    def distinct_raw(self):
        packet = copy.deepcopy(self.raw)
        packet['source']['id'] = 'source_' + str(uuid.uuid4())
        for record in packet['records']:
            record['id'] = 'data_' + str(uuid.uuid4())
            record.pop('freeze', None)
        return packet

    def test_existing_raw_path_keeps_both_ids(self):
        for key, prefix in (('subject', 'entity_'), ('source', 'source_')):
            incoming = copy.deepcopy(self.raw)
            incoming[key]['id'] = prefix + str(uuid.uuid4())
            self.candidate(self.raw_name, incoming)
            self.assert_rejected_without_business_write('主体或来源 ID', raw_review=review_for([incoming]))
        self.plan.clear()
        other = self.distinct_raw()
        self.candidate('EXAMPLE/other.json', other)
        self.save(raw_review=review_for([self.raw, other]))

    def test_existing_case_alias_cannot_overwrite_frozen_current_file(self):
        alias = self.root / 'EXAMPLE/SOURCE.json'
        if not alias.exists():
            self.skipTest('This filesystem distinguishes filename case')
        self.raw['records'][0]['freeze'] = True
        (self.root / self.raw_name).write_bytes(self.encode(self.raw))
        self.expected = pub.snapshot(self.root, 'EXAMPLE')
        incoming = self.distinct_raw()
        self.raw_review = review_for([self.raw, incoming])
        self.candidate('EXAMPLE/SOURCE.json', incoming)
        self.assert_rejected_without_business_write('未按此路径列入')
        self.assertTrue(json.loads((self.root / self.raw_name).read_bytes())['records'][0]['freeze'])

    def test_new_case_alias_does_not_overwrite_earlier_frozen_write(self):
        if not (self.root / 'EXAMPLE/SOURCE.json').exists():
            self.skipTest('This filesystem distinguishes filename case')
        first = self.distinct_raw()
        second = self.distinct_raw()
        first['records'][0]['freeze'] = True
        self.raw_review = review_for([self.raw, first, second])
        self.candidate('EXAMPLE/NEW.json', first)
        self.candidate('EXAMPLE/new.json', second)
        authority = {'EXAMPLE/NEW.json': {'authorized_ids': [first['records'][0]['id']],
                                         'instruction_ref': 'fictional explicit freeze'}}
        with self.assertRaisesRegex(ValueError, '新增目标已存在'):
            self.save(freeze_authorizations=authority)
        actual = json.loads((self.root / 'EXAMPLE/NEW.json').read_bytes())
        self.assertEqual(actual['source']['id'], first['source']['id'])
        self.assertTrue(actual['records'][0]['freeze'])
        self.assertEqual(pub.load_record(pub.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'], 'pending')

    def test_exact_bytes_notes_coverage_and_full_cli_publish_chain(self):
        source = self.candidate(self.raw_name, self.raw)
        self.candidate(self.norm_name, self.package)
        notes = notes_for(self.raw)
        notes['notes'] = []
        notes['covered_sources'][0]['content_sha256'] = self.plan[self.raw_name]['sha256']
        self.candidate(self.notes_name, notes)
        params = {'transaction_id': self.txn['transaction_id'], 'expected_files': self.expected,
                  'replacements': self.plan, 'raw_review': self.raw_review, 'normalize_review': self.norm_review}
        request = self.base / 'request.json'
        request.write_bytes(self.encode(params))
        process = subprocess.run([sys.executable, str(Path(pub.__file__)), 'save', '--data-root', str(self.root),
                                  '--company', 'EXAMPLE', '--input', str(request)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        saved = json.loads(process.stdout)
        self.assertEqual(saved['status'], 'pending')
        self.assertEqual((self.root / self.raw_name).read_bytes(), source.read_bytes())
        with self.assertRaisesRegex(ValueError, '待核查'):
            pub.verify(self.root, 'EXAMPLE')
        checks = {'forward': 'fictional forward', 'reverse': 'fictional reverse', 'data_only': 'fictional read'}
        pub.publish(self.root, 'EXAMPLE', self.txn['transaction_id'], saved['files'], checks,
                    self.norm_review, self.raw_review)
        self.assertEqual(pub.verify(self.root, 'EXAMPLE')['status'], 'published')
        self.assert_rejected_without_business_write('指定 pending 事务')

    def test_incorrect_notes_coverage_prevents_all_writes(self):
        self.candidate(self.norm_name, self.package)
        notes = notes_for(self.raw)
        notes['notes'] = []
        notes['covered_sources'][0]['content_sha256'] = '0'*64
        self.candidate(self.notes_name, notes)
        self.assert_rejected_without_business_write('附注覆盖')

    def test_hold_entries_do_not_block_independent_eligible_records(self):
        self.candidate(self.norm_name, self.package)
        held = copy.deepcopy(self.raw_review['records'][0])
        held.update(id='data_00000000-0000-4000-8000-000000000999', category='pending',
                    disposition='hold', record_sha256=None, approval_ref=None)
        self.raw_review['records'].append(held)
        for i, category in enumerate(('unformed', 'pending_choice')):
            hold = copy.deepcopy(self.norm_review['records'][0])
            hold.update(id=f'adjustment_00000000-0000-4000-8000-00000000099{i}', category=category,
                        record_sha256=None, approval_ref=None, raw_dependencies=[])
            self.norm_review['records'].append(hold)
        saved = self.save()
        self.assertEqual(saved['normalize_admission']['admitted_count'], len(self.package['records']))
        self.assertEqual(saved['raw_admission']['admitted_count'], len(self.raw['records']))

    def test_freeze_authority_checked_before_any_write(self):
        self.package['records'][0]['freeze'] = True
        self.norm_review['records'][0]['record_sha256'] = pub.normalize_admission.digest(self.package['records'][0])
        self.candidate(self.norm_name, self.package)
        self.assert_rejected_without_business_write('冻结')
        auth = {self.norm_name: {'authorized_ids': [self.package['records'][0]['id']],
                                'instruction_ref': 'fictional explicit freeze instruction'}}
        self.assertEqual(self.save(freeze_authorizations=auth)['status'], 'pending')

    def test_explicit_removal_checks_remaining_complete_collection(self):
        self.raw_review['records'] = []
        self.raw_review['source_roles'] = {}
        saved = self.save(removals=[self.raw_name])
        self.assertEqual(saved['files'], {})
        self.assertFalse((self.root / self.raw_name).exists())

    def test_candidate_changes_after_read_cannot_change_saved_bytes(self):
        source = self.candidate(self.norm_name, self.package)
        original = source.read_bytes()
        actual_check = pub._check_collection
        def changed_after_read(*args):
            source.write_text('{}')
            return actual_check(*args)
        with patch.object(pub, '_check_collection', side_effect=changed_after_read):
            self.save()
        self.assertEqual((self.root / self.norm_name).read_bytes(), original)

    def test_io_failure_remains_pending_and_same_transaction_can_retry(self):
        self.candidate(self.raw_name, self.raw)
        self.candidate(self.norm_name, self.package)
        actual_write = pub.write_bytes
        calls = []
        def fail_second(path, data):
            calls.append(path)
            if len(calls) == 2:
                raise OSError('synthetic disk error')
            return actual_write(path, data)
        with patch.object(pub, 'write_bytes', side_effect=fail_second), self.assertRaisesRegex(OSError, 'disk error'):
            self.save()
        self.assertEqual(pub.load_record(pub.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'], 'pending')
        self.assertFalse((self.root / self.norm_name).exists())
        self.expected = pub.snapshot(self.root, 'EXAMPLE')
        self.assertEqual(self.save()['transaction_id'], self.txn['transaction_id'])


if __name__ == '__main__':
    unittest.main()
