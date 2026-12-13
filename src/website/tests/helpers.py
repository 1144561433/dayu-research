from pathlib import Path
import json
import shutil
import tempfile

from src.website.config import Settings


PROJECT = Path(__file__).resolve().parents[3]


def register(root, name='示例公司', identifiers=None):
    path = root / 'records/companies' / (name + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    if identifiers is None:
        identifiers = ['NASDAQ: EXAMPLE', 'PRIVATE_IDENTIFIER']
    path.write_text(json.dumps({'schema_version': '0.1.0',
        'company': {'name': name, 'identifiers': identifiers},
        'operations': {'test': 'PRIVATE_OPERATION'}}, ensure_ascii=False))
    return path


class ScopeClient:
    def __init__(self, settings):
        self.settings = settings

    def call(self, method, **arguments):
        from src.website.registry import company_scope
        assert method == 'company_scope' and not arguments
        return company_scope(self.settings)


def fixture():
    # Keep Unix socket paths short and resolve the macOS /tmp symlink.
    temporary = tempfile.TemporaryDirectory(prefix='website-test-', dir=Path('/tmp').resolve())
    root = Path(temporary.name)
    data = json.loads((PROJECT / 'config/website.sample.json').read_text())
    # Keep fixtures disconnected even if the sample's execution defaults change.
    data['execution']['provider'] = None
    data['execution']['scheduler'].update(thread=None, remote=None)
    for rel in ('config/schedule/tasks', 'output/news/batch', 'output/report', 'output/transcript/季度总结', 'orch/data', 'records/disclosure', 'records/scheduler', 'handbook'):
        (root / rel).mkdir(parents=True)
    (root/'AGENTS.md').write_text('示例项目指令；无业务执行。')
    (root/'handbook/财报下载.md').write_text('示例下载协议；测试不访问网络。')
    for section in ('watchlist', 'disclosure_plan'):
        rel = data[section]['contract_directory']
        shutil.copytree(PROJECT / rel, root / rel)
    (root / data['watchlist']['path']).write_text(json.dumps({'companies': [{'company_id': 'example', 'display_name': '示例公司', 'enabled': True, 'securities': [{'market': 'US', 'ticker': 'EXAMPLE'}]}]}, ensure_ascii=False))
    example = json.loads((PROJECT / 'schemas/disclosure-plan/v0.1.0/example.json').read_text())
    (root / data['disclosure_plan']['path']).write_text(json.dumps(example, ensure_ascii=False))
    (root / 'config/schedule/crontab').write_text('CRON_TZ=Asia/Shanghai\n0 * * * * config/schedule/tasks/示例.md\n')
    (root / 'config/schedule/tasks/示例.md').write_text('# 示例任务\n只处理示例。')
    register(root)
    return temporary, Settings(root, data)
