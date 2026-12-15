"""Validated business paths. OS permissions are generated separately at trusted install."""
import json
from pathlib import Path, PurePosixPath
import re

from .network import NetworkPolicy


BUSINESS = {'1财报', 'config', 'data', 'handbook', 'orch', 'records', 'output', 'schemas', 'src'}


def relative(value):
    if not isinstance(value, str) or not value or '\\' in value or '\x00' in value:
        raise ValueError('无效项目相对路径')
    path = PurePosixPath(value)
    if path.is_absolute() or any(x in ('', '.', '..') for x in value.split('/')):
        raise ValueError('路径必须相对项目根目录，不能含 . 或 ..')
    if path.parts[0] not in BUSINESS:
        raise ValueError('路径超出已确认业务范围')
    return str(path)


def unique_json(content):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('JSON 含重复键')
            result[key] = value
        return result
    return json.loads(content, object_pairs_hook=pairs)


class Settings:
    def __init__(self, root, data, contracts=None):
        self.root = Path(root).resolve(strict=True)
        self.data = data
        self.network = NetworkPolicy(data)
        self.contracts = Path(contracts) if contracts else self.root
        for section in ('watchlist', 'disclosure_plan'):
            relative(data[section]['path'])
            contract = relative(data[section]['contract_directory'])
            if not contract.startswith('schemas/'):
                raise ValueError('契约必须在 schemas 下')
        for section in ('news', 'reports', 'transcript'):
            if not relative(data[section]['directory']).startswith('output/'):
                raise ValueError('最终产物必须在 output 下')
            pattern = data[section]['include']
            if not isinstance(pattern, str) or pattern.startswith('/') or '..' in pattern or '\\' in pattern:
                raise ValueError('无效文件匹配模式')
        aliases = data['transcript'].get('company_prefixes', {})
        if not isinstance(aliases, dict):
            raise ValueError('公司文件前缀映射必须是对象')
        for values in aliases.values():
            if not isinstance(values, list) or not values or any(not isinstance(x, str) or not x.strip() or any(c in x for c in '/\\\r\n') for x in values):
                raise ValueError('显式文件前缀必须为非空字符串数组，并覆盖自动代码匹配')
        for path in [*data['linked_roots'], data['transcript']['linked_quarterly_directory']]:
            relative(path)
            if path.split('/')[0] not in ('1财报', 'data', 'orch', 'records', 'output'):
                raise ValueError('来源链接目录超出展示范围')
        # The registry is private to A even when document link roots are customized.
        for path in self.public_roots + [data[k]['path'] for k in ('watchlist', 'disclosure_plan')]:
            parts = PurePosixPath(path.casefold()).parts
            if parts == ('config', 'setting.json'):
                raise ValueError('网站不能开放本机 SEC 设置')
            if parts == ('records',) or parts[:2] == ('records', 'companies'):
                raise ValueError('网站展示和名单路径不能开放公司登记目录')
        for key, entry in data['execution']['protocols'].items():
            if not re.fullmatch('[a-z][a-z0-9_-]*', key) or not relative(entry['path']).startswith('handbook/'):
                raise ValueError('无效协议登记')
        scheduler = data['execution']['scheduler']
        for key in ('tasks_directory', 'crontab', 'state', 'receipts_directory'):
            relative(scheduler[key])
        remote = scheduler['remote']
        if remote is not None and (not isinstance(remote, str) or not remote.startswith('unix:///') or any(ord(c) < 32 for c in remote) or any(c in remote for c in '?#') or '..' in remote.split('/')):
            raise ValueError('调度端点必须是固定本机 unix:///绝对路径')
        import uuid
        if scheduler['thread'] is not None:
            uuid.UUID(scheduler['thread'])
        if remote and not scheduler['thread']:
            raise ValueError('配置调度端点时必须固定目标线程')
        provider = data['execution']['provider']
        if provider is not None and not re.fullmatch('[a-z0-9-]{1,40}', provider):
            raise ValueError('无效 runner provider')

    @classmethod
    def load(cls, root, path, contracts=None):
        return cls(root, unique_json(Path(path).read_bytes()), contracts)

    def path(self, section, key='path'):
        return self.root / self.data[section][key]

    @property
    def shared_watchlist(self):
        return self.data['watchlist']['path'] == 'config/watchlist.json'

    @property
    def public_roots(self):
        return list(dict.fromkeys([self.data[x]['directory'] for x in ('news', 'reports', 'transcript')] +
                                 [self.data['transcript']['linked_quarterly_directory']] + self.data['linked_roots']))
