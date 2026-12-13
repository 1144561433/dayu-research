import os
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from src.research_tools.document_preview import _prepare_images, markdown_sections, preview_documents


class SectionTests(unittest.TestCase):
    def test_literal_image_text_and_repeated_real_image(self):
        sections, _, _ = markdown_sections('<div>Note</div>\n&lt;img src="unused.png"&gt;')
        self.assertIn('&lt;img', sections[0])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'same.png'
            cache = {}
            for raw in (b'first', b'second'):
                path.write_bytes(raw)
                _, resources, images, issues = _prepare_images(
                    sections[0]+'<img src="same.png">', Path(tmp), cache)
                self.assertEqual((len(images), issues), (1,[]))
                self.assertEqual(next(iter(resources.values()))[0], b'first')

    def test_top_level_comment(self):
        from src.research_tools.document_preview import markdown_sections
        sections,_,_=markdown_sections('<!-- <img src="hidden.png"> -->\n\n## Title')
        self.assertNotIn('hidden.png',''.join(sections))

    def test_image_view_fragment_is_not_silently_discarded(self):
        with tempfile.TemporaryDirectory() as directory:
            svg = Path(directory) / "view.svg"
            svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
            _, resources, identities, issues = _prepare_images('<img src="view.svg#right">', Path(directory))
        self.assertEqual(resources, {})
        self.assertEqual(identities, [])
        self.assertEqual(issues[0]['code'], 'image_unavailable')
        self.assertIn('fragments', issues[0]['error'])

    def test_fences_and_nested_html_do_not_create_sections(self):
        sections, styles, removed = markdown_sections(
            '# Title\n\n```md\n## not a section\n```\n\n## Real\n\n<details><summary>X</summary><h2>Nested</h2></details>')
        self.assertEqual(len(sections), 2)
        self.assertIn('## not a section', sections[0])
        self.assertIn('<details>', sections[1])
        self.assertEqual(removed, [])


@unittest.skipUnless(os.environ.get("RESEARCH_PREVIEW_BROWSER_TESTS") == "1", "Explicit local browser test run required")
class BrowserTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[3] / "orch/workpapers"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.image = self.path / "图.png"
        Image.new("RGB", (120, 80), "red").save(self.image)
        self.doc = self.path / "draft.md"

    def run_preview(self, text, **kwargs):
        self.doc.write_text(text)
        return preview_documents([self.doc], self.path / "output", **kwargs)

    def test_images_details_hash_binding_and_pending_visual_status(self):
        result = self.run_preview('# 图证\n\n![Relative](图.png)\n\n'
            f'<details><summary>折叠</summary><img src="{self.image}"></details>')
        doc = result["documents"][0]
        section = doc["sections"][0]
        self.assertEqual(result["issue_count"], 0)
        self.assertEqual(result["visual_review"], "pending")
        self.assertTrue(section["states"][0]["layout"]["images"][1]["closed_details"])
        self.assertFalse(section["states"][1]["layout"]["images"][1]["hidden"])
        self.assertEqual(section["image_inputs"][0]["sha256"], section["image_inputs"][1]["sha256"])
        self.assertFalse(list((self.path / "output").glob('*.html')))
        self.assertEqual(self.doc.read_text().splitlines()[0], '# 图证')

    def test_overflow_hidden_broken_and_remote_resources_fail(self):
        result = self.run_preview('# Checks\n\n<pre>' + 'a'*1000 + '</pre>\n\n'
            '<img style="display:none" src="图.png"><img style="visibility:collapse" src="图.png">\n\n![bad](missing.png)\n\n![remote](https://example.invalid/test.png)',
            screenshot_sections=())
        section = result["documents"][0]["sections"][0]
        codes = {i["code"] for s in section["states"] for i in s["issues"]}
        self.assertTrue({'horizontal_overflow', 'hidden_or_zero_image', 'broken_image'} <= codes)
        self.assertEqual([i['index'] for i in section['states'][0]['issues'] if i['code'] == 'hidden_or_zero_image'], [0, 1])
        self.assertIn('image_unavailable', {i["code"] for i in section["issues"]})
        self.assertTrue(all(url.startswith('http://preview.invalid/') for url in section["blocked_requests"]))

    def test_script_cannot_hide_content_and_active_element_is_reported(self):
        result = self.run_preview('<script>document.body.innerHTML=""</script>\n\n# Present\n\n![图](图.png)')
        doc = result["documents"][0]
        self.assertEqual(doc["removed_active_elements"], ['script'])
        self.assertEqual(doc["sections"][0]["states"][0]["layout"]["headings"], ['Present'])
        self.assertGreater(result["issue_count"], 0)

    def test_empty_document_and_unfulfilled_screenshot_request(self):
        result = self.run_preview('  ', screenshot_sections=[4])
        doc = result["documents"][0]
        self.assertIn('screenshot_section_missing', {i['code'] for i in doc['issues']})
        self.assertIn('empty_rendered_section', {i['code'] for i in doc['sections'][0]['states'][0]['issues']})


if __name__ == "__main__":
    unittest.main()
