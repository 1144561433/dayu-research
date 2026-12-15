import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import ValidationError

from src.tasks import material_catalog
from src.tasks.financial_reports import meeting_catalog as c
from src.tasks.ir_public_events import catalog as public


class MeetingCatalogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.record = dict(company='示例', title='2026 年第一次临时股东会', kind='临时股东大会',
                           meeting_date='2026-10-15', eligible_at=None, status='待补',
                           evidence='records/reviews/demo/check.json')
        self.track()
        self.put(self.record['evidence'], {})
        self.asset = dict(kind='reading', label='发言', path='1财报/示例/公司治理/2026-10-15_临时股东大会_1/发言.md',
                          source='公司', version='发布稿', preferred=True, preference_basis='公司发布')
        self.asset['sha256'] = material_catalog.digest(self.put(self.asset['path'], '正文'))
        self.event = dict(event_id='local-demo', company='示例', display_name='示例', ticker=None,
                          title=self.record['title'], meeting_kind=self.record['kind'], event_date='2026-10-15',
                          source_url=None, source_label=None, latest_added_date='2026-10-18',
                          limitations='未得回放', review_paths=[self.record['evidence']], materials=[self.asset])
        self.data = dict(schema_version='1.0.0', updated_on='2026-10-20', summary_md='',
                         events=[self.event], notes_md='')

    def put(self, name, value):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(value))
        return path

    def track(self, **changes):
        self.put(c.FOLLOWUP, dict(schema_version='0.1.0', companies={},
                                  events={'local-demo': dict(self.record, **changes)}))

    def test_preserve_history_and_resume_interrupted_pair(self):
        saved = c.publish(self.data, 'new', self.root)
        self.assertEqual(c.read_catalog(self.root), (self.data, saved))
        self.assertIn('10 月 15 日', (self.root / c.VIEW).read_text())
        self.assertFalse((self.root / public.VIEW).exists())
        base = saved['json_sha256']
        with self.assertRaisesRegex(ValueError, '历史'):
            c.publish(dict(self.data, events=[]), base, self.root)
        with patch.object(material_catalog, 'write_json', side_effect=OSError), self.assertRaises(OSError):
            self.data['notes_md'] = '补充说明'
            c.publish(self.data, base, self.root)
        with self.assertRaisesRegex(ValueError, '不一致'):
            c.read_catalog(self.root)
        c.publish(self.data, base, self.root)
        with self.assertRaisesRegex(ValueError, '重读'):
            c.publish(self.data, base, self.root)
        self.put(self.asset['path'], '不同版本')
        with self.assertRaisesRegex(ValueError, '文件版本'):
            c.read_catalog(self.root)

    def test_reject_wrong_meeting_and_unheld(self):
        for changes in [dict(company='乙'), dict(kind='年度股东大会'), dict(meeting_date='2026-09-10'),
                        dict(title='其他会议'), dict(status='已取消'),
                        dict(status='待召开', eligible_at='2026-10-15T00:00:00+08:00')]:
            self.track(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                c.publish(self.data, 'new', self.root)
        self.track()
        self.asset['path'] = self.asset['path'].replace('10-15', '10-14')
        self.put(self.asset['path'], '正文')
        with self.assertRaisesRegex(ValueError, '目录'):
            c.publish(self.data, 'new', self.root)
        self.asset['path'] = self.asset['path'].replace('公司治理', '研究参考')
        with self.assertRaises(ValidationError):
            c.publish(self.data, 'new', self.root)
        self.assertFalse((self.root / c.CATALOG).exists())

    def test_no_shared_ids_in_either_direction(self):
        self.put(public.CATALOG, self.data)
        with self.assertRaisesRegex(ValueError, 'ID 冲突'):
            c.publish(self.data, 'new', self.root)
        self.assertFalse((self.root / c.VIEW).exists())
        (self.root / public.CATALOG).unlink()
        c.publish(self.data, 'new', self.root)
        entry = dict(self.event)
        del entry['meeting_kind']
        self.put(public.FOLLOWUP, dict(events={'local-demo': entry}))
        with self.assertRaisesRegex(ValueError, 'ID 冲突'):
            public.publish(dict(self.data, events=[entry]), 'new', self.root)
        self.assertFalse((self.root / public.CATALOG).exists())

    def test_history_requires_verified_version_without_creating_followup(self):
        self.event['event_id'] = 'historical'
        with self.assertRaises(ValueError):
            c.publish(self.data, 'new', self.root)
        path = self.record['evidence']
        self.event['history_receipt'] = path
        self.put(path, dict(historical_meetings={'historical': dict(self.record, files={
            self.asset['path']: self.asset['sha256']})}))
        before = (self.root / c.FOLLOWUP).read_bytes()
        base = c.publish(self.data, 'new', self.root)['json_sha256']
        self.asset['sha256'] = material_catalog.digest(self.put(self.asset['path'], '未审核'))
        with self.assertRaisesRegex(ValueError, '接续版本'):
            c.publish(self.data, base, self.root)
        self.assertEqual(before, (self.root / c.FOLLOWUP).read_bytes())
