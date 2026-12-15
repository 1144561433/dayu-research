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

    def setUp(self, sync=False, derived=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'data'
        package, packet, nr = fictional_inputs()
        if sync:
            record = package['records'][-1]
            target = packet['records'][-1]
            if sync == 'year_end':
                self.new_period = dict(label='上年度末', instant='2023-12-31', basis='instant')
                target['context']['period'] = dict(label='上年度末', start='2023-01-01', end='2023-09-30')
                record['period'] = dict(target['context']['period'], basis='cumulative')
            else:
                self.new_period = record['period']
                target['context']['period'] = dict(label=self.new_period['label'], instant=self.new_period['end'])
                record['period'] = dict(target['context']['period'], basis='instant')
            entry = nr['records'][-1]
            entry['record_sha256'] = pub.raw_admission.digest(record)
            entry['raw_dependencies'][0]['record_sha256'] = pub.normalize_admission.raw_digest(packet, target)
            self.admission = nr
        row = copy.deepcopy(packet['records'][0])
        row['id'] = 'data_' + str(uuid.uuid4())
        if derived:
            row['origin'] = 'derived'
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

    def test_reported_packet_does_not_turn_derived_rows_into_disclosures(self):
        self.setUp(derived=True)
        with self.assertRaisesRegex(ValueError, '来源直接披露'):
            self.begin(self.plan())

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


class DisclosureCorrection(unittest.TestCase):
    company, raw, notes, norm = (ContextCorrection.company, ContextCorrection.raw,
                                 ContextCorrection.notes, ContextCorrection.norm)
    checks, approval = ContextCorrection.checks, ContextCorrection.approval
    write, begin, reject = ContextCorrection.write, ContextCorrection.begin, ContextCorrection.reject
    setUp = ContextCorrection.setUp

    def correction(self, only_note=False, index=-2, modify=None):
        packet, notes = copy.deepcopy((self.packet, self.note))
        row = packet['records'][index]
        fields, replacements = {}, {}
        if only_note:
            note = dict(notes['notes'][0], id='N2', record_ids=[row['id']])
            notes['notes'].append(note)
        else:
            row['label'] = '普通股变动'
            row['context'].update(unit='shares', scale='1')
            fields[row['id']] = ['context.scale', 'context.unit', 'label']
            note = notes['notes'][0]
            note['record_ids'].append(row['id'])
        if modify:
            modify(row, note, fields)
        if not only_note:
            replacements[self.raw] = self.write(self.base / 'new-raw', packet)
            notes['covered_sources'][0]['content_sha256'] = replacements[self.raw]['sha256']
        replacements[self.notes] = self.write(self.base / 'new-notes', notes)
        digest = pub.raw_admission.digest
        scope = dict(fields=fields, notes={note['id']: digest(note)})
        review = review_for([{**packet, 'records': [row]}], notes)
        proof = dict(status='disclosure_correction', basis='fixture',
                     base_transaction_id=self.old['transaction_id'], raw_review_sha256=digest(review),
                     disclosure_review_sha256=digest(scope))
        return dict(base_transaction_id=self.old['transaction_id'], raw_review=review,
                    disclosure_review=scope, replacements=replacements,
                    dependency_review=self.write(self.base / 'dependency', proof))

    def finish(self, plan):
        tx = self.begin(plan)
        result = pub.save(self.root, self.company, tx, self.files, plan['replacements'], plan['raw_review'])
        pub.publish(self.root, self.company, tx, result['files'], self.checks, raw_review=plan['raw_review'])
        return pub.verify(self.root, self.company)

    def test_label_unit_and_binding(self):
        result = self.finish(self.correction())
        self.assertEqual(result['context_update']['count'], 1)
        self.assertEqual(result['files'][self.norm], self.files[self.norm])

    def test_binding_preserves_source_scope(self):
        old = copy.deepcopy(self.note)
        sid = self.packet['source']['id']
        rid = self.packet['records'][-2]['id']
        old['notes'][0].update(record_ids=[], source_ids=[sid])
        new = copy.deepcopy(old)
        note = new['notes'][0]
        note['record_ids'].append(rid)
        review = {note['id']: pub.raw_admission.digest(note)}
        self.assertEqual(pub._disclosure_notes(old, new, {rid: sid}, review), set())
        with self.assertRaises(ValueError):
            pub._disclosure_notes(old, new, {rid: 'other'}, review)
        note['source_ids'].clear()
        with self.assertRaises(ValueError):
            pub._disclosure_notes(old, new, {rid: sid}, {note['id']: pub.raw_admission.digest(note)})

    def test_only_new_limitation(self):
        result = self.finish(self.correction(only_note=True, index=0))
        self.assertEqual(result['context_update']['count'], 0)
        self.assertEqual(result['context_update']['scoped_count'], 1)
        self.assertEqual(result['files'][self.raw], self.files[self.raw])

    def test_no_unreviewed_changes(self):
        for modify in (lambda r, n, f: f.clear(),
                       lambda r, n, f: r['value'].update(raw='9', decimal='9'),
                       lambda r, n, f: n.update(summary='overwritten'),
                       lambda r, n, f: n['record_ids'].pop(0)):
            self.reject(self.correction(modify=modify))
        self.reject(self.correction(index=-1))
        self.reject(self.correction(index=1))
        self.reject(self.correction(True, modify=lambda r, n, f: n['record_ids'].append(
            self.packet['records'][0]['id'])))
        plan = self.correction()
        plan['disclosure_review']['notes'].clear()
        self.reject(plan)
        self.reject(dict(self.correction(), normalize_review={}))


class PeriodSync(unittest.TestCase):
    company, raw, notes, norm = (ContextCorrection.company, ContextCorrection.raw,
                                 ContextCorrection.notes, ContextCorrection.norm)
    checks, approval = ContextCorrection.checks, ContextCorrection.approval
    write, begin, reject = ContextCorrection.write, ContextCorrection.begin, ContextCorrection.reject

    def setUp(self):
        ContextCorrection.setUp(self, sync=True)

    def plan(self, change=None, extra_period=None):
        packet, notes = copy.deepcopy((self.packet, self.note))
        package = pub.raw_admission.load_json(self.root / self.norm)
        target = packet['records'][-3]
        target['context']['period'] = {k: v for k, v in self.new_period.items() if k != 'basis'}
        record = package['records'][-1]
        record['period'] = self.new_period.copy()
        entry = copy.deepcopy(self.admission['records'][-1])
        if change:
            change(target, package, entry)
        entry['record_sha256'] = pub.raw_admission.digest(record)
        entry['raw_dependencies'][0]['record_sha256'] = pub.normalize_admission.raw_digest(packet, target)
        nr = dict(self.admission, records=[entry])
        rows = [target]
        if extra_period:
            extra = packet['records'][-2]
            extra['context']['period'].update(extra_period)
            rows.append(extra)
        rr = review_for([{**packet, 'records': rows}])
        source = self.write(self.base / 'raw', packet)
        notes['covered_sources'][0]['content_sha256'] = source['sha256']
        proof = dict(status='period_sync', basis='fixture', base_transaction_id=self.old['transaction_id'],
                     raw_review_sha256=pub.raw_admission.digest(rr),
                     normalize_review_sha256=pub.raw_admission.digest(nr))
        return dict(base_transaction_id=self.old['transaction_id'], raw_review=rr, normalize_review=nr,
                    dependency_review=self.write(self.base / 'dependency', proof),
                    replacements={self.raw: source, self.notes: self.write(self.base / 'notes', notes),
                                  self.norm: self.write(self.base / 'normalize', package)})

    def test_unlinked_rows_share_the_same_date_only_scope(self):
        self.reject(self.plan(extra_period={'note': 'new text'}))
        self.reject(self.plan(extra_period={'start': '2024-02-01'}))

    def test_only_dates_can_change(self):
        for mutation in (
            lambda t, p, e: t['context'].update(column_headers=['other']),
            lambda t, p, e: t['context']['period'].update(start='2024-03-01'),
            lambda t, p, e: p['records'][-1]['period'].update(basis='single_quarter'),
            lambda t, p, e: p['records'][-1].update(direction='subtract', adjust=True),
            lambda t, p, e: p['records'][-1].update(note='other'),
            lambda t, p, e: p['records'][0].update(note='other'),
            lambda t, p, e: p['records'][0].update(note=t['id']),
            lambda t, p, e: p['records'].append(p['records'][0]),
            lambda t, p, e: e.update(approval_ref='other'),
            lambda t, p, e: e['raw_dependencies'][0].update(status='pending'),
        ):
            self.reject(self.plan(mutation))

    def test_sync_requires_both_reviews_and_files(self):
        for key in ('normalize_review', 'raw_review'):
            plan = self.plan()
            del plan[key]
            self.reject(plan)
        plan = self.plan()
        del plan['replacements'][self.norm]
        self.reject(plan)
        plan = self.plan()
        plan['normalize_review']['review_ref'] = 'other'
        self.reject(plan)

    def test_sync_revalidated_during_save_publish_and_read(self):
        plan = self.plan()
        tx = self.begin(plan)
        rr, nr = plan['raw_review'], plan['normalize_review']
        args = (self.root, self.company, tx, self.files, plan['replacements'], rr)
        with self.assertRaises(ValueError):
            pub.save(*args)
        self.assertEqual(pub.snapshot(self.root, self.company), self.files)
        saved = pub.save(*args, nr)
        args = (self.root, self.company, tx, saved['files'], self.checks)
        with self.assertRaises(ValueError):
            pub.publish(*args, dict(nr, records=[]), rr)
        result = pub.publish(*args, nr, rr)
        self.assertEqual(result, pub.verify(self.root, self.company))
        self.assertEqual(result['context_update']['synchronized_count'], 1)
        result['normalize_admission']['review_sha256'] = '0' * 64
        pub.write_json(self.control, result)
        with self.assertRaises(ValueError):
            pub.verify(self.root, self.company)


class YearEndSync(PeriodSync):
    def setUp(self):
        ContextCorrection.setUp(self, sync='year_end')

    def test_wrong_year_and_non_year_end_rejected_even_if_synchronized(self):
        for date in ('2024-12-31', '2023-09-30', '2023-12-30'):
            self.new_period['instant'] = date
            self.reject(self.plan())

    def test_year_end_rejects_unrelated_label_or_stale_balance_date(self):
        self.reject(self.plan(lambda t, p, e: p['records'][-1]['period'].update(instant='2024-12-31')))
        self.reject(self.plan(lambda t, p, e: t['context']['period'].update(label='本报告期末')))
