"""Synthetic real-codec checks; these do not certify meeting or speech content."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

from src.research_tools import media
from src.research_tools.media_common import file_identity, snapshot_file


def make_wave(path, *, rate=16000, channels=1, seconds=1, value=1200):
    count = round(rate * seconds)
    # Alternating sign every 0.1s allows clip position to be checked independently.
    samples = [value if (n // max(1, rate // 10)) % 2 == 0 else -value for n in range(count)]
    with wave.open(str(path), "wb") as audio:
        audio.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(b"".join(struct.pack("<h", n) * channels for n in samples))
    return samples


def pcm(path):
    with wave.open(str(path), "rb") as audio:
        return audio.getparams(), audio.readframes(audio.getnframes())


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe unavailable")
class MediaTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.source = self.folder / "source.wav"
        self.samples = make_wave(self.source)
        self.identity = file_identity(self.source)

    def tearDown(self):
        self.temporary.cleanup()

    def run_ffmpeg(self, *args):
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-nostdin", "-n", *map(str, args)],
                       capture_output=True, check=True, timeout=30)

    def test_probe_identity_stream_and_header_limit(self):
        result = media.probe(self.source, expected_sha256=self.identity["sha256"])
        self.assertEqual(result["source"], self.identity)
        self.assertEqual(result["audio_stream_indices"], [0])
        self.assertEqual(result["media"]["streams"][0]["sample_rate"], "16000")
        self.assertEqual(result["review_status"], "unreviewed")
        self.assertEqual(result["duration_status"], "header_metadata_only_not_decoded_duration")
        self.assertEqual(file_identity(self.source), self.identity)

    def test_receipt_must_match_requested_and_decoded_interval(self):
        result = media.clip(self.source, self.folder / 'clip', start=0.2, end=0.4)
        interval = result['actual_sample_interval']
        with self.assertRaises(ValueError):
            media.validate_receipt(dict(result, actual_sample_interval=None))
        with self.assertRaises(ValueError):
            media.validate_receipt(dict(result, decoded_audio=dict(result['decoded_audio'], duration_seconds=12)))
        for delta in (0.25, 3600):
            moved = dict(interval)
            for key in ('first_sample', 'end_sample_exclusive'):
                moved[key] += round(delta*16000)
            for key in ('start_seconds', 'end_seconds'):
                moved[key] += delta
            with self.assertRaises(ValueError):
                media.validate_receipt({**result, 'actual_sample_interval': moved})

    def test_prepare_and_sample_exact_clip(self):
        prepared = media.prepare(self.source, self.folder / "prepare")
        self.assertEqual(prepared["output_audio"]["sample_count"], 16000)
        self.assertEqual(prepared["output_audio"]["duration_seconds"], 1)
        self.assertEqual(prepared["requested_interval"], None)
        result = media.clip(self.source, self.folder / "clip", start=0.2, end=0.4)
        parameters, content = pcm(self.folder / "clip/audio.wav")
        self.assertEqual(parameters.nframes, 3200)
        self.assertEqual(content, b"".join(struct.pack("<h", v) for v in self.samples[3200:6400]))
        self.assertEqual(result["actual_sample_interval"]["first_sample"], 3200)
        self.assertEqual(result["actual_sample_interval"]["end_sample_exclusive"], 6400)
        self.assertEqual(result["original_container_time_mapping"], "unknown_not_asserted")
        self.assertEqual(result["listening_review"], "not_performed")
        self.assertEqual(json.loads((self.folder / "clip/receipt.json").read_text()), result)
        self.assertEqual(result["output_audio"]["sha256"], file_identity(self.folder / "clip/audio.wav")["sha256"])

        result["actual_sample_interval"]["start_seconds"]=0.7
        with self.assertRaises(ValueError):
            media.validate_receipt(result)

    def test_prepares_stereo_48khz(self):
        source = self.folder / "stereo.wav"
        make_wave(source, rate=48000, channels=2)
        result = media.prepare(source, self.folder / "converted")
        params, _ = pcm(self.folder / "converted/audio.wav")
        self.assertEqual((params.framerate, params.nchannels, params.sampwidth, params.nframes), (16000, 1, 2, 16000))
        self.assertEqual(result["audio_stream_metadata"]["channels"], 2)

    def test_clip_many_decodes_once_and_matches_pcm_with_standard_receipts(self):
        intervals = [{"start": 0, "end": 0.12}, {"start": 0.35, "end": 0.62}, {"start": 0.9, "end": 1}]
        with patch.object(media, "_decode_pcm", wraps=media._decode_pcm) as decode:
            result = media.clip_many(self.source, self.folder / "many", intervals=intervals,
                                     expected_sha256=self.identity["sha256"])
        self.assertEqual(decode.call_count, 1)
        for item, interval in zip(result["clips"], intervals):
            receipt = json.loads(Path(item["receipt"]["path"]).read_text())
            media.validate_receipt(receipt)
            first, last = round(interval["start"] * 16000), round(interval["end"] * 16000)
            self.assertEqual(pcm(receipt["output_audio"]["path"])[1],
                             b"".join(struct.pack("<h", v) for v in self.samples[first:last]))
            self.assertEqual(receipt["listening_review"], "not_performed")
        self.assertEqual(result["full_decode_count"], 1)

    def test_clip_many_checks_all_bounds_before_publication_and_records_partial_failure(self):
        output = self.folder / "invalid_many"
        with self.assertRaisesRegex(ValueError, "exceeds"):
            media.clip_many(self.source, output, intervals=[{"start": 0, "end": 0.2}, {"start": 0, "end": 2}])
        self.assertFalse(list(output.glob("*/audio.wav")))
        output = self.folder / "failed_many"
        publish = media._publish_file
        def fail_second(source, destination):
            if destination.parent.name == "00001":
                raise OSError("synthetic disk failure")
            publish(source, destination)
        with patch.object(media, "_publish_file", side_effect=fail_second), self.assertRaises(OSError):
            media.clip_many(self.source, output, intervals=[{"start": 0, "end": 0.2}, {"start": 0.4, "end": 0.5}])
        self.assertFalse((output / "receipt.json").exists())
        failure = json.loads((output / "failure.json").read_text())
        self.assertEqual(len(failure["completed_clips"]), 1)
        self.assertTrue(Path(failure["completed_clips"][0]["receipt"]["path"]).is_file())
        self.assertFalse(list(output.glob(".processing-*")))

    def test_clip_many_cli_reads_explicit_intervals(self):
        plan = self.folder / "intervals.json"
        plan.write_text(json.dumps([{"start": 0, "end": 0.2}]))
        with redirect_stdout(StringIO()):
            code = media.main(["clip-many", "--input", str(self.source), "--intervals", str(plan),
                               "--expected-sha256", self.identity["sha256"], "--output", str(self.folder / "cli-many")])
        self.assertEqual(code, 0)
        self.assertEqual(pcm(self.folder / "cli-many/00000/audio.wav")[0].nframes, 3200)

    def test_multi_audio_requires_selection_and_uses_global_index(self):
        second = self.folder / "second.wav"
        make_wave(second, value=4000)
        container = self.folder / "multi.mkv"
        self.run_ffmpeg("-f", "lavfi", "-i", "color=black:s=32x32:d=1:r=5", "-i", self.source,
                        "-i", second, "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "ffv1",
                        "-c:a", "pcm_s16le", container)
        result = media.probe(container)
        self.assertEqual(result["audio_stream_indices"], [1, 2])
        with self.assertRaisesRegex(ValueError, "Multiple audio"):
            media.prepare(container, self.folder / "ambiguous")
        self.assertFalse((self.folder / "ambiguous").exists())
        with self.assertRaisesRegex(ValueError, "does not identify an audio"):
            media.prepare(container, self.folder / "video_selected", stream_index=0)
        chosen = media.prepare(container, self.folder / "chosen", stream_index=2)
        self.assertEqual(chosen["audio_stream_index"], 2)
        self.assertEqual(pcm(self.folder / "chosen/audio.wav")[1], pcm(second)[1])

    def test_nonzero_stream_start_keeps_decoded_sample_time(self):
        container = self.folder / "offset.mkv"
        self.run_ffmpeg("-f", "lavfi", "-i", "color=black:s=32x32:d=3:r=5", "-itsoffset", "1",
                        "-i", self.source, "-map", "0:v", "-map", "1:a", "-c:v", "ffv1", "-c:a", "pcm_s16le", container)
        result = media.clip(container, self.folder / "offset_clip", start=0.2, end=0.4)
        self.assertEqual(float(result["audio_stream_metadata"]["start_time"]), 1.0)
        self.assertEqual(result["decoded_audio"]["sample_count"], 16000)
        self.assertEqual(pcm(self.folder / "offset_clip/audio.wav")[1], b"".join(struct.pack("<h", v) for v in self.samples[3200:6400]))
        self.assertEqual(result["actual_sample_interval"]["start_seconds"], 0.2)
        self.assertEqual(result["original_container_time_mapping"], "unknown_not_asserted")

    def test_unknown_header_duration_uses_actual_decoded_samples(self):
        original = media._probe_snapshot

        def hide_duration(*args):
            result, cmd, version = original(*args)
            result["format"].pop("duration", None)
            for stream in result["streams"]:
                stream.pop("duration", None)
            return result, cmd, version

        with patch.object(media, "_probe_snapshot", side_effect=hide_duration):
            result = media.clip(self.source, self.folder / "unknown_duration", start=0.1, end=0.9)
        self.assertEqual(result["output_audio"]["sample_count"], 12800)

    def test_out_of_range_preserves_failed_receipt(self):
        output = self.folder / "too_long"
        with self.assertRaisesRegex(ValueError, "actual decoded audio duration"):
            media.clip(self.source, output, start=0, end=1.01)
        self.assertFalse((output / "receipt.json").exists())
        self.assertFalse((output / "audio.wav").exists())
        failure = json.loads((output / "failure.json").read_text())
        self.assertEqual(failure["status"], "failed")
        self.assertEqual(failure["source"], self.identity)
        self.assertFalse(failure["success_receipt_published"])

    def test_invalid_intervals_and_timeout(self):
        for start, end in [(-1, 0.5), (1, 1), (1, 0), (True, 1), (0, None), (None, None), (0, math.inf), (math.nan, 1)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                media.clip(self.source, self.folder / "invalid", start=start, end=end)
        for seconds in [0, -1, True, math.inf, math.nan, 3601, "2"]:
            with self.subTest(timeout=seconds), self.assertRaises(ValueError):
                media.probe(self.source, timeout=seconds)

    def test_rounding_subsample_and_full_end(self):
        with self.assertRaisesRegex(ValueError, "no complete PCM sample"):
            media.clip(self.source, self.folder / "subsample", start=0, end=0.000001)
        result = media.clip(self.source, self.folder / "last_sample", start=15999 / 16000, end=1)
        self.assertEqual(result["output_audio"]["sample_count"], 1)

    def test_hash_mismatch_existing_output_and_symlink(self):
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            media.prepare(self.source, self.folder / "wrong_hash", expected_sha256="0" * 64)
        self.assertFalse((self.folder / "wrong_hash").exists())
        existing = self.folder / "existing"
        existing.mkdir()
        sentinel = existing / "keep"
        sentinel.write_text("old")
        dangling = self.folder / "dangling"
        dangling.symlink_to(self.folder / "missing")
        for output in [existing, dangling, self.source]:
            with self.subTest(output=output), patch.object(media, "_probe_snapshot") as call, self.assertRaises(FileExistsError):
                media.prepare(self.source, output)
            call.assert_not_called()
        self.assertEqual(sentinel.read_text(), "old")

    def test_snapshot_used_even_if_original_changes(self):
        @contextmanager
        def mutate_after_copy(path, expected):
            with snapshot_file(path, expected) as captured:
                self.source.write_bytes(b"changed after snapshot")
                yield captured

        with patch.object(media, "snapshot_file", side_effect=mutate_after_copy):
            result = media.prepare(self.source, self.folder / "snapshot", expected_sha256=self.identity["sha256"])
        self.assertEqual(result["source"], self.identity)
        self.assertEqual(result["output_audio"]["sample_count"], 16000)

    def test_bad_file_no_audio_and_playlist_rejected(self):
        bad = self.folder / "bad.mp4"
        bad.write_text("not media")
        playlist = self.folder / "remote.m3u8"
        playlist.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nhttp://127.0.0.1:1/not-requested.ts\n#EXT-X-ENDLIST\n")
        for source in (bad, playlist):
            with self.subTest(source=source), self.assertRaises(media.MediaCommandError):
                media.probe(source)
        video = self.folder / "video.mkv"
        self.run_ffmpeg("-f", "lavfi", "-i", "color=black:s=32x32:d=0.2:r=5", "-c:v", "ffv1", video)
        with self.assertRaisesRegex(ValueError, "No audio stream"):
            media.prepare(video, self.folder / "silent_video")

    def test_truncated_source_not_success(self):
        truncated = self.folder / "truncated.wav"
        truncated.write_bytes(self.source.read_bytes()[:-321])
        with self.assertRaises(media.MediaCommandError):
            media.prepare(truncated, self.folder / "truncated_output")
        self.assertFalse((self.folder / "truncated_output/receipt.json").exists())

    def test_decode_timeout_has_failure_and_no_success(self):
        real = media._run

        def timeout_decode(command, budget):
            if "-i" in command:
                raise subprocess.TimeoutExpired(command, 0.001)
            return real(command, budget)

        with patch.object(media, "_run", side_effect=timeout_decode), self.assertRaises(subprocess.TimeoutExpired):
            media.prepare(self.source, self.folder / "timeout")
        failure = json.loads((self.folder / "timeout/failure.json").read_text())
        self.assertEqual(failure["error_type"], "TimeoutExpired")
        self.assertFalse((self.folder / "timeout/receipt.json").exists())

    def test_failed_receipt_publication_preserves_partial_audio(self):
        original = media.write_json_new

        def fail_success_receipt(path, value):
            if Path(path).name == "receipt.json":
                raise OSError("injected receipt write failure")
            return original(path, value)

        with patch.object(media, "write_json_new", side_effect=fail_success_receipt), self.assertRaisesRegex(OSError, "injected"):
            media.prepare(self.source, self.folder / "partial")
        failure = json.loads((self.folder / "partial/failure.json").read_text())
        self.assertTrue(failure["partial_audio_exists"])
        self.assertFalse(failure["success_receipt_published"])

    def test_cli_probe_prepare_and_errors(self):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(media.main(["probe", "--input", str(self.source), "--output", str(self.folder / "probe.json")]), 0)
            self.assertEqual(media.main(["prepare", "--input", str(self.source), "--output", str(self.folder / "cli")]), 0)
            self.assertEqual(media.main(["prepare", "--input", str(self.source), "--output", str(self.folder / "cli")]), 2)
            self.assertEqual(media.main(["clip", "--input", str(self.source), "--output", str(self.folder / "bad_cli"), "--start", "nan", "--end", "1"]), 2)


if __name__ == "__main__":
    unittest.main()
