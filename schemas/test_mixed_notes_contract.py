"""Fictional complete collections keep source identity and note scope separate."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

import test_raw_admission as fixtures
from test_raw_admission import admission, inputs, notes_for, review_for
from src.finance_display.reader import PublishedCompany


class SourceIdentityTests(unittest.TestCase):
    def test_known_non_company_types_cannot_be_reported_but_custom_official_can(self):
        for kind in ('user_input', 'third_party', 'third_party_research', 'derived',
                     'research_output', ' Third_Party_Research '):
            packet, _ = inputs()
            packet['source']['source_type'] = kind
            review = review_for([packet])
            sid = packet['source']['id']
            review['source_roles'][sid]['role'] = 'reported'
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, '不得核定为公司原披露'):
                admission.check([packet], review)
            review['source_roles'][sid]['role'] = 'excluded'
            receipt = admission.bind_receipt(admission.check([packet], review), {})
            admission.verify_receipt(receipt, {}, [packet])
            receipt['reported_sources'] = [sid]
            with self.assertRaisesRegex(ValueError, '原披露来源范围无效'):
                admission.verify_receipt(receipt, {}, [packet])
        packet, review = inputs()
        packet['source']['source_type'] = 'official_earnings_release'
        review = review_for([packet])
        self.assertEqual([packet['source']['id']], admission.check([packet], review)['reported_sources'])


class MixedCollectionTests(unittest.TestCase):
    setUp = fixtures.RawPublicationTests.setUp
    publish = fixtures.RawPublicationTests.publish

    def prepare(self, *, only_supplement=False):
        self.raw['source']['published_at'] = '2025-01-01'
        self.path.write_text(json.dumps(self.raw))
        self.supplement = copy.deepcopy(self.raw)
        self.sid = 'source_00000000-0000-4000-8000-000000000999'
        self.supplement['source'].update(id=self.sid, published_at=None)
        self.supplement['records'][0]['id'] = 'data_00000000-0000-4000-8000-000000000999'
        self.supp_path = self.path.parent/'supplement.json'
        self.supp_path.write_text(json.dumps(self.supplement))
        self.notes = notes_for(self.supplement)
        self.notes['covered_sources'] = [] if only_supplement else [{
            'source_id': self.raw['source']['id'], 'content_sha256': hashlib.sha256(self.path.read_bytes()).hexdigest()}]
        self.notes['source_availability'] = [{'source_id': self.sid, 'public_by': '2025-01-02',
            'basis': [{'kind': 'review_conclusion', 'text': 'Fictional public bound', 'reference': 'fictional source'}]}]
        self.notes_path = self.root/'reading_notes/EXAMPLE.json'
        self.notes_path.parent.mkdir()
        self.notes_path.write_text(json.dumps(self.notes))
        self.packets = [self.supplement] if only_supplement else [self.raw, self.supplement]
        if only_supplement:
            self.path.unlink()
        self.review = review_for(self.packets, self.notes)
        self.review['source_roles'][self.sid]['role'] = 'excluded'
        self.reported = [] if only_supplement else [self.raw['source']['id']]
        self.paths = [self.supp_path] if only_supplement else [self.path, self.supp_path]

    def test_publish_read_and_both_clis_keep_supplement_limit_and_public_bound(self):
        for only in (False, True):
            # Each iteration requires an independent publication transaction.
            if only:
                self.setUp()
            self.prepare(only_supplement=only)
            result = self.publish(self.review)
            self.assertEqual(self.reported, result['raw_admission']['reported_sources'])
            roles = {sid: {'role': row['role'], 'basis': 'Fictional independent identity'}
                     for sid, row in self.review['source_roles'].items()}
            reader = PublishedCompany(self.root, 'EXAMPLE', '2025-02-01', 'UTC', roles)
            self.assertEqual([], reader.notes_errors)
            self.assertEqual('2025-01-02', reader.normalize_source_day({'source_id': self.sid}).isoformat())
            self.assertEqual(self.supplement['records'][0]['id'], reader.notes['notes'][0]['record_ids'][0])
            review_path = self.root.parent/'review.json'
            review_path.write_text(json.dumps(self.review))
            cmds = [[sys.executable, str(Path(admission.__file__)), '--raw', *map(str, self.paths),
                     '--review', str(review_path), '--reading-notes', str(self.notes_path)],
                    [sys.executable, str(Path(admission.NOTES.__file__)), str(self.notes_path),
                     '--data-files', *map(str, self.paths), '--reported-source-ids', *self.reported]]
            for cmd in cmds:
                run = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(0, run.returncode, run.stderr)

    def test_non_disclosure_requires_a_reported_source(self):
        self.prepare()
        note = self.notes['notes'][0]
        note.update(record_ids=[], source_ids=[self.sid], category='其他使用限制',
                    period_disclosure=dict(metric='拆分科目', start='2024-04-01',
                                           end='2024-06-30', status='not_disclosed'))
        def validate():
            return admission.NOTES.validate_package(self.notes, self.paths, reported_source_ids=self.reported)
        self.assertTrue(any('未披露事实' in e for e in validate()))
        note['source_ids'].extend(self.reported)
        self.assertEqual([], validate())

    def test_full_reference_universe_still_rejects_unknown_scope_cross_company_and_stale_bytes(self):
        self.prepare()
        def errors(notes=None, reported=None):
            return admission.NOTES.validate_package(notes or self.notes, self.paths,
                reported_source_ids=self.reported if reported is None else reported)
        self.assertEqual([], errors())
        altered = copy.deepcopy(self.notes)
        altered['notes'][0]['record_ids'] = ['data_00000000-0000-4000-8000-000000000998']
        self.assertTrue(any('目标记录不在' in e for e in errors(altered)))
        self.assertTrue(any('未知来源' in e for e in errors(reported=['unknown'])))
        self.assertTrue(any('来源覆盖不一致' in e for e in errors(reported=[])))
        self.raw['records'][0]['value']['raw'] = 'changed bytes'
        self.path.write_text(json.dumps(self.raw))
        self.assertTrue(any('来源内容已变化' in e for e in errors()))
        self.supplement['subject']['id'] = 'entity_00000000-0000-4000-8000-000000000999'
        self.supp_path.write_text(json.dumps(self.supplement))
        self.assertTrue(any('公司 ID 不一致' in e for e in errors()))
