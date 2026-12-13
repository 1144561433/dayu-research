import copy
import json
import hashlib
from pathlib import Path
import tempfile
import unittest

import publication as pub
from test_normalize_admission import fictional_inputs
from test_raw_admission import inputs, review_for, notes_for


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'data'
        self.file = self.root / 'EXAMPLE' / 'source.json'
        self.file.parent.mkdir(parents=True)
        self.raw, self.raw_review = inputs()
        self.file.write_text(json.dumps(self.raw))
        self.checks = {'forward': 'audit/forward', 'reverse': 'audit/reverse', 'data_only': 'audit/reading'}
        self.normalize_review = None

    def start(self, initialize=True):
        return pub.begin(self.root, 'EXAMPLE', pub.snapshot(self.root, 'EXAMPLE'), 'user/fixture', initialize)

    def finish(self, txn):
        return pub.publish(self.root, 'EXAMPLE', txn['transaction_id'], pub.snapshot(self.root, 'EXAMPLE'), self.checks,
                           normalize_review=self.normalize_review, raw_review=self.raw_review)

    def test_missing_and_pending_never_become_readable_after_process_restart(self):
        with self.assertRaisesRegex(ValueError, '缺少'):
            pub.verify(self.root, 'EXAMPLE')
        txn = self.start()
        self.raw['records'][0]['value'].update(raw='2', decimal='2')
        self.file.write_text(json.dumps(self.raw))
        self.raw_review = review_for([self.raw])
        with self.assertRaisesRegex(ValueError, '待核查'):
            pub.verify(self.root, 'EXAMPLE')
        with self.assertRaisesRegex(ValueError, '未完成事务'):
            self.start()
        saved = json.loads(pub.publication_path(self.root, 'EXAMPLE').read_text())
        self.assertEqual(txn, saved)
        published = self.finish(saved)
        self.assertEqual(published, pub.verify(self.root, 'EXAMPLE'))

    def test_reserved_names_cannot_address_shared_data_even_with_different_case(self):
        shared = self.root / 'normalize' / 'EXAMPLE.json'
        shared.parent.mkdir()
        shared.write_text('{}')
        for alias in ('Normalize', 'READING_NOTES', 'Publications', '_Derived'):
            with self.subTest(alias=alias):
                with self.assertRaisesRegex(ValueError, '公司目录名'):
                    pub.snapshot(self.root, alias)
                with self.assertRaisesRegex(ValueError, '公司目录名'):
                    pub.begin(self.root, alias, {}, 'user/fixture', initialize=True)
        self.assertFalse((self.root / 'publications').exists())
        self.assertEqual(shared.read_text(), '{}')

    def test_initialize_requires_a_boolean_before_creating_a_transaction(self):
        for flag in ('false', 1, None):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, 'initialize'):
                self.start(initialize=flag)
        self.assertFalse(pub.publication_path(self.root, 'EXAMPLE').exists())

    def test_retry_does_not_claim_a_publication_with_a_damaged_change_log(self):
        txn = self.start()
        published = self.finish(txn)
        log = self.root / published['change_log']['path']
        log.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, '变更记录'):
            self.finish(txn)
        self.assertEqual(log.read_bytes(), b'{}')

    def test_stale_audit_and_wrong_transaction_cannot_publish(self):
        txn = self.start()
        audited = pub.snapshot(self.root, 'EXAMPLE')
        self.file.write_text('{"fictional": 3}')
        with self.assertRaisesRegex(ValueError, '核查输入不符'):
            pub.publish(self.root, 'EXAMPLE', txn['transaction_id'], audited, self.checks)
        with self.assertRaisesRegex(ValueError, '事务不符'):
            pub.publish(self.root, 'EXAMPLE', 'wrong', pub.snapshot(self.root, 'EXAMPLE'), self.checks)
        self.assertEqual('pending', pub.load_record(pub.publication_path(self.root, 'EXAMPLE'), 'EXAMPLE')['status'])

    def test_all_three_kinds_and_new_files_are_part_of_the_publication(self):
        package, raw, self.normalize_review = fictional_inputs()
        raw['source']['source_type'] = 'company_filing'
        self.normalize_review['records'][0]['raw_dependencies'][0]['record_sha256'] = pub.normalize_admission.raw_digest(raw, raw['records'][0])
        for entry in self.normalize_review['records']:
            for dep in entry['raw_dependencies']:
                record = next(r for r in raw['records'] if r['id'] == dep['record_id'])
                dep['record_sha256'] = pub.normalize_admission.raw_digest(raw, record)
        self.file.write_text(json.dumps(raw))
        notes = notes_for(raw)
        notes['notes'] = []
        notes['covered_sources'][0]['content_sha256'] = hashlib.sha256(self.file.read_bytes()).hexdigest()
        self.raw_review = review_for([raw])
        for kind in ('normalize', 'reading_notes'):
            (self.root / kind).mkdir()
            (self.root / kind / 'EXAMPLE.json').write_text(json.dumps(package if kind == 'normalize' else notes))
        self.finish(self.start())
        self.assertEqual(3, len(pub.verify(self.root, 'EXAMPLE')['files']))
        (self.root / 'EXAMPLE' / 'new.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, '集合或字节'):
            pub.verify(self.root, 'EXAMPLE')
        with self.assertRaisesRegex(ValueError, '集合或字节'):
            self.start()

    def test_repeated_publish_and_new_transaction_have_distinct_identities(self):
        txn = self.start()
        first = self.finish(txn)
        self.assertEqual(first, self.finish(txn))
        next_txn = self.start(initialize=False)
        self.assertNotEqual(txn['transaction_id'], next_txn['transaction_id'])
        with self.assertRaisesRegex(ValueError, '事务不符'):
            self.finish(txn)
        second = self.finish(next_txn)
        self.assertEqual(first['files'], second['files'])

    def test_unaudited_legacy_and_stale_baseline_need_explicit_handling(self):
        with self.assertRaisesRegex(ValueError, 'initialize'):
            self.start(initialize=False)
        with self.assertRaisesRegex(ValueError, '已变化'):
            pub.begin(self.root, 'EXAMPLE', {}, 'user/fixture', initialize=True)
        txn = self.start()
        for checks in ({}, {'forward': 'f', 'reverse': 'r', 'data_only': ''}):
            with self.assertRaisesRegex(ValueError, '证据入口'):
                pub.publish(self.root, 'EXAMPLE', txn['transaction_id'], pub.snapshot(self.root, 'EXAMPLE'), checks)


if __name__ == '__main__':
    unittest.main()
