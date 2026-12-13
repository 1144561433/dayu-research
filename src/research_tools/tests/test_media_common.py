import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from src.research_tools.media_common import (
    _PROJECT_ROOT, check_output_path, file_identity, snapshot_file,
)


class MediaSnapshotTests(unittest.TestCase):
    def test_snapshot_hashes_exact_copy_and_survives_original_change(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.wav"
            data = b"sample\x00" * 200_000
            source.write_bytes(data)
            expected = hashlib.sha256(data).hexdigest()
            with snapshot_file(source, expected.upper()) as (copy, identity):
                source.write_bytes(b"later version")
                self.assertEqual(copy.read_bytes(), data)
                self.assertEqual(identity, {"path": str(source.resolve()), "sha256": expected, "bytes": len(data)})
                self.assertNotEqual(file_identity(source)["sha256"], identity["sha256"])
            self.assertFalse(copy.exists())

    def test_snapshot_cleanup_on_exception(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "audio.wav"
            source.write_bytes(b"bytes")
            with self.assertRaisesRegex(RuntimeError, "consumer failed"):
                with snapshot_file(source) as (copy, _):
                    raise RuntimeError("consumer failed")
            self.assertFalse(copy.parent.exists())

    def test_expected_hash_is_checked_before_use(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "audio.wav"
            source.write_bytes(b"bytes")
            for expected in (True, "bad", "0" * 64):
                with self.subTest(expected=expected), self.assertRaises(ValueError):
                    with snapshot_file(source, expected):
                        self.fail("A mismatching snapshot was delivered")

    def test_directory_and_fifo_rejected_without_reading(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                file_identity(folder)
            fifo = Path(folder) / "stream"
            os.mkfifo(fifo)
            with self.assertRaises(ValueError):
                with snapshot_file(fifo):
                    self.fail("FIFO must not be read")

    def test_existing_and_dangling_outputs_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            for path in (Path(folder), Path(folder) / "link"):
                if path.name == "link":
                    path.symlink_to(Path(folder) / "absent")
                with self.assertRaises(FileExistsError):
                    check_output_path(path)

    def test_formal_output_rejected_including_parent_symlink(self):
        for relative in ("data/TRIAL/audio.wav", "1财报/TRIAL", "orch/companies/trial.md"):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                check_output_path(_PROJECT_ROOT / relative)
        with tempfile.TemporaryDirectory() as folder:
            link = Path(folder) / "formal"
            link.symlink_to(_PROJECT_ROOT / "data", target_is_directory=True)
            with self.assertRaises(ValueError):
                check_output_path(link / "trial.wav")


if __name__ == "__main__":
    unittest.main()
