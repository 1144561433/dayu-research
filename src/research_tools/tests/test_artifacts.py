import concurrent.futures
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from src.research_tools.artifacts import (
    read_bytes_checked, read_json_checked, strict_json_loads, write_bytes_new, write_json_new,
)


class ArtifactTests(unittest.TestCase):
    def test_read_identity_matches_exact_snapshot_and_rejects_stale_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "原文.txt"
            path.write_bytes("原值 −12，不是0\r\n".encode())
            content, identity = read_bytes_checked(path)
            self.assertEqual(identity["sha256"], hashlib.sha256(content).hexdigest())
            self.assertEqual(identity["bytes"], len(content))
            self.assertEqual(read_bytes_checked(path, identity["sha256"].upper())[0], content)
            path.write_bytes(b"changed")
            self.assertNotEqual(content, path.read_bytes())
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                read_bytes_checked(path, identity["sha256"])

    def test_strict_json_does_not_hide_duplicate_or_nonfinite_values(self):
        for data in ('{"id":1,"id":2}', '{"x":{"a":1,"a":2}}',
                     '{"v":NaN}', '{"v":Infinity}', '{"v":-Infinity}', '{"v":1e400}'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                strict_json_loads(data)
        self.assertEqual(strict_json_loads('{"v":null,"raw":"—","n":-1.2}'),
                         {"v": None, "raw": "—", "n": -1.2})

    def test_new_file_is_exact_and_existing_file_or_symlink_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "new" / "result.json"
            identity = write_json_new(path, {"原值": "—"})
            value, readback = read_json_checked(path, identity["sha256"])
            self.assertEqual(value, {"原值": "—"})
            self.assertEqual(identity, readback)
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                write_json_new(path, {"原值": 0})
            link = path.parent / "link.json"
            link.symlink_to(path)
            with self.assertRaises(FileExistsError):
                write_bytes_new(link, b"overwrite")
            broken = path.parent / "broken.json"
            broken.symlink_to(path.parent / "missing.json")
            with self.assertRaises(FileExistsError):
                write_bytes_new(broken, b"overwrite")
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_concurrent_publication_has_one_winner_and_no_partial_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.bin"
            payloads = [bytes([n]) * 20000 for n in range(8)]

            def publish(payload):
                try:
                    return write_bytes_new(path, payload)
                except FileExistsError:
                    return None

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(publish, payloads))
            self.assertEqual(sum(row is not None for row in results), 1)
            self.assertIn(path.read_bytes(), payloads)
            self.assertEqual(len(list(Path(directory).iterdir())), 1)

    def test_bad_input_does_not_produce_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "out.json"
            with self.assertRaises(ValueError):
                write_json_new(path, {"n": float("nan")})
            self.assertFalse(path.exists())
            source = Path(directory) / "source.json"
            source.write_text('{"n":1,"n":2}')
            with self.assertRaises(ValueError):
                read_json_checked(source)
            for digest in ("", "xyz", "0" * 63, 42):
                with self.subTest(digest=digest), self.assertRaises(ValueError):
                    read_bytes_checked(source, digest)


if __name__ == "__main__":
    unittest.main()
