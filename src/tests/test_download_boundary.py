"""The download protocol and shared tools must remain usable without the scheduler."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class DownloadBoundaryTests(unittest.TestCase):
    def test_handbook_does_not_depend_on_individual_schedule_tasks(self):
        tasks = [p.name for p in (ROOT / 'config/schedule/tasks').glob('*.md')]
        self.assertTrue(tasks)
        for protocol in (ROOT / 'handbook').glob('*.md'):
            content = protocol.read_text(encoding='utf-8')
            for task in tasks:
                with self.subTest(protocol=protocol.name, task=task):
                    self.assertNotIn(task, content)

    def test_financial_stages_reference_only_peers_and_upstream_protocols(self):
        stages = [('财报下载',), ('财务数据提取', 'Normalize'),
                  ('财务数据读取', '财务衍生计算规则'), ('财务数据展示',), ('portfolio管理',)]
        for i, stage in enumerate(stages):
            for source in stage:
                content = (ROOT / 'handbook' / (source + '.md')).read_text(encoding='utf-8')
                for later in stages[i + 1:]:
                    for target in later:
                        with self.subTest(source=source, target=target):
                            self.assertNotIn(target + '.md', content)

    def test_shared_download_paths_do_not_point_back_to_tasks(self):
        tools = ROOT / 'src/research_tools'
        paths = [ROOT / 'handbook/财报下载.md', tools / 'WORKFLOW.md', tools / 'README.md',
                 tools / 'BROWSER_RUNTIME.md', tools / 'capture.py', tools / 'disclosures.py',
                 tools / 'disclosure_fetch.py']
        for path in paths:
            with self.subTest(path=path.name):
                self.assertNotRegex(path.read_text(encoding='utf-8'),
                                    r'(?:src[./]|\.\./|config/schedule/|from \.\.)tasks\b')
