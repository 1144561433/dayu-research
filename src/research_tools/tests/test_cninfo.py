"""Saved-response mechanics, including incomplete/mixed queries and empty results."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest

from src.research_tools.cninfo import diagnose_pages, main


QUERY = {"stock": "123456,org1", "column": "szse", "plate": "sz", "seDate": "2024-01-01~2024-12-31"}


def page(number=1, identifiers=("a",), total=1, more=False):
    return {"page_num": number, "payload": {"announcements": [
        {"announcementId": x, "secCode": "123456", "orgId": "org1", "adjunctUrl": "file.pdf", "announcementTitle": "Original title"}
        for x in identifiers], "totalAnnouncement": total, "hasMore": more, "totalpages": 0}}


class CNINFOResponseTests(unittest.TestCase):
    def codes(self, pages, size=1):
        return {d['code'] for d in diagnose_pages(QUERY, size, pages)['diagnostics']}

    def test_complete_preserves_raw_and_does_not_infer_page_count(self):
        pages = [page(1, ('a',), 2, True), page(2, ('b',), 2, False)]
        before = deepcopy(pages)
        result = diagnose_pages(QUERY, 1, pages)
        self.assertTrue(result['supplied_response_coverage_complete'])
        self.assertEqual(result['records'][0]['raw'], pages[0]['payload']['announcements'][0])
        self.assertEqual(pages, before)
        self.assertEqual(result['business_coverage'], 'unreviewed')
        self.assertFalse(result['diagnostics'])

    def test_missing_terminal_and_gap_are_incomplete(self):
        self.assertIn('terminal_page_not_supplied', self.codes([page(1, ('a',), 2, True)]))
        self.assertIn('pages_not_contiguous_from_one', self.codes([page(2)]))

    def test_duplicate_conflict_and_changed_total_kept(self):
        a, b = page(1, ('a',), 2, True), page(2, ('a',), 3)
        result = diagnose_pages(QUERY, 1, [a, b])
        self.assertEqual(len(result['records']), 2)
        self.assertIn('duplicate_announcement', {x['code'] for x in result['diagnostics']})
        b['payload']['announcements'][0]['announcementTitle'] = 'Different'
        self.assertIn('conflicting_announcement', self.codes([a, b]))
        self.assertIn('total_changed_between_pages', self.codes([a, b]))

    def test_empty_is_not_disclosure_absence(self):
        p = page(1, (), 0)
        p['payload']['announcements'] = None
        result = diagnose_pages(QUERY, 30, [p])
        self.assertTrue(result['supplied_response_coverage_complete'])
        self.assertEqual(result['business_coverage'], 'unreviewed')
        self.assertIn('empty_response_not_disclosure_absence', self.codes([p], 30))

    def test_unknown_total_and_malformed_envelopes_fail_or_diagnose(self):
        p = page(); del p['payload']['totalAnnouncement']
        self.assertIn('total_unavailable', self.codes([p]))
        for field, value in [('hasMore','false'), ('hasMore',0), ('announcements',{}), ('totalAnnouncement',True), ('totalAnnouncement',-1)]:
            with self.subTest(field=field, value=value):
                p = page();p['payload'][field] = value
                with self.assertRaises(ValueError): diagnose_pages(QUERY, 1, [p])

    def test_mixed_issuer_is_not_accepted(self):
        p = page();p['payload']['announcements'][0].update(secCode='999999', orgId='org2')
        self.assertTrue({'stock_code_mismatch_or_missing','org_id_mismatch_or_missing'} <= self.codes([p]))

    def test_sequence_counts_and_identity_gaps(self):
        self.assertIn('response_after_terminal_page', self.codes([page(), page(2, ('b',), 2)]))
        self.assertIn('duplicate_page_number', self.codes([page(), page()]))
        self.assertIn('nonterminal_short_page', self.codes([page(1, ('a',), 2, True)], 30))
        p = page(); p['payload']['announcements'][0].pop('announcementId')
        p['payload']['announcements'][0].pop('adjunctUrl')
        self.assertTrue({'announcement_id_missing_or_invalid','attachment_url_missing'} <= self.codes([p]))
        self.assertIn('rows_exceed_page_size', self.codes([page(1, ('a','b'), 2)]))
        self.assertIn('zero_total_conflict', self.codes([page(1, ('a',), 0)]))

    def test_invalid_request_and_empty_input(self):
        for query in [{}, {**QUERY,'seDate':None}, {**QUERY,'seDate':'2024-12-31~2024-01-01'}, {**QUERY,'pageNum':1}]:
            with self.assertRaises(ValueError): diagnose_pages(query, 1, [page()])
        with self.assertRaises(ValueError): diagnose_pages(QUERY, 1, [])
        with self.assertRaises(ValueError): diagnose_pages(QUERY, True, [page()])

    def test_per_page_size_is_rejected_instead_of_ignored(self):
        for declared_size in (1, 30):
            with self.subTest(declared_size=declared_size):
                entry = {**page(), 'page_size': declared_size}
                with self.assertRaisesRegex(ValueError, 'per-page page_size'):
                    diagnose_pages(QUERY, 1, [entry])

    def test_cli_rejects_per_page_only_and_conflicting_sizes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            response = root / 'page.json'
            response.write_text(json.dumps(page()['payload']))
            for shared_size in (None, 1, 30):
                with self.subTest(shared_size=shared_size):
                    value = {'query': QUERY, 'pages': [
                        {'page_num': 1, 'page_size': 30, 'path': response.name}]}
                    if shared_size is not None:
                        value['page_size'] = shared_size
                    manifest = root / 'manifest.json'
                    manifest.write_text(json.dumps(value))
                    output = root / f'report-{shared_size}.json'
                    stderr = io.StringIO()
                    with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
                        main(['--manifest', str(manifest), '--output', str(output)])
                    self.assertEqual(error.exception.code, 2)
                    self.assertIn('manifest top level', stderr.getvalue())
                    self.assertFalse(output.exists())

    def test_cli_snapshot_hash_no_clobber_and_changed_input(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); response=root/'page.json';manifest=root/'manifest.json';output=root/'report.json'
            response.write_text(json.dumps(page()['payload']))
            manifest.write_text(json.dumps({'query':QUERY,'page_size':1,'pages':[{'page_num':1,'path':'page.json'}]}))
            args=['--manifest',str(manifest),'--output',str(output)]
            with redirect_stdout(io.StringIO()): self.assertEqual(main(args), 0)
            result=json.loads(output.read_text());self.assertEqual(result['summary']['rows'],1)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit): main(args)
            item=json.loads(manifest.read_text());item['pages'][0]['sha256']=result['inputs']['responses'][0]['sha256']
            manifest.write_text(json.dumps(item));response.write_text('{}')
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(['--manifest',str(manifest),'--output',str(root/'new.json')])
            self.assertFalse((root/'new.json').exists())


if __name__ == '__main__':
    unittest.main()
