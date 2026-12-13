"""Narrow corrections against fictional published collections."""
import copy
import hashlib
from pathlib import Path
import tempfile
import unittest
import uuid

import publication as pub
from test_normalize_admission import fictional_inputs
from test_raw_admission import notes_for, review_for


class ContextCorrection(unittest.TestCase):
    company = 'EXAMPLE'
    raw = 'EXAMPLE/source.json'
    notes = 'reading_notes/EXAMPLE.json'
    norm = 'normalize/EXAMPLE.json'
    checks = dict(forward='test f', reverse='test r', data_only='test d')
    approval = '虚构用户批准，仅合成验证'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'data'
        package, packet, nr = fictional_inputs()
        row = copy.deepcopy(packet['records'][0])
        row['id'] = 'data_' + str(uuid.uuid4())
        packet['records'].append(row)
        packet['records'].append(dict(copy.deepcopy(row), id='data_' + str(uuid.uuid4()), freeze=True))
        notes = notes_for(packet)
        self.packet, self.note = packet, notes
        self.write(self.root / self.raw, packet)
        self.write(self.root / self.norm, package)
        notes['covered_sources'][0]['content_sha256'] = pub.snapshot(self.root, self.company)[self.raw]
        self.write(self.root / self.notes, notes)
        self.files = pub.snapshot(self.root, self.company)
        tx = pub.begin(self.root, self.company, self.files, 'prior', initialize=True)
        self.old = pub.publish(self.root, self.company, tx['transaction_id'], self.files,
                               self.checks, nr, review_for([packet], notes))
        self.control = pub.publication_path(self.root, self.company)
        self.before = self.control.read_bytes()

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        pub.write_json(path, value)
        return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    def plan(self, index=-2, change=None):
        packet, notes = copy.deepcopy((self.packet, self.note))
        row = packet['records'][index]
        row['context']['column_headers'] = ['合计']
        if change:
            change(packet, notes)
        source = self.write(self.base / 'raw', packet)
        notes['covered_sources'][0]['content_sha256'] = source['sha256']
        review = review_for([{**packet, 'records': [row]}])
        check = dict(status='unaffected', basis='fixture', base_transaction_id=self.old['transaction_id'],
                     raw_review_sha256=pub.raw_admission.digest(review))
        return dict(base_transaction_id=self.old['transaction_id'], raw_review=review,
                    dependency_review=self.write(self.base / 'dependency', check),
                    replacements={self.raw: source, self.notes: self.write(self.base / 'notes', notes)})

    def begin(self, plan):
        return pub.begin(self.root, self.company, self.files, self.approval, context_update=plan)['transaction_id']

    def reject(self, plan):
        with self.assertRaises(ValueError):
            self.begin(plan)
        self.assertEqual(self.before, self.control.read_bytes())
        self.assertEqual(self.old, pub.verify(self.root, self.company))

    def test_protected_and_dependent_records(self):
        self.reject(self.plan(-1))
        self.reject(self.plan(0))
        self.reject(self.plan(1))

    def test_only_context_and_coverage(self):
        for change in (
            lambda p, n: p['records'][-2].update(label='different'),
            lambda p, n: p['records'][-2]['value'].update(raw='1'),
            lambda p, n: p['records'][-2]['context'].update(scale='1000x'),
            lambda p, n: p['records'][0]['context'].update(table='outside'),
            lambda p, n: p['records'].pop(0),
            lambda p, n: p['records'].insert(0, dict(p['records'][0], id='data_' + str(uuid.uuid4()))),
            lambda p, n: p['source'].update(title='other'),
            lambda p, n: n['notes'].clear(),
        ):
            self.reject(self.plan(change=change))

    def test_stale_or_missing_evidence(self):
        self.reject(dict(self.plan(), base_transaction_id='stale'))
        plan = self.plan()
        plan['replacements'][self.norm] = plan['replacements'][self.raw]
        self.reject(plan)
        plan = self.plan()
        plan['dependency_review']['sha256'] = '0' * 64
        self.reject(plan)
        for field, value in [('approval_ref', ''), ('disposition', 'hold'), ('category', 'pending'),
                             ('record_sha256', '0' * 64)]:
            plan = self.plan()
            plan['raw_review']['records'][0][field] = value
            check = pub.raw_admission.load_json(self.base / 'dependency')
            check['raw_review_sha256'] = pub.raw_admission.digest(plan['raw_review'])
            plan['dependency_review'] = self.write(self.base / 'dependency', check)
            self.reject(plan)

    def test_partial_save_recovery_requires_exact_file_versions(self):
        plan = self.plan()
        tx = self.begin(plan)
        # Simulate interruption after the raw replacement, before notes.
        path = self.root / self.raw
        path.write_bytes(Path(plan['replacements'][self.raw]['path']).read_bytes())
        partial = pub.snapshot(self.root, self.company)
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, '未知版本'):
            pub.save(self.root, self.company, tx, pub.snapshot(self.root, self.company),
                     plan['replacements'], plan['raw_review'])
        path.write_bytes(Path(plan['replacements'][self.raw]['path']).read_bytes())
        result = pub.save(self.root, self.company, tx, partial, plan['replacements'], plan['raw_review'])
        self.assertEqual(result['transaction_id'], tx)

    def test_reject_swapped_candidate_and_post_save_change(self):
        plan = self.plan()
        tx = self.begin(plan)
        bad = dict(plan['replacements'])
        bad[self.raw] = self.write(self.base / 'swap', self.packet)
        with self.assertRaisesRegex(ValueError, '预验不符'):
            pub.save(self.root, self.company, tx, self.files, bad, plan['raw_review'])
        pub.save(self.root, self.company, tx, self.files, plan['replacements'], plan['raw_review'])
        self.write(self.root / self.notes, self.note)
        with self.assertRaisesRegex(ValueError, '预验不符'):
            pub.publish(self.root, self.company, tx, pub.snapshot(self.root, self.company),
                        self.checks, raw_review=plan['raw_review'])

    def test_save_publish_and_replay(self):
        plan = self.plan()
        tx = self.begin(plan)
        args = (self.root, self.company, tx, self.files)
        review = plan['raw_review']
        with self.assertRaises(ValueError):
            pub.publish(*args, self.checks, raw_review=review)
        with self.assertRaises(ValueError):
            pub.save(*args, {self.raw: plan['replacements'][self.raw]}, review)
        with self.assertRaises(ValueError):
            pub.save(*args, plan['replacements'], dict(review, records=[]))
        self.assertEqual(self.files, pub.snapshot(self.root, self.company))
        result = pub.save(*args, plan['replacements'], review)
        self.assertEqual(result['status'], 'pending')
        with self.assertRaises(ValueError):
            pub.verify(self.root, self.company)
        args = (self.root, self.company, tx, result['files'], self.checks)
        with self.assertRaises(ValueError):
            pub.publish(*args, raw_review=dict(review, records=[]))
        receipt = pub.publish(*args, raw_review=review)
        self.assertEqual(receipt, pub.verify(self.root, self.company))
        self.assertEqual(receipt, pub.publish(*args, raw_review=review))
        self.assertEqual(receipt['files'][self.norm], self.files[self.norm])
        self.assertEqual(receipt['context_update']['count'], 1)
        self.assertEqual(receipt['raw_admission']['admitted_count'], len(self.packet['records']))
        self.assertEqual(receipt['context_update']['base_raw'], self.old['raw_admission'])
        receipt['context_update']['count'] = 2
        pub.write_json(self.control, receipt)
        with self.assertRaises(ValueError):
            pub.verify(self.root, self.company)
