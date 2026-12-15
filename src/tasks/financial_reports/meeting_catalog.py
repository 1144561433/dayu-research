"""Publish reviewed shareholder meeting materials, independently of fiscal selection."""
from pathlib import Path

from src.research_tools.artifacts import strict_json_loads
from src.tasks.financial_reports import meetings
from src.tasks.material_catalog import ROOT, Catalog, _local

SCHEMA = ROOT / 'schemas/shareholder-meeting-catalog/v1.0.0/schema.json'
FOLLOWUP = meetings.FOLLOWUP.relative_to(ROOT)
CATALOG = Path('output/股东大会.json')
TABLE = """## 会议资料

按资料最近新增日（北京时间）倒序排列。召开日采用会议当地日期。

| 最近新增 | 公司 | 召开日与场次 | 已归档资料 | 来源与限制 |
| --- | --- | --- | --- | --- |"""


def _load_events(root):
    state = strict_json_loads((root / FOLLOWUP).read_bytes())
    meetings.validate(state)
    return state['events']


def _check_event(root, event, tracked, existing_ids):
    key = event['event_id']
    receipt = event.get('history_receipt')
    if tracked is None and receipt:
        if receipt not in event['review_paths']:
            raise ValueError(f'历史接续缺少核验入口 {key}')
        tracked = strict_json_loads(_local(root, receipt).read_bytes())['historical_meetings'].get(key)
        if not tracked or tracked['files'] != {m['path']: m['sha256'] for m in event['materials']}:
            raise ValueError(f'历史接续版本不符 {key}')
    elif receipt:
        raise ValueError(f'已有跟进的场次不能使用历史接续 {key}')
    if not tracked or (event['company'], event['meeting_kind'], event['event_date'], event['title']) != (
            tracked['company'], tracked['kind'], tracked['meeting_date'], tracked['title']):
        raise ValueError(f'股东大会身份或日期与跟进不符 {key}')
    if receipt:
        return
    if tracked['status'] not in ('待补', '已结'):
        raise ValueError(f'不属于已召开且有资料的场次 {key}')
    if tracked['status'] == '待补' and not event['limitations']:
        raise ValueError(f'待补场次须注明缺口 {key}')
    prefix = f"{event['event_date']}_{event['meeting_kind']}"
    archives = {Path(item['path']).parts[:4] for item in event['materials']}
    if len(archives) != 1:
        raise ValueError(f'同场资料归档目录不一致 {key}')
    folder = archives.pop()[-1]
    if folder != prefix and not folder.startswith(prefix + '_'):
        raise ValueError(f'归档目录与会议日期或性质不符 {key}')


_catalog = Catalog(CATALOG, Path('output/公司公开活动资料.json'), SCHEMA, TABLE, '股东大会', _load_events, _check_event)
VIEW = _catalog.view
render = _catalog.render
validate = _catalog.validate
read_catalog = _catalog.read_catalog
publish = _catalog.publish


if __name__ == '__main__':
    _catalog.main()
