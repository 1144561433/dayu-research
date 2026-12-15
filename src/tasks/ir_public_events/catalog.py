"""Publish the reviewed public-event catalog and its Markdown view. No discovery."""
import json
from pathlib import Path

from src.tasks.material_catalog import ROOT, Catalog, digest

SCHEMA = ROOT / 'schemas/ir-public-events/v1.0.0/schema.json'
FOLLOWUP = Path('records/disclosure/公司公开活动资料跟进.json')
CATALOG = Path('output/公司公开活动资料.json')
TABLE = """## 发言与录音

按最近新增资料的北京时间倒序排列。活动日期按主办方口径。复用、迁址和单纯转码不计为新增。

| 最近新增 | 公司 | 活动日期与场次 | 阅读与收听 | 来源和限制 |
| --- | --- | --- | --- | --- |"""


def _versions(value):
    """Follow-up records keep older reviewed editions under media_execution."""
    if isinstance(value, dict):
        if isinstance(value.get('path'), str) and isinstance(value.get('sha256'), str):
            yield value['path'], value['sha256']
        for child in value.values():
            yield from _versions(child)
    elif isinstance(value, list):
        for child in value:
            yield from _versions(child)


def _load_events(root):
    return json.loads((root / FOLLOWUP).read_bytes())['events']


def _check_event(root, event, tracked, existing_ids):
    key = event['event_id']
    if not tracked or tracked['event_id'] != key or tracked['company'] != event['company']:
        raise ValueError(f'与跟进身份不一致 {key}')
    actual = tracked.get('event_date_original')
    if actual and event['event_date'] and actual != event['event_date']:
        raise ValueError(f'与活动日期不一致 {key}')
    if existing_ids is not None and key not in existing_ids and tracked.get('meeting_kind'):
        raise ValueError(f'股东大会不可新增到公开活动清单 {key}')
    versions = set(_versions(tracked))
    for item in event['materials']:
        if item['kind'] in ('reading', 'audio') and (item['path'], item['sha256']) not in versions:
            raise ValueError(f'跟进记录未关联同场稿件或录音版本 {key}')


_catalog = Catalog(CATALOG, Path('output/股东大会.json'), SCHEMA, TABLE, '活动', _load_events, _check_event)
VIEW = _catalog.view
render = _catalog.render
validate = _catalog.validate
read_catalog = _catalog.read_catalog
publish = _catalog.publish
main = _catalog.main


if __name__ == '__main__':
    main()
