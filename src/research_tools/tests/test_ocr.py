import io
import contextlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import struct
import zlib
from unittest.mock import patch

from PIL import Image

from src.research_tools.ocr import parse_tesseract_tsv, run_ocr, vision_words
from src.research_tools import ocr


HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
TSV = HEADER + '5\t1\t1\t1\t1\t1\t10\t20\t30\t40\t0\t"1,234\n' + '5\t1\t1\t1\t1\t2\t50\t20\t20\t40\t95.5\t(56)"\n'


class OCRTests(unittest.TestCase):
    def setUp(self):
        platform_mock = patch("src.research_tools.ocr.platform.platform", return_value="synthetic-test-platform")
        platform_mock.start()
        self.addCleanup(platform_mock.stop)
        root = Path(__file__).resolve().parents[3] / "orch/workpapers"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.image = self.path / "image.png"
        Image.new("RGB", (100, 80), "white").save(self.image)

    def test_tsv_quotes_do_not_join_rows_or_change_signs(self):
        words = parse_tesseract_tsv(TSV)
        self.assertEqual([w["text"] for w in words], ['"1,234', '(56)"'])
        self.assertEqual(words[0]["confidence"], 0)
        self.assertEqual(words[0]["bbox"], [10, 20, 40, 60])

    def test_tsv_empty_and_malformed_are_distinct(self):
        self.assertEqual(parse_tesseract_tsv(HEADER), [])
        for text in ["", TSV.replace("95.5", "NaN"), TSV + "5\t1\n", TSV.replace("\t30\t", "\t-30\t")]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_tesseract_tsv(text)
        with self.assertRaises(ValueError):
            parse_tesseract_tsv(HEADER.rstrip()+'\ttext\n')

    def test_invalid_worker_observation_does_not_abort_the_next_image(self):
        good = dict(bbox_bottom_left_normalized=[0,0,.2,.3],candidates=[dict(text='5',confidence=.9)])
        invalid = [None, dict(good,bbox_bottom_left_normalized=[0,0,-.1,.2]),
                   dict(good,candidates=[dict(text='5',confidence=1.4)]),
                   dict(good,candidates=[dict(text='5',confidence=float('nan'))])]
        replies = [subprocess.CompletedProcess([],0,json.dumps(dict(revision=1,observations=[v])).encode(),b'')
                   for v in [*invalid,good]]
        with patch.object(ocr.sys,'platform','darwin'), patch.object(ocr.subprocess,'run',side_effect=replies):
            result=run_ocr([self.image]*len(replies),self.path/'results',engines=('vision',))
        self.assertEqual([i['runs'][0]['status'] for i in result['items']], ['error']*4+['recognized'])

    def test_vision_coordinates_and_original_candidates(self):
        candidates = [{"text": "$1.20", "confidence": 0.7}, {"text": "51.20", "confidence": 0.6}]
        result = vision_words({"observations": [{"bbox_bottom_left_normalized": [0.1, 0.2, 0.3, 0.4],
                                                "candidates": candidates}]}, 100, 200)[0]
        for actual, expected in zip(result["bbox"], [10, 80, 40, 160]):
            self.assertAlmostEqual(actual, expected)
        self.assertEqual(result["candidates"], candidates)

    def test_partial_language_load(self):
        def run(command,**kwargs):
            if "--version" in command:
                return subprocess.CompletedProcess(command,0,b"",b"")
            return subprocess.CompletedProcess(command,0,TSV.encode(),b"Failed loading language 'test'")
        with patch("src.research_tools.ocr.subprocess.run",side_effect=run):
            result=run_ocr([self.image],self.path/"partial")
        self.assertEqual(result["needs_review"],1)
        self.assertIn("tesseract_error",result["runtime"])
        self.assertTrue(result["items"][0]["runs"][0]["observations"])

    def test_engine_uses_snapshot_even_when_source_changes(self):
        original = self.image.read_bytes()
        def run(command, **kwargs):
            if "--version" in command:
                return subprocess.CompletedProcess(command, 0, b"tesseract 5.test\n", b"")
            self.image.write_bytes(b"changed after snapshot")
            self.assertEqual(Path(command[1]).read_bytes(), original)
            return subprocess.CompletedProcess(command, 0, TSV.encode(), b"warning")
        with patch("src.research_tools.ocr.subprocess.run", side_effect=run):
            report = run_ocr([self.image], self.path / "result")
        self.assertEqual(report["needs_review"], 0)
        self.assertEqual(report["visual_review"], "pending")
        run = report["items"][0]["runs"][0]
        self.assertEqual(Path(run["raw_output"]["path"]).read_bytes(), TSV.encode())
        self.assertEqual(Path(run["stderr"]["path"]).read_bytes(), b"warning")

    def test_failure_empty_timeout_and_next_image_preserved(self):
        for failure in [subprocess.CompletedProcess([], 2, b"", b"engine error"),
                        subprocess.CompletedProcess([], 0, HEADER.encode(), b""),
                        subprocess.TimeoutExpired("ocr", 1, output=b"partial")]:
            with self.subTest(failure=failure):
                out = self.path / str(len(list(self.path.iterdir())))
                def run(command, **kwargs):
                    if "--version" in command:
                        return subprocess.CompletedProcess(command, 0, b"test\n", b"")
                    if isinstance(failure, Exception):
                        raise failure
                    return failure
                with patch("src.research_tools.ocr.subprocess.run", side_effect=run):
                    report = run_ocr([self.image, self.image], out)
                self.assertEqual(report["needs_review"], 2)
                self.assertEqual(len(report["items"]), 2)
                self.assertTrue((out / "report.json").is_file())

    def test_output_boundary_no_overwrite_and_bad_image(self):
        with patch.object(ocr.sys, 'platform', 'darwin'):
            with self.assertRaises(ValueError):
                run_ocr([self.image], self.path.parents[2] / "data/ocr-forbidden-test", engines=["vision"])
            with self.assertRaises(FileExistsError):
                run_ocr([self.image], self.path, engines=["vision"])
            self.image.write_bytes(b"not an image")
            report = run_ocr([self.image], self.path / "bad-image", engines=["vision"])
        self.assertEqual(report["items"][0]["status"], "error")

    def test_cli_defaults_to_tesseract_on_non_macos(self):
        def run(command, **kwargs):
            self.assertEqual(command[0], 'tesseract')
            return subprocess.CompletedProcess(command, 0,
                b'tesseract test\n' if '--version' in command else TSV.encode(), b'')
        for platform_name in ('linux', 'win32'):
            output = self.path / platform_name
            with patch.object(ocr.sys, 'platform', platform_name), \
                 patch.object(ocr.subprocess, 'run', side_effect=run), \
                 contextlib.redirect_stdout(io.StringIO()):
                code = ocr.main(['--input', str(self.image), '--output-dir', str(output)])
            self.assertEqual(code, 0)
            report = json.loads((output / 'report.json').read_text())
            self.assertEqual(report['parameters']['engines'], ['tesseract'])
            self.assertEqual(report['visual_review'], 'pending')

    def test_vision_on_non_macos_has_no_output_or_subprocess(self):
        output = self.path / 'unsupported-vision'
        with patch.object(ocr.sys, 'platform', 'linux'), \
             patch.object(ocr.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'requires macOS'):
                run_ocr([self.image], output, engines=['vision'])
        run.assert_not_called()
        self.assertFalse(output.exists())

    def test_pillow_pixel_limit_does_not_abort_remaining_images(self):
        data = bytearray(self.image.read_bytes())
        data[16:24] = struct.pack(">II", 20000, 10000)
        data[29:33] = struct.pack(">I", zlib.crc32(data[12:29]))
        oversized = self.path / "oversized.png"
        oversized.write_bytes(data)
        def run(command, **kwargs):
            return subprocess.CompletedProcess(command, 0, b"test\n" if "--version" in command else TSV.encode(), b"")
        with patch("src.research_tools.ocr.subprocess.run", side_effect=run):
            report = run_ocr([oversized, self.image], self.path / "pixel-limit")
        self.assertEqual(report["items"][0]["status"], "error")
        self.assertEqual(report["items"][1]["status"], "recognized")
        self.assertEqual(report["needs_review"], 1)


if __name__ == "__main__":
    unittest.main()
