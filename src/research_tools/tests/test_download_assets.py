"""Mechanical boundaries from multi-company download failures; offline only."""
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from src.research_tools import sec_documents as sec, source_files as files
from src.research_tools.artifacts import sha256_bytes
from src.research_tools.disclosure_fetch import collect_cninfo
from src.research_tools.disclosures import hkex_target


def submission(body=b'<xbrl>\xff</xbrl>\n', newline=b'\n', name=b'facts.xml'):
    return newline.join([b'<SEC-DOCUMENT>', b'<DOCUMENT>', b'<TYPE>EX-101.INS',
        b'<SEQUENCE>1', b'<FILENAME>'+name, b'<TEXT>']) + newline + body + b'</TEXT>' + newline + b'</DOCUMENT>' + newline + b'</SEC-DOCUMENT>' + newline


class SECBytesTests(unittest.TestCase):
    def test_byte_ranges_preserve_newlines_and_non_utf8(self):
        for nl in (b'\n', b'\r\n'):
            body = b'\r\n<xbrl>\xff\xfe</xbrl>\r\n'
            raw = submission(body, nl)
            catalog = sec.parse_submission(raw)
            self.assertEqual(len(catalog['documents']), 1)
            self.assertTrue(catalog['documents'][0]['xbrl_attachment_candidate'])
            actual, receipt = sec.extract_document(raw, 0, representation='text')
            self.assertEqual(actual, body)
            self.assertEqual(receipt['output_sha256'], sha256_bytes(body))
            actual, receipt = sec.extract_document(raw, 0, representation='document')
            self.assertEqual(actual, raw[receipt['byte_range'][0]:receipt['byte_range'][1]])

    def test_repeated_filenames_are_not_silently_overwritten(self):
        result = sec.parse_submission(submission() + submission(b'<xbrl/>\n'))
        self.assertEqual(len(result['documents']), 2)
        self.assertIn('duplicate_filename', [x['code'] for x in result['diagnostics']])

    def test_truncation_and_ambiguous_headers_cannot_be_extracted(self):
        for raw in (submission().replace(b'</DOCUMENT>\n', b''),
                    submission().replace(b'<TEXT>\n', b''),
                    submission().replace(b'<TYPE>EX-101.INS', b'<TYPE>EX-101.INS\n<TYPE>OTHER')):
            with self.assertRaises(ValueError):
                sec.extract_document(raw, 0, representation='text')

    def test_inline_marker_without_financial_classification(self):
        c = sec.parse_submission(submission(b'<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"/>\n'))
        self.assertTrue(c['documents'][0]['inline_xbrl_marker'])
        self.assertNotIn('period', c['documents'][0])

    def test_parent_truncation_diagnostic_survives_valid_child_extraction(self):
        raw=submission().replace(b'</SEC-DOCUMENT>\n',b'')+b'<DOCUMENT>\n<TYPE>10-K\n'
        data,receipt=sec.extract_document(raw,0,representation='text')
        self.assertEqual(data,b'<xbrl>\xff</xbrl>\n')
        self.assertIn('unclosed_document',{d['code'] for d in receipt['source_diagnostics']})
        self.assertIn('submission_end_marker_missing',{d['code'] for d in receipt['source_diagnostics']})

    def test_multi_selection_parses_submission_only_once(self):
        raw=submission()
        with patch.object(sec,'parse_submission',wraps=sec.parse_submission) as parse:
            selected=sec.extract_documents(raw,[{'index':0,'representation':'document'},{'index':0,'representation':'text'}])
        self.assertEqual(parse.call_count,1);self.assertEqual(len(selected),2)

    def test_catalog_selection_shares_scan_but_cannot_change_byte_ranges(self):
        body = b'inline <TEXT>\ninline </DOCUMENT>\r\ninline <SEC-DOCUMENT>\n'
        raw = submission(body)

        def select(catalog):
            self.assertEqual(catalog['diagnostics'], [])
            item = catalog['documents'][0]
            item['text_range'][0] = 0
            return [{'index': item['index'], 'representation': 'text'}]

        with patch.object(sec, 'parse_submission', wraps=sec.parse_submission) as parse:
            selected = sec.extract_documents(raw, select)
        self.assertEqual(parse.call_count, 1)
        self.assertEqual(selected, [sec.extract_document(raw, 0, representation='text')])
        self.assertEqual(selected[0][0], body)

    def test_transport_is_an_explicit_derivation_preserving_payload_bytes(self):
        payload = b'<?xml version="1.0"?>\r\n<xbrl>\xff</xbrl>\n\n'
        self.assertIsNone(sec.unwrap_xml_transport(payload))
        for tag, nl in [(b'XML', b'\r\n'), (b'XBRL', b'\n')]:
            wrapped = b'<' + tag + b'>' + nl + payload + b'</' + tag + b'>' + nl
            text, receipt = sec.extract_document(submission(wrapped, nl), 0, representation='text')
            self.assertEqual(text, wrapped)
            value, info = sec.unwrap_xml_transport(text)
            self.assertEqual(info['source_sha256'], receipt['output_sha256'])
            self.assertEqual(info['output_sha256'], sha256_bytes(payload))
            self.assertEqual(value, text[slice(*info['byte_range'])])
            self.assertEqual(value, payload)
            self.assertEqual(info['content_review'], 'pending')
        for bad in (b'<XML>\nbody\n', b'<XML>\nbody\n</XBRL>\n', b'<XML>\n</XML>\n',
                    wrapped + b'extra', wrapped + wrapped, b'bad\n' + wrapped):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sec.unwrap_xml_transport(bad)


