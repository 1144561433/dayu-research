"""Real-codec compression regressions; synthetic audio is not a listening review."""
import array
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from src.research_tools import media
from src.research_tools.media_common import file_identity
from src.research_tools.tests.test_media import make_wave, pcm


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe unavailable")
class CompressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.wav"
        make_wave(self.source, rate=48000, seconds=2)
        self.identity = file_identity(self.source)

    def tearDown(self):
        self.tmp.cleanup()

    def encode(self, *args):
        subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-v", "error", "-n", *map(str, args)],
                       check=True, capture_output=True, timeout=30)

    def test_low_bitrate_g711_is_lossy(self):
        for codec in ("pcm_alaw", "pcm_mulaw"):
            src = self.root / (codec + ".wav")
            self.encode("-i", self.source, "-ar", "8000", "-ac", "1", "-c:a", codec, src)
            with self.assertRaisesRegex(ValueError, "64 kbps"):
                media.compress(src, self.root / codec, mode="encode", expected_sha256=file_identity(src)["sha256"])

    def test_native_aac_and_source_identity_without_perceptual_claim(self):
        with patch.object(media, "_decode_pcm", wraps=media._decode_pcm) as decode:
            result = media.compress(self.source, self.root / "encoded", mode="encode",
                                    expected_sha256=self.identity["sha256"])
        self.assertEqual(result["source"], self.identity)
        self.assertEqual(file_identity(self.source), self.identity)
        self.assertEqual(result["target"]["bit_rate"], 64000)
        actual = result["output_media"]["streams"][0]
        self.assertEqual((actual["codec_name"], actual["profile"], actual["channels"], actual["sample_rate"]),
                         ("aac", "LC", 1, "48000"))
        self.assertEqual(result["duration_check"]["source_decoded"]["sample_count"], 32000)
        self.assertLessEqual(abs(result["duration_check"]["delta_seconds"]), 0.25)
        self.assertEqual(result["listening_review"], "pending")
        self.assertEqual(result["time_mapping_review"], "pending")
        self.assertFalse(result["source_deleted"])
        self.assertEqual(json.loads((self.root / "encoded/receipt.json").read_text()), result)
        self.assertEqual(result["output_audio"], file_identity(self.root / "encoded/audio.m4a"))
        self.assertEqual(decode.call_count, 2)
        for call in decode.call_args_list:
            temporary_pcm = Path(call.args[1])
            self.assertTrue(temporary_pcm.is_relative_to(Path(tempfile.gettempdir())))
            self.assertFalse(temporary_pcm.exists())
            self.assertFalse(temporary_pcm.parent.exists())
        self.assertFalse(list((self.root / "encoded").rglob("*.wav")))

    def test_remux_aac_without_second_lossy_encoding(self):
        first = media.compress(self.source, self.root / "first", mode="encode")
        encoded = Path(first["output_audio"]["path"])
        result = media.compress(encoded, self.root / "remux", mode="remux")
        self.assertEqual(result["target"]["bit_rate"], None)
        self.assertIn("copy", result["commands"]["convert"])
        self.assertNotIn("-b:a", result["commands"]["convert"])
        left = media.prepare(encoded, self.root / "left")["output_audio"]["path"]
        right = media.prepare(result["output_audio"]["path"], self.root / "right")["output_audio"]["path"]
        self.assertEqual(pcm(left), pcm(right))
        self.assertEqual(result["channel_levels"]["source"], result["channel_levels"]["output"])
        with self.assertRaisesRegex(ValueError, "requires an AAC stream"):
            media.compress(self.source, self.root / "not-aac", mode="remux")
        self.assertFalse((self.root / "not-aac").exists())

    def test_low_or_unknown_lossy_bitrate_never_gets_reencoded(self):
        low = self.root / "low.m4a"
        self.encode("-i", self.source, "-c:a", "aac", "-b:a", "32000", low)
        identity = file_identity(low)
        with self.assertRaisesRegex(ValueError, "at or below 64 kbps"):
            media.compress(low, self.root / "upcode", mode="encode")
        self.assertFalse((self.root / "upcode").exists())
        probe = media._probe_snapshot
        def missing_bitrate(*args):
            result, cmd, version = probe(*args)
            for stream in result["streams"]:
                stream.pop("bit_rate", None)
            return result, cmd, version
        with patch.object(media, "_probe_snapshot", side_effect=missing_bitrate):
            with self.assertRaisesRegex(ValueError, "bitrate is unknown"):
                media.compress(low, self.root / "unknown", mode="encode")
        self.assertFalse((self.root / "unknown").exists())
        copied = media.compress(low, self.root / "low-copy", mode="remux")
        self.assertEqual(copied["mode"], "remux")
        self.assertEqual(file_identity(low), identity)

    def test_mp3_low_bitrate_is_preserved_and_higher_bitrate_can_be_compressed(self):
        low = self.root / "low.mp3"
        high = self.root / "high.mp3"
        self.encode("-i", self.source, "-c:a", "libmp3lame", "-b:a", "32000", low)
        self.encode("-i", self.source, "-c:a", "libmp3lame", "-b:a", "128000", high)
        with self.assertRaisesRegex(ValueError, "at or below 64 kbps"):
            media.compress(low, self.root / "low-mp3", mode="encode")
        result = media.compress(high, self.root / "high-mp3", mode="encode")
        self.assertEqual(result["target"]["bit_rate"], 64000)
        self.assertLess(result["output_audio"]["bytes"], result["source"]["bytes"])

    def test_explicit_tracks_channels_and_default_preservation(self):
        stereo = self.root / "stereo.wav"
        self.encode("-f", "lavfi", "-i", "aevalsrc=sin(2*PI*440*t)|sin(2*PI*880*t):s=48000:d=1",
                    "-c:a", "pcm_s16le", stereo)
        container = self.root / "multi.mkv"
        self.encode("-f", "lavfi", "-i", "color=black:s=32x32:d=1:r=5", "-i", stereo,
                    "-i", self.source, "-map", "0:v", "-map", "1:a", "-map", "2:a",
                    "-c:v", "ffv1", "-c:a", "pcm_s16le", "-metadata:s:a:0", "language=eng", container)
        with self.assertRaisesRegex(ValueError, "Multiple audio"):
            media.compress(container, self.root / "ambiguous", mode="encode")
        with self.assertRaisesRegex(ValueError, "does not identify an audio"):
            media.compress(container, self.root / "video", mode="encode", stream_index=0)
        keep = media.compress(container, self.root / "stereo", mode="encode", stream_index=1)
        self.assertEqual(keep["output_media"]["streams"][0]["channels"], 2)
        self.assertEqual(keep["output_media"]["streams"][0]["tags"]["language"], "eng")
        self.assertEqual(keep["unselected_audio_stream_indices"], [2])
        picked = media.compress(container, self.root / "right-only", mode="encode", stream_index=1, channel=1)
        self.assertEqual(picked["output_media"]["streams"][0]["channels"], 1)
        # Independent pure right-channel extraction must yield the same AAC payload.
        right = self.root / "right.wav"
        self.encode("-i", stereo, "-af", "pan=mono|c0=c1", "-c:a", "pcm_s16le", right)
        expected = media.compress(right, self.root / "expected", mode="encode")
        x = media.prepare(picked["output_audio"]["path"], self.root / "x")["output_audio"]["path"]
        y = media.prepare(expected["output_audio"]["path"], self.root / "y")["output_audio"]["path"]
        self.assertEqual(pcm(x), pcm(y))
        mixed = media.compress(stereo, self.root / "mixed", mode="encode", mono=True)
        self.assertEqual(mixed["output_media"]["streams"][0]["channels"], 1)

    def test_mono_downmix_keeps_identical_channels_level_neutral(self):
        dual = self.root / "dual-mono.wav"
        self.encode("-f", "lavfi", "-i", "aevalsrc=0.5*sin(2*PI*440*t)|0.5*sin(2*PI*440*t):s=48000:d=2",
                    "-c:a", "pcm_s16le", dual)
        result = media.compress(dual, self.root / "downmixed", mode="encode", mono=True)
        self.assertEqual(result["output_media"]["streams"][0]["channels"], 1)
        self.assertIn("pan=mono|c0=0.5*c0+0.5*c1", result["commands"]["convert"])
        self.assertEqual(len(result["channel_levels"]["source"]), 2)
        self.assertEqual(len(result["channel_levels"]["output"]), 1)

        def levels(path):
            decoded = media.prepare(path, self.root / (Path(path).stem + "-pcm"))["output_audio"]["path"]
            _, frames = pcm(Path(decoded))
            samples = array.array("h")
            samples.frombytes(frames)
            peak = max(abs(s) for s in samples)
            rms = (sum(s * s for s in samples) / len(samples)) ** 0.5
            return peak, rms

        # Both sides go through the same neutral 16 kHz mono PCM decode before comparing.
        src_peak, src_rms = levels(dual)
        out_peak, out_rms = levels(result["output_audio"]["path"])
        self.assertLess(abs(out_rms / src_rms - 1), 0.1)
        self.assertLess(out_peak, 1.2 * src_peak)
        mono_source = media.compress(self.source, self.root / "mono-pass", mode="encode", mono=True)
        self.assertEqual(mono_source["output_media"]["streams"][0]["channels"], 1)
        self.assertNotIn("-af", mono_source["commands"]["convert"])

    def test_native_channel_measurements_keep_overshoot_and_silence(self):
        source = self.root / "float.wav"
        self.encode("-f", "lavfi", "-i", "aevalsrc=1.25*sin(2*PI*1000*t)|0:s=48000:d=1",
                    "-c:a", "pcm_f32le", source)
        receipt = media.compress(source, self.root / "float", mode="encode", attenuate_db=3)
        levels = receipt["channel_levels"]
        self.assertEqual(levels["clipping_review"], "pending")
        self.assertAlmostEqual(levels["source"][0]["peak_dbfs"], 1.938, places=2)
        self.assertAlmostEqual(levels["source"][0]["rms_dbfs"], -1.072, places=2)
        self.assertEqual(levels["source"][1], {"channel": 1, "peak_dbfs": None, "rms_dbfs": None})
        self.assertAlmostEqual(levels["output"][0]["rms_dbfs"], -4.072, delta=0.4)
        self.assertEqual(len(levels["output"]), 2)

    def test_incomplete_or_repeated_channel_summary_is_not_a_measurement(self):
        row = "[Parsed_astats_1 @ 0x01] "
        channel = row + "Channel: 1\n" + row + "Peak level dB: -3.3\n"
        for log in ("", channel, channel + row + "RMS level dB: nan\n", channel + channel):
            with self.assertRaises(ValueError):
                media._channel_levels(log, 1)

    def test_retry_from_original_attenuates_both_channels_only_when_requested(self):
        stereo = self.root / "source-stereo.wav"
        self.encode("-f", "lavfi", "-i", "aevalsrc=0.5*sin(2*PI*440*t)|0.25*sin(2*PI*880*t):s=48000:d=2",
                    "-c:a", "pcm_s16le", stereo)
        original = file_identity(stereo)
        default = media.compress(stereo, self.root / "default", mode="encode")
        self.assertNotIn("-af", default["commands"]["convert"])
        retry = self.root / "retry"
        with redirect_stdout(StringIO()):
            self.assertEqual(media.main(["compress", "--input", str(stereo), "--output", str(retry),
                                         "--mode", "encode", "--attenuate-db", "3",
                                         "--expected-sha256", original["sha256"]]), 0)
        receipt = json.loads((retry / "receipt.json").read_text())
        self.assertEqual(receipt["source"], original)
        self.assertEqual(receipt["output_media"]["streams"][0]["channels"], 2)
        self.assertIn("volume=-3.0dB", receipt["commands"]["convert"])
        self.assertEqual(receipt["content_review"], "pending")

        def levels(result):
            samples = array.array("h")
            samples.frombytes(subprocess.check_output(
                [shutil.which("ffmpeg"), "-v", "error", "-i", result["output_audio"]["path"],
                 "-f", "s16le", "-"], timeout=30))
            return [sum(x * x for x in samples[i::2]) ** 0.5 for i in (0, 1)]

        for before, after in zip(levels(default), levels(receipt)):
            self.assertAlmostEqual(after / before, 10 ** (-3 / 20), delta=0.05)

    def test_attenuation_rejects_gain_extremes_and_stream_copy(self):
        for value in (-1, 7, True, "1", float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "attenuate_db"):
                media.compress(self.source, self.root / "invalid", mode="encode", attenuate_db=value)
        with self.assertRaisesRegex(ValueError, "remux cannot attenuate"):
            media.compress(self.source, self.root / "invalid", mode="remux", attenuate_db=1)
        self.assertFalse((self.root / "invalid").exists())

    def test_false_header_duration_and_nonzero_start_do_not_define_audio_length(self):
        source = self.root / "offset.mkv"
        self.encode("-itsoffset", "3", "-i", self.source, "-c:a", "pcm_s16le", source)
        probe = media._probe_snapshot
        def misleading_header(*args):
            result, cmd, version = probe(*args)
            result["format"]["duration"] = "9999"
            for stream in result["streams"]:
                stream["duration"] = "9999"
            return result, cmd, version
        with patch.object(media, "_probe_snapshot", side_effect=misleading_header):
            result = media.compress(source, self.root / "header", mode="encode")
        self.assertEqual(result["duration_check"]["source_decoded"]["duration_seconds"], 2)
        self.assertEqual(float(result["source_media"]["streams"][0]["start_time"]), 3)
        self.assertEqual(result["time_mapping_review"], "pending")

    def test_wrong_hash_existing_output_and_invalid_selection_fail_before_write(self):
        for kwargs in ({"mode": "bad"}, {"mode": "encode", "channel": True},
                       {"mode": "encode", "channel": -1}, {"mode": "encode", "channel": 1},
                       {"mode": "encode", "mono": "yes"}, {"mode": "encode", "mono": True, "channel": 0},
                       {"mode": "remux", "mono": True}, {"mode": "encode", "expected_sha256": "0" * 64}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                media.compress(self.source, self.root / "invalid", **kwargs)
            self.assertFalse((self.root / "invalid").exists())
        existing = self.root / "existing"
        existing.mkdir()
        with self.assertRaises(FileExistsError):
            media.compress(self.source, existing, mode="encode")

    def test_duration_mismatch_never_publishes_success(self):
        decode = media._decode_pcm
        def bad_duration(source, *args):
            info, cmd = decode(source, *args)
            if Path(source).name == "audio.m4a":
                info["duration_seconds"] += 2
            return info, cmd
        with patch.object(media, "_decode_pcm", side_effect=bad_duration), self.assertRaisesRegex(ValueError, "duration mismatch"):
            media.compress(self.source, self.root / "bad-duration", mode="encode")
        self.assertFalse((self.root / "bad-duration/receipt.json").exists())
        failure = json.loads((self.root / "bad-duration/failure.json").read_text())
        self.assertTrue(failure["partial_audio_exists"])
        self.assertEqual(file_identity(self.source), self.identity)

    def test_timeout_and_receipt_failure_leave_source_and_failure_evidence(self):
        run = media._run
        def timeout_encoder(command, budget):
            if "-profile:a" in command:
                raise subprocess.TimeoutExpired(command, 0.001)
            return run(command, budget)
        with patch.object(media, "_run", side_effect=timeout_encoder), self.assertRaises(subprocess.TimeoutExpired):
            media.compress(self.source, self.root / "timeout", mode="encode")
        self.assertFalse((self.root / "timeout/receipt.json").exists())
        write = media.write_json_new
        def no_receipt(path, value):
            if Path(path).name == "receipt.json":
                raise OSError("injected receipt failure")
            return write(path, value)
        with patch.object(media, "write_json_new", side_effect=no_receipt), self.assertRaises(OSError):
            media.compress(self.source, self.root / "receipt-failure", mode="encode")
        self.assertTrue((self.root / "receipt-failure/failure.json").exists())
        self.assertFalse((self.root / "receipt-failure/receipt.json").exists())
        self.assertEqual(file_identity(self.source), self.identity)

    def test_cli_and_damaged_source(self):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(media.main(["compress", "--input", str(self.source), "--output", str(self.root / "cli"),
                                         "--mode", "encode"]), 0)
        damaged = self.root / "damaged.wav"
        damaged.write_bytes(self.source.read_bytes()[:-501])
        with self.assertRaises(media.MediaCommandError):
            media.compress(damaged, self.root / "damaged", mode="encode")
        self.assertFalse((self.root / "damaged/receipt.json").exists())


if __name__ == "__main__":
    unittest.main()
