import re
import unittest

from src.website.files import Files
from src.website.render import render_markdown
from src.website.tests.helpers import fixture


class RenderTests(unittest.TestCase):
    def test_heading_uses_visible_inline_label_and_keeps_fragment_identity(self):
        temp, settings = fixture(); self.addCleanup(temp.cleanup)
        files = Files(settings.root, ['output'])
        raw = '[2025Q1](%E5%AD%A3%E5%BA%A6.md) **观察** `AI`'
        html, headings = render_markdown('## ' + raw + '\n\n## ' + raw, 'output/report/example.md', files)
        self.assertEqual([h['name'] for h in headings], ['2025Q1 观察 AI'] * 2)
        stem = re.sub(r'[^\w\u4e00-\u9fff-]+', '-', raw.lower()).strip('-')
        self.assertEqual([h['id'] for h in headings], [stem, stem + '-1'])
        for heading in headings:
            self.assertIn('id="' + heading['id'] + '"', html)
        self.assertNotIn('%E5', headings[0]['name'])

    def test_heading_content_is_not_executable_html(self):
        temp, settings = fixture(); self.addCleanup(temp.cleanup)
        html, headings = render_markdown('## [<img src=x onerror=alert(1)>](javascript:alert(1))', 'output/a.md', Files(settings.root, ['output']))
        self.assertNotIn('<img', html)
        self.assertNotIn('href="javascript:', html)

    def test_source_index_starts_closed_and_keeps_markdown_links_and_anchors(self):
        temp, settings = fixture()
        self.addCleanup(temp.cleanup)
        text = ('判断。[[1]](#n1)\n\n<details>\n\n<summary>展开注释与原件身份</summary>\n\n'
                '<a id="n1"></a> [原件](report.md)\n\n</details>\n\n`<details>`')
        html, _ = render_markdown(text, 'output/a.md', Files(settings.root, ['output']))
        self.assertIn('<details><summary>展开注释与原件身份</summary>', html)
        self.assertIn('<span id="n1"></span>', html)
        self.assertIn('href="#n1"', html)
        self.assertIn('/read?', html)
        self.assertIn('<code>&lt;details&gt;</code>', html)