class FileRecordsTests(unittest.TestCase):
    def test_same_directory_alias_is_not_a_durable_source_or_trial_output(self):
        from src.research_tools import media_common, source_index
        for name in ('orch', 'records/companies'):
            (self.root / name).mkdir(parents=True)
        alias = self.root / 'ORCH'
        if not alias.exists() or not alias.samefile(self.root / 'orch'):
            self.skipTest('case-sensitive volume')
        (alias / 'report.xml').write_bytes(b'<root/>')
        self.record['path'] = 'ORCH/report.xml'
        self.assertFalse(files.check_records(self.bundle, project_root=self.root)['mechanical_checks_passed'])
        target = self.root / 'RECORDS/COMPANIES/trial.json'
        with patch.object(media_common, '_PROJECT_ROOT', self.root), patch.object(source_index, 'PROJECT', self.root):
            for check in (media_common.check_output_path, source_index._new_output):
                with self.assertRaises(ValueError):
                    check(target)
        self.assertFalse(target.exists())

    def test_incomplete_final_wav_frame(self):
        import struct
        import wave
        path = self.root / 'test.wav'
        with wave.open(str(path), 'wb') as wav:
            wav.setparams((2, 2, 8000, 0, 'NONE', 'not compressed'))
            wav.writeframes(bytes(8))
        raw = path.read_bytes()
        for size in (4, 5, 7, 8):
            path.write_bytes(raw[:4] + struct.pack('<I', 36+size) + raw[8:40] + struct.pack('<I', size) + bytes(size))
            self.assertEqual(files.inspect_format(path, 'wav')['status'], 'passed' if size % 4 == 0 else 'failed')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'report.xml').write_bytes(b'<root/>')
        self.record = {'id': 'doc', 'path': 'report.xml', 'bytes': 7, 'sha256': sha256_bytes(b'<root/>'),
                       'purpose': 'source', 'required_for_delivery': True}
        self.bundle = {'schema': 'source_files.v1', 'path_base': '.', 'files': [self.record]}

    def test_actual_identity_not_existence_controls_result(self):
        self.assertTrue(files.check_records(self.bundle, project_root=self.root)['mechanical_checks_passed'])
        (self.root / 'report.xml').write_bytes(b'<evil/>')
        d = files.check_records(self.bundle, project_root=self.root)['diagnostics']
        self.assertEqual(d[0]['code'], 'file_identity_mismatch')

    def test_required_evidence_in_orch_and_missing_reference(self):
        (self.root / 'orch').mkdir(); (self.root / 'orch/proof.txt').write_bytes(b'x')
        self.bundle['files'].append({'id': 'proof', 'path': 'orch/proof.txt', 'bytes': 1,
            'sha256': sha256_bytes(b'x'), 'purpose': 'review_evidence', 'required_for_delivery': False})
        self.record['checks'] = [{'kind': 'format', 'status': 'passed', 'evidence_ids': ['proof', 'missing']}]
        codes = {d['code'] for d in files.check_records(self.bundle, project_root=self.root)['diagnostics']}
        self.assertIn('required_check_evidence_at_temporary_path', codes)
        self.assertIn('missing_or_ambiguous_check_evidence', codes)

    def test_derivation_cycle(self):
        other=dict(self.record,id='copy')
        self.bundle['files'].append(other)
        for a,b in ((self.record,other),(other,self.record)):
            a['derived_from']=[{'id':b['id'],'sha256':b['sha256']}]
        result=files.check_records(self.bundle,project_root=self.root)
        self.assertIn('derivation_cycle',{d['code'] for d in result['diagnostics']})

    def test_duplicate_id_and_wrong_derivation_hash(self):
        self.bundle['files'].append(copy.deepcopy(self.record))
        self.record['derived_from'] = [{'id': 'unknown', 'sha256': 'f'*64}]
        codes = {d['code'] for d in files.check_records(self.bundle, project_root=self.root)['diagnostics']}
        self.assertEqual(codes, {'duplicate_file_id', 'invalid_derivation_reference'})

    def test_xml_and_office_format_are_independent_from_filename(self):
        self.assertEqual(files.inspect_format(self.root/'report.xml', 'xml')['status'], 'passed')
        self.assertEqual(files.inspect_format(self.root/'report.xml', 'xlsx')['status'], 'failed')
        p = self.root/'wrong.xlsx'
        with zipfile.ZipFile(p, 'w') as z: z.writestr('word/document.xml', '<x/>')
        self.assertEqual(files.inspect_format(p, 'zip')['status'], 'passed')
        self.assertEqual(files.inspect_format(p, 'xlsx')['status'], 'failed')
        with zipfile.ZipFile(p, 'w') as z:
            z.writestr('[Content_Types].xml', '<Types/>');z.writestr('xl/workbook.xml', '<workbook/>')
        self.assertEqual(files.inspect_format(p, 'xlsx')['status'], 'passed')

    def test_failed_check_without_evidence_rejected(self):
        self.record['checks'] = [{'kind': 'format', 'status': 'passed', 'evidence_ids': []}]
        with self.assertRaises(ValueError): files.validate_records(self.bundle)

    def test_orch_symlink_is_still_temporary(self):
        (self.root/'cache').mkdir();(self.root/'orch').symlink_to(self.root/'cache',target_is_directory=True)
        (self.root/'cache/report.xml').write_bytes(b'<root/>')
        self.record['path']='orch/report.xml'
        r=files.check_records(self.bundle,project_root=self.root)
        self.assertIn('required_artifact_only_at_temporary_path',{d['code'] for d in r['diagnostics']})

    def test_os_temp_outside_project_and_explicit_scratch_are_not_durable_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            proof = Path(temporary) / 'proof.txt'; proof.write_bytes(b'x')
            (self.root / 'linked-proof').symlink_to(proof)
            self.bundle['files'].append({'id': 'proof', 'path': 'linked-proof', 'bytes': 1,
                'sha256': sha256_bytes(b'x'), 'purpose': 'review_evidence', 'required_for_delivery': True})
            self.record['checks'] = [{'kind': 'format', 'status': 'passed', 'evidence_ids': ['proof']}]
            codes = {d['code'] for d in files.check_records(self.bundle, project_root=self.root)['diagnostics']}
            self.assertEqual(codes, {'required_artifact_only_at_temporary_path', 'required_check_evidence_at_temporary_path'})
        self.bundle['files'] = [self.record]; self.record.pop('checks')
        self.assertTrue(files.check_records(self.bundle, project_root=self.root)['mechanical_checks_passed'])
        result = files.check_records(self.bundle, project_root=self.root, temporary_roots=[self.root])
        self.assertEqual(result['diagnostics'][0]['code'], 'required_artifact_only_at_temporary_path')


