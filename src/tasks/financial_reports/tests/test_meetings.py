import json
from pathlib import Path
import tempfile
import unittest

from jsonschema import ValidationError

from src.tasks.company_scope import select as watchlist
from src.tasks.financial_reports import meetings, run


AT = '2026-12-14T06:00:00+08:00'
ZONE = 'Asia/Shanghai'


def meeting(**changes):
    row = dict(company='示例', kind='年度股东大会', title='Annual Meeting of Stockholders',
               status='待召开', meeting_date='2026-12-13', eligible_at='2026-12-13T14:00:00-08:00',
               evidence='records/reviews/example/coverage.json')
    return {**row, **changes}


class MeetingSelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / 'companies'
        self.registry.mkdir()
        for name in ('示例', '示例二'):
            doc = dict(schema_version='0.1.0', company=dict(name=name, identifiers=['NASDAQ: XYZ', 'HKEX: 01234']))
            (self.registry / f'{name}.json').write_text(json.dumps(doc))
        self.followup = self.root / 'meetings.json'
        self.ir = self.root / 'events.json'

    def select(self, at=AT, **kwargs):
        return meetings.select(at, ZONE, directory=self.registry, followup=self.followup,
                               lookback_days=7, overlap_days=2, upcoming_days=30,
                               public_events=self.ir, **kwargs)

    def save(self, events, companies=None, digest=None):
        meetings.save_changes(expected_sha256=digest, companies=companies or {}, events=events, path=self.followup)

    def test_first_run_is_read_only_and_independent_of_fiscal_and_watchlist_skips(self):
        plan = self.root / 'plan.json'
        plan.write_text(json.dumps(dict(updated_at=AT, items=[])))
        self.assertEqual(run.select(plan, {}, AT, ZONE)['status'], 'skipped')
        disabled = self.root / 'watchlist.json'
        disabled.write_text(json.dumps(dict(disabled=['示例'])))
        selected = watchlist(self.registry, disabled)
        self.assertEqual([c['name'] for c in selected['companies'] if c['enabled']], ['示例二'])
        before = set(self.root.iterdir())
        result = self.select()
        self.assertTrue(result['inventory_required'])
        self.assertEqual(set(result['discovery']), {'示例', '示例二'})
        self.assertEqual(result['discovery']['示例']['start'], '2026-12-07')
        self.assertEqual(result['upcoming_until'], '2027-01-13')
        self.assertEqual(set(self.root.iterdir()), before)

    def test_time_gate_is_inclusive_and_old_pending_survives_discovery_window(self):
        prior = dict(through='2026-12-12T21:00:00Z', evidence='records/reviews/previous/task.json')
        self.save({'annual': meeting(), 'special': meeting(kind='临时股东大会', title='EGM',
                   eligible_at='2026-12-13T14:01:00-08:00'),
                   'unknown': meeting(status='待核日期', meeting_date=None, eligible_at=None),
                   'replay': meeting(status='待补', meeting_date='2026-06-01', eligible_at=None),
                   'done': meeting(status='已结'), 'cancelled': meeting(status='已取消')},
                  companies={'示例': prior})
        result = self.select()
        self.assertEqual(result['discovery']['示例']['start'], '2026-12-11')
        self.assertEqual(set(result['review']), {'annual', 'replay', 'unknown'})
        self.assertEqual(set(result['waiting']), {'special'})
        self.assertIn('special', self.select('2026-12-14T06:01:00+08:00')['review'])

    def test_transfer_and_legacy_titles_remain_leads_only(self):
        self.save({'closed': meeting(status='已结', ir_event_id='old')})
        events = {key: dict(title=title, company='示例') for key, title in {
            'old': 'AGM 2026', 'agm': 'Annual Meeting of Stockholders',
            'egm': 'Extraordinary General Meeting', 'sp': 'Special Meeting of Shareholders',
            'zh': '临时股东会', 'hk': '股東週年大會', 'ordinary': 'Annual Investor Conference',
            'day': 'Investor Day', 'call': 'Q4 Earnings Call'}.items()}
        events['transfer'] = dict(company='示例', meeting_kind='临时股东大会', title='会议回放')
        events['other'] = dict(company='示例二', title='AGM')
        self.ir.write_text(json.dumps(dict(schema_version=1, events=events)))
        result = self.select(names=['示例'])
        self.assertEqual(set(result['ir_leads']), {'old', 'agm', 'egm', 'sp', 'zh', 'hk', 'transfer'})
        self.assertEqual(result['ir_leads']['old']['linked_event'], 'closed')
        events['old']['evidence'] = 'revised'
        self.ir.write_text(json.dumps(dict(schema_version=1, events=events)))
        fresh = self.select(names=['示例'])['ir_leads']
        self.assertNotEqual(fresh['old']['evidence_sha256'], result['ir_leads']['old']['evidence_sha256'])
        self.assertEqual(fresh['agm'], result['ir_leads']['agm'])
        events['old']['title'] = '会议回放修订版'
        self.ir.write_text(json.dumps(dict(schema_version=1, events=events)))
        self.assertEqual(self.select()['ir_leads']['old']['linked_event'], 'closed')
        events['old']['company'] = '示例二'
        self.ir.write_text(json.dumps(dict(schema_version=1, events=events)))
        self.assertIn('主体冲突', self.select()['ir_error'])
        self.assertEqual(result['review'], {})
        self.assertEqual(list(result['companies']), ['示例'])

    def test_reschedule_preserves_identity_other_rows_and_prevents_stale_writes(self):
        self.save({'m': meeting(), 'other': meeting(company='示例二')})
        digest = self.select()['followup_sha256']
        self.save({'m': meeting(meeting_date='2027-01-05', eligible_at='2027-01-05T08:00:00-08:00')},
                  digest=digest)
        with self.assertRaises(ValueError):
            self.save({'m': meeting()}, digest=digest)
        self.assertEqual(set(self.select()['waiting']), {'m'})
        self.assertEqual(set(self.select()['review']), {'other'})
        with self.assertRaises(ValueError):
            self.save({'m': meeting(company='示例二')}, digest=self.select()['followup_sha256'])

    def test_reviewed_window_and_link_cannot_be_overwritten_or_duplicated(self):
        row = meeting(ir_event_id='source')
        prior = dict(through=AT, evidence='records/reviews/previous/task.json')
        self.save({'agm': row}, companies={'示例': prior})
        digest = self.select()['followup_sha256']
        for changes in ({'agm': meeting()}, {'other': row}):
            with self.assertRaises(ValueError):
                self.save(changes, digest=digest)
        with self.assertRaises(ValueError):
            self.save({}, companies={'示例': dict(prior, through='2026-12-12T00:00:00Z')}, digest=digest)
        self.assertEqual(self.select()['followup_sha256'], digest)

    def test_public_handoff_conflict_does_not_suppress_independent_meeting_checks(self):
        self.save({'agm': meeting(ir_event_id='source')})
        self.ir.write_text(json.dumps(dict(schema_version=1, events={
            'source': dict(company='示例二', title='AGM')})))
        result = self.select()
        self.assertIn('主体冲突', result['ir_error'])
        self.assertIn('agm', result['review'])

    def test_invalid_input_never_means_empty_scope_or_success(self):
        with self.assertRaises(ValueError):
            self.select(names=['未知'])
        with self.assertRaises(ValueError):
            self.select(at='2026-12-14T06:00:00')
        with self.assertRaises(ValidationError):
            self.save({'e': meeting(kind='投资者日')})
        with self.assertRaises(ValidationError):
            self.save({'e': meeting(eligible_at=None)})
        with self.assertRaises(ValueError):
            self.save({'e': meeting(eligible_at='2026-12-14T06:00:00')})
        self.assertFalse(self.followup.exists())
        self.ir.write_text('{}')
        result = self.select()
        self.assertIn('ir_error', result)
        self.assertIn('示例', result['discovery'])
        self.followup.write_text('{"schema_version":1,"schema_version":2}')
        with self.assertRaises(ValueError):
            self.select()