class Response:
    def __init__(self, value, status=200):
        self.content = json.dumps(value).encode(); self.status_code = status
        self.url = 'https://www.cninfo.com.cn/new/hisAnnouncement/query'; self.headers = {}
        self.closed = False
    def close(self): self.closed = True


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.query = {'stock': '123456,org', 'column': 'szse', 'plate': 'sz', 'seDate': '2020-01-01~2020-12-31'}
    def row(self, identifier):
        return {'announcementId': identifier, 'secCode': '123456', 'orgId': 'org', 'adjunctUrl': 'a.pdf'}
    def test_pagination_saves_original_envelope_and_detects_duplicate(self):
        responses = [Response({'announcements': [self.row('a')], 'hasMore': True, 'totalAnnouncement': 2}),
                     Response({'announcements': [self.row('a')], 'hasMore': False, 'totalAnnouncement': 2})]
        seen = []
        def fetch(target): seen.append(target);return responses[len(seen)-1]
        result = collect_cninfo(self.query, 1, self.root/'run', max_pages=5, fetch=fetch)
        self.assertEqual([r['data']['pageNum'] for r in seen], [1,2])
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['diagnosis']['summary']['unique_ids'], 1)
        self.assertEqual((self.root/'run/page-00002.body').read_bytes(), responses[1].content)
        self.assertTrue(all(r.closed for r in responses))

    def test_missing_hasmore_and_http_failure_are_not_empty_success(self):
        for i, response in enumerate([Response({'announcements': []}), Response({'error': 'denied'}, 403)]):
            r = collect_cninfo(self.query, 1, self.root/str(i), max_pages=3, fetch=lambda _: response)
            self.assertEqual(r['status'], 'failed'); self.assertTrue(response.closed)
            self.assertTrue((self.root/str(i)/'page-00001.receipt.json').is_file())

    def test_max_pages_keeps_incomplete_status(self):
        response = Response({'announcements': [self.row('a')], 'hasMore': True, 'totalAnnouncement': 5})
        r = collect_cninfo(self.query, 1, self.root/'limit', max_pages=1, fetch=lambda _:response)
        self.assertEqual(r['status'], 'incomplete')
        self.assertIn('terminal_page_not_supplied', [d['code'] for d in r['diagnosis']['diagnostics']])

    def test_many_pages_are_not_repeatedly_reparsed_as_history(self):
        from src.research_tools import disclosure_fetch as fetcher
        checked=[];diagnose=fetcher.diagnose_pages
        def record(q,size,pages):checked.append(len(pages));return diagnose(q,size,pages)
        def fetch(target):
            n=target['data']['pageNum']
            return Response({'announcements':[self.row(str(n))],'totalAnnouncement':40,'hasMore':n<40})
        with patch.object(fetcher,'diagnose_pages',side_effect=record):
            result=collect_cninfo(self.query,1,self.root/'many',max_pages=40,fetch=fetch)
        self.assertEqual(result['status'],'collected_unreviewed')
        self.assertEqual(sum(checked),81)  # query validation + each page + one final cross-page pass

    def test_hkex_uses_explicit_parameters(self):
        q=hkex_target(name='example', stock_id='42', language='EN', start_date='2020-01-01', end_date='2020-12-31',
            search_type='0',document_type='',row_range=500,category={'t1code':'-2','t2Gcode':'-2','t2code':'-2'})
        self.assertEqual(q['query']['stockId'], '42'); self.assertIn('rowRange=500', q['url'])
        self.assertIn('t1code=-2', q['url'])


if __name__ == '__main__': unittest.main()
