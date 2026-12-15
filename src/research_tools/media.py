"""Local audio/video mechanical helpers; no source or transcription approval.

Audio intervals use decoded PCM sample time, starting at zero for the selected
audio stream. They are not container presentation timestamps. Output directories
are new, private trial artifacts; a receipt is published only after validation.
"""
from __future__ import annotations

import argparse
import math
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import wave

from .artifacts import read_json_checked, strict_json_loads, write_json_new
from .media_common import check_output_path, file_identity, snapshot_file

SAMPLE_RATE = 16000
FORMAT_WHITELIST = "wav,mp3,flac,mov,matroska,webm,aac,ogg,avi,aiff,ape,asf"
LOSSLESS_AUDIO_CODECS = frozenset({"flac", "alac", "ape", "wavpack", "tta", "shorten", "mlp", "truehd"})
LIMITATIONS = [
    "mechanical_media_processing_only",
    "decoded_sample_time_is_not_container_presentation_time",
    "decoded_audio_does_not_prove_complete_meeting_or_speech_coverage",
    "source_authority_and_listening_review_not_performed",
    "clip_decodes_the_entire_selected_audio_stream_before_sample_selection",
    "output_directory_is_not_a_multi_file_transaction; require receipt.json",
]


def validate_receipt(receipt):
    """Validate the producer-owned receipt fields; legacy schema-less receipts use
    the same documented fields. Does not load files or certify content review.
    """
    if not isinstance(receipt, dict) or receipt.get("schema", "media_receipt.v1") != "media_receipt.v1":
        raise ValueError("Expected media_receipt.v1 (or legacy schema-less receipt)")
    if receipt.get("operation") not in ("prepare", "clip"):
        raise ValueError("Expected media prepare/clip receipt")
    for key in ("source", "output_audio"):
        item = receipt.get(key)
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"]:
            raise ValueError(f"Missing {key}.path")
        if not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
            raise ValueError(f"Invalid {key}.sha256")
        if type(item.get("bytes")) is not int or item["bytes"] <= 0:
            raise ValueError(f"Invalid {key}.bytes")
    audio = receipt["output_audio"]
    if (audio.get("sample_rate"), audio.get("channels"), audio.get("sample_width_bytes")) != (16000, 1, 2):
        raise ValueError("output_audio must describe PCM16 mono 16000 Hz")
    if type(audio.get("sample_count")) is not int or audio["sample_count"] <= 0:
        raise ValueError("Invalid output_audio.sample_count")
    duration = _finite_time(audio.get("duration_seconds"), "output_audio.duration_seconds")
    if duration != audio["sample_count"] / SAMPLE_RATE:
        raise ValueError("Receipt duration does not match sample count")
    if type(receipt.get("audio_stream_index")) is not int or receipt["audio_stream_index"] < 0:
        raise ValueError("Invalid audio_stream_index")
    interval = receipt.get("actual_sample_interval")
    if interval is None and (receipt["operation"] == "clip" or receipt.get("requested_interval") is not None):
        raise ValueError("Clips require actual sample boundaries")
    if interval is not None:
        if not isinstance(interval, dict):
            raise ValueError("Invalid actual_sample_interval")
        first, last = interval.get("first_sample"), interval.get("end_sample_exclusive")
        if (type(first) is not int or type(last) is not int or first < 0
                or last - first != audio["sample_count"]
                or _finite_time(interval.get("start_seconds"), "start_seconds") != first / SAMPLE_RATE
                or _finite_time(interval.get("end_seconds"), "end_seconds") != last / SAMPLE_RATE):
            raise ValueError("Actual sample boundaries disagree with audio or seconds")
        decoded = receipt.get("decoded_audio")
        if decoded is not None:
            count = decoded.get("sample_count") if isinstance(decoded, dict) else None
            if type(count) is not int or last > count or (receipt["operation"] == "prepare" and (first, last) != (0, count)):
                raise ValueError("Sample interval outside decoded source")
            if "duration_seconds" in decoded and decoded["duration_seconds"] != count / SAMPLE_RATE:
                raise ValueError("Decoded duration does not match sample count")
        requested = receipt.get("requested_interval")
        if requested is not None:
            if not isinstance(requested, dict) or receipt["operation"] != "clip":
                raise ValueError("Invalid requested interval")
            start = _finite_time(requested.get("start"), "start")
            end = _finite_time(requested.get("end"), "end")
            if (start < 0 or (decoded is not None and end > count / SAMPLE_RATE)
                    or (first, last) != (round(start * SAMPLE_RATE), round(end * SAMPLE_RATE))):
                raise ValueError("Sample boundaries differ from requested clip")
    return receipt


def read_receipt(path, *, expected_sha256=None, verify_output=False):
    """Read a receipt and optionally recheck its literal WAV bytes/metadata."""
    receipt, identity = read_json_checked(path, expected_sha256)
    validate_receipt(receipt)
    if verify_output:
        audio = receipt["output_audio"]
        actual = file_identity(audio["path"])
        if any(actual[key] != audio[key] for key in ("sha256", "bytes")):
            raise ValueError("Prepared WAV identity changed")
        info = _pcm_info(audio["path"])
        if any(audio.get(key) != value for key, value in info.items()):
            raise ValueError("Prepared WAV metadata differs from receipt")
    return receipt, identity


class MediaCommandError(RuntimeError):
    """A tool exited unsuccessfully; retain its actual command and stderr."""

    def __init__(self, command, returncode, stderr):
        self.command = command
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(f"{Path(command[0]).name} exited {returncode}: {stderr.strip()}")


class _Budget:
    def __init__(self, seconds):
        if isinstance(seconds, bool) or not isinstance(seconds, (float, int)) or not math.isfinite(seconds) or not 0 < seconds <= 3600:
            raise ValueError("timeout must be a finite number in (0, 3600] seconds")
        self.deadline = time.monotonic() + seconds

    def remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("media operation time budget exhausted")
        return remaining


def _run(command, budget):
    result = subprocess.run(command, capture_output=True, text=True, timeout=budget.remaining(), check=False)
    if result.returncode != 0:
        raise MediaCommandError(command, result.returncode, result.stderr)
    return result


def _tool(name):
    path = shutil.which(name)
    if path is None:
        raise RuntimeError(f"Required executable not found: {name}")
    return path


def _probe_snapshot(path, budget):
    tool = _tool("ffprobe")
    command = [tool, "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", FORMAT_WHITELIST,
               "-show_entries", "stream=index,codec_type,codec_name,profile,bit_rate,sample_rate,channels,channel_layout,start_time,duration,time_base:stream_tags=language,title:format=format_name,start_time,duration,size",
               "-of", "json", str(path)]
    result = strict_json_loads(_run(command, budget).stdout)
    if not isinstance(result, dict) or not isinstance(result.get("streams"), list) or not isinstance(result.get("format"), dict):
        raise ValueError("ffprobe returned no media stream/format structure")
    indices = []
    for stream in result["streams"]:
        index = stream.get("index") if isinstance(stream, dict) else None
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError("ffprobe returned an invalid stream index")
        indices.append(index)
    if len(set(indices)) != len(indices):
        raise ValueError("ffprobe returned duplicate stream indices")
    return result, command, _run([tool, "-version"], budget).stdout.splitlines()[0]


def probe(source, *, expected_sha256=None, timeout=300):
    """Probe a local, self-contained media snapshot, without interpreting identity."""
    budget = _Budget(timeout)
    with snapshot_file(source, expected_sha256) as (snapshot, identity):
        result, command, version = _probe_snapshot(snapshot, budget)
    return {"operation": "probe", "source": identity, "media": result,
            "audio_stream_indices": [s["index"] for s in result["streams"] if s.get("codec_type") == "audio"],
            "command": command, "command_input_is_temporary_snapshot": True,
            "versions": {"ffprobe": version}, "review_status": "unreviewed",
            "duration_status": "header_metadata_only_not_decoded_duration", "limitations": LIMITATIONS}


def _select_stream(result, stream_index):
    audio = [s for s in result["streams"] if s.get("codec_type") == "audio"]
    if not audio:
        raise ValueError("No audio stream")
    if stream_index is None:
        if len(audio) != 1:
            raise ValueError("Multiple audio streams: supply an explicit global stream_index")
        return audio[0]
    if isinstance(stream_index, bool) or not isinstance(stream_index, int) or stream_index < 0:
        raise ValueError("stream_index must be a nonnegative integer")
    for stream in audio:
        if stream["index"] == stream_index:
            return stream
    raise ValueError("stream_index does not identify an audio stream")


def _pcm_info(path, budget=None):
    with wave.open(str(path), "rb") as audio:
        if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth(), audio.getcomptype()) != (SAMPLE_RATE, 1, 2, "NONE"):
            raise ValueError("Decoded audio must be 16kHz mono PCM16 WAV")
        frames = audio.getnframes()
        if frames <= 0:
            raise ValueError("Decoded audio contains no samples")
        total = 0
        while True:
            if budget is not None:
                budget.remaining()
            chunk = audio.readframes(65536)
            if not chunk:
                break
            total += len(chunk)
        if total != frames * 2:
            raise ValueError("Decoded WAV is truncated")
    return {"sample_rate": SAMPLE_RATE, "channels": 1, "sample_width_bytes": 2,
            "sample_count": frames, "duration_seconds": frames / SAMPLE_RATE}


def _finite_time(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _publish_file(temporary, destination):
    # Both paths are on the output filesystem. link fails if a competing output exists.
    with open(temporary, "rb") as stream:
        os.fsync(stream.fileno())
    os.link(temporary, destination)


def _channel_levels(log, channels):
    """Read full-stream astats summaries. Silence has no finite dBFS value."""
    lines = re.findall(r"(?m)^\[Parsed_astats_\d+ @ [^\]\n]+\] (.+)$", log)
    rows = []
    for line in lines:
        key, _, value = line.partition(": ")
        if key == "Channel":
            if int(value) != len(rows) + 1:
                raise ValueError("Unexpected audio channel order in astats")
            rows.append({"channel": len(rows)})
        elif key in ("Peak level dB", "RMS level dB") and rows:
            field = "peak_dbfs" if key.startswith("Peak") else "rms_dbfs"
            if field in rows[-1] or (value != "-inf" and not math.isfinite(float(value))):
                raise ValueError("Invalid audio level in astats")
            rows[-1][field] = None if value == "-inf" else float(value)
    if len(rows) != channels or any(len(row) != 3 for row in rows):
        raise ValueError("Incomplete per-channel audio levels in astats")
    return rows


def _decode_pcm(source, destination, stream_index, ffmpeg, budget, level_channels=None):
    verbosity = "info" if level_channels is not None else "error"
    command = [ffmpeg, "-nostdin", "-v", verbosity, "-hide_banner", "-nostats", "-n", "-xerror", "-err_detect", "explode",
               "-protocol_whitelist", "file", "-format_whitelist", FORMAT_WHITELIST,
               "-i", str(source), "-map", f"0:{stream_index}", "-vn", "-sn", "-dn"]
    if level_channels is not None:
        # Measure before the duration check's mono conversion and PCM16 clipping.
        command += ["-af",
                    "aformat=sample_fmts=fltp,astats=measure_perchannel=Peak_level+RMS_level:measure_overall=none"]
    command += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(destination)]
    result = _run(command, budget)
    info = _pcm_info(destination, budget)
    if level_channels is not None:
        info["channel_levels"] = _channel_levels(result.stderr, level_channels)
    return info, command


def _write_clip(decoded, destination, first, last, budget):
    with wave.open(str(decoded), "rb") as reader, wave.open(str(destination), "wb") as writer:
        writer.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        reader.setpos(first)
        remaining = last - first
        while remaining:
            budget.remaining()
            block = reader.readframes(min(remaining, 65536))
            if not block:
                raise ValueError("Decoded audio ended before requested clip")
            writer.writeframesraw(block)
            remaining -= len(block) // 2
    pcm = _pcm_info(destination, budget)
    if pcm["sample_count"] != last - first:
        raise ValueError("Output sample count differs from selected range")
    return pcm


def _process(source, output_dir, *, start=None, end=None, intervals=None, stream_index=None,
             expected_sha256=None, timeout=300):
    output = Path(output_dir).absolute()
    check_output_path(output)
    budget = _Budget(timeout)
    batch = intervals is not None
    clipping = batch or start is not None or end is not None
    if batch and (not isinstance(intervals, list) or not intervals):
        raise ValueError("intervals must be a nonempty list of start/end objects")
    requests = intervals if batch else ([{"start": start, "end": end}] if clipping else [None])
    requests = [dict(r) if isinstance(r, dict) else r for r in requests]
    if clipping:
        for request in requests:
            if not isinstance(request, dict) or set(request) != {"start", "end"}:
                raise ValueError("Each interval must contain start and end")
            request["start"] = _finite_time(request["start"], "start")
            request["end"] = _finite_time(request["end"], "end")
            if request["start"] < 0 or request["end"] <= request["start"]:
                raise ValueError("clip requires 0 <= start < end")
    created = False
    identity = None
    completed = []
    try:
        with snapshot_file(source, expected_sha256) as (snapshot, identity):
            metadata, probe_command, probe_version = _probe_snapshot(snapshot, budget)
            selected = _select_stream(metadata, stream_index)
            ffmpeg = _tool("ffmpeg")
            version = _run([ffmpeg, "-version"], budget).stdout.splitlines()[0]
            # Repeat the path guard after inspection, then reserve the whole new directory.
            check_output_path(output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.mkdir(mode=0o700)
            created = True
            with tempfile.TemporaryDirectory(prefix=".processing-", dir=output) as temporary:
                decoded = Path(temporary) / "decoded.wav"
                pcm, command = _decode_pcm(snapshot, decoded, selected["index"], ffmpeg, budget)
                budget.remaining()
                bounds = []
                for request in requests:
                    if request is None:
                        bounds.append((0, pcm["sample_count"]))
                        continue
                    if request["end"] > pcm["duration_seconds"]:
                        raise ValueError("clip end exceeds the actual decoded audio duration")
                    first, last = round(request["start"] * SAMPLE_RATE), round(request["end"] * SAMPLE_RATE)
                    if last <= first:
                        raise ValueError("clip contains no complete PCM sample after rounding")
                    bounds.append((first, last))
                for index, (request, (first, last)) in enumerate(zip(requests, bounds)):
                    if clipping:
                        selected_file = Path(temporary) / f"clip-{index}.wav"
                        clip_pcm = _write_clip(decoded, selected_file, first, last, budget)
                    else:
                        selected_file, clip_pcm = decoded, pcm
                    budget.remaining()
                    folder = output / f"{index:05d}" if batch else output
                    if batch:
                        folder.mkdir()
                    destination = folder / "audio.wav"
                    _publish_file(selected_file, destination)
                    derived = {**file_identity(destination), **clip_pcm}
                    receipt = {
                        "schema": "media_receipt.v1",
                        "operation": "clip" if clipping else "prepare", "source": identity,
                        "audio_stream_index": selected["index"], "audio_stream_metadata": selected,
                        "container_metadata": metadata["format"], "decoded_audio": pcm,
                        "output_audio": derived,
                        "requested_interval": request,
                        "actual_sample_interval": {"first_sample": first, "end_sample_exclusive": last,
                                                   "start_seconds": first / SAMPLE_RATE, "end_seconds": last / SAMPLE_RATE},
                        "time_axis": "selected_audio_decoded_pcm_samples_from_zero",
                        "original_container_time_mapping": "unknown_not_asserted",
                        "rounding": "nearest_sample_python_round_ties_to_even",
                        "commands": {"probe": probe_command, "decode": command},
                        "command_input_is_temporary_snapshot": True,
                        "versions": {"ffmpeg": version, "ffprobe": probe_version},
                        "timeout_seconds": timeout, "review_status": "unreviewed", "listening_review": "not_performed",
                        "limitations": LIMITATIONS,
                    }
                    if batch:
                        saved = write_json_new(folder / "receipt.json", receipt)
                        completed.append({"index": index, "receipt": saved})
                if batch:
                    receipt = {"schema": "media_clip_batch.v1", "operation": "clip_many", "source": identity,
                               "intervals": requests, "clips": completed, "review_status": "unreviewed",
                               "listening_review": "not_performed", "full_decode_count": 1}
        # Clean up all temporary material before publishing the success receipt.
        budget.remaining()
        write_json_new(output / "receipt.json", receipt)
        return receipt
    except (Exception, KeyboardInterrupt) as error:
        if created:
            failure = {"operation": "clip_many" if batch else ("clip" if clipping else "prepare"), "status": "failed",
                       "source": identity, "error_type": type(error).__name__, "error": str(error),
                       "success_receipt_published": (output / "receipt.json").exists(),
                       "partial_audio_exists": (output / "audio.wav").exists()}
            if batch:
                failure.update(intervals=requests, completed_clips=completed)
            if isinstance(error, MediaCommandError):
                failure.update(command=error.command, returncode=error.returncode, stderr=error.stderr)
            if isinstance(error, subprocess.TimeoutExpired):
                failure.update(command=error.cmd, timeout=error.timeout)
            try:
                write_json_new(output / "failure.json", failure)
            except OSError:
                # Original failure remains the raised result when storage itself is unavailable.
                pass
        raise


def prepare(source, output_dir, *, stream_index=None, expected_sha256=None, timeout=300):
    return _process(source, output_dir, stream_index=stream_index, expected_sha256=expected_sha256, timeout=timeout)


def clip(source, output_dir, *, start, end, stream_index=None, expected_sha256=None, timeout=300):
    return _process(source, output_dir, start=_finite_time(start, "start"), end=_finite_time(end, "end"), stream_index=stream_index,
                    expected_sha256=expected_sha256, timeout=timeout)


def clip_many(source, output_dir, *, intervals, stream_index=None, expected_sha256=None, timeout=300):
    """One source snapshot/decode, explicit intervals, standard per-clip receipts.

    All intervals are checked against decoded duration before publishing clips.
    Later failures retain any completed per-clip receipts, but no batch success
    receipt. Caller owns archiving results and clearing the task temp directory.
    """
    if intervals is None:
        raise ValueError("intervals must be explicit")
    return _process(source, output_dir, intervals=intervals, stream_index=stream_index,
                    expected_sha256=expected_sha256, timeout=timeout)


def compress(source, output_dir, *, mode, stream_index=None, channel=None, mono=False,
             attenuate_db=0, expected_sha256=None, timeout=300):
    """Produce one explicit audio stream as M4A, without retiring the source.

    encode: native AAC-LC, target 64 kbps; remux: copy an existing AAC stream.
    Preserve channels unless the caller explicitly selects a channel or downmix.
    A retry from the original may apply a small, uniform attenuation before encoding.
    Known low-bitrate lossy streams and unknown lossy bitrates cannot be encoded.
    Content and time mapping remain caller review.
    """
    output = Path(output_dir).absolute()
    check_output_path(output)
    budget = _Budget(timeout)
    if mode not in ("encode", "remux"):
        raise ValueError("mode must be encode or remux")
    if type(attenuate_db) not in (int, float) or not 0 <= attenuate_db <= 6:
        raise ValueError("attenuate_db must be between 0 and 6 dB")
    if attenuate_db and mode != "encode":
        raise ValueError("remux cannot attenuate audio")
    if type(mono) is not bool:
        raise ValueError("mono must be a boolean")
    if channel is not None and (type(channel) is not int or channel < 0):
        raise ValueError("channel must be a nonnegative channel index")
    if mono and channel is not None or mode == "remux" and (mono or channel is not None):
        raise ValueError("channel and mono are exclusive; remux cannot change channels")
    created = False
    identity = None
    try:
        with snapshot_file(source, expected_sha256) as (snapshot, identity):
            metadata, probe_command, probe_version = _probe_snapshot(snapshot, budget)
            selected = _select_stream(metadata, stream_index)
            channels = selected.get("channels")
            if type(channels) is not int or channels < 1:
                raise ValueError("Source channel count is unavailable")
            if channel is not None and channel >= channels:
                raise ValueError("channel is outside the selected stream")
            if mode == "remux" and selected.get("codec_name") != "aac":
                raise ValueError("M4A remux requires an AAC stream; retain other low-bitrate originals")
            codec = selected.get("codec_name", "")
            linear_pcm = re.fullmatch(r"pcm_[suf]\d+(?:le|be)?(?:_planar)?", codec)
            if mode == "encode" and not (linear_pcm or codec in LOSSLESS_AUDIO_CODECS):
                try:
                    source_bitrate = int(selected.get("bit_rate", 0))
                except (ValueError, TypeError):
                    source_bitrate = 0
                if source_bitrate <= 0:
                    raise ValueError("Lossy stream bitrate is unknown; retain the source or remux AAC")
                if source_bitrate <= 64000:
                    raise ValueError("Lossy stream bitrate is at or below 64 kbps; retain the source or remux AAC")
            sample_rate = int(selected["sample_rate"])
            if sample_rate <= 0:
                raise ValueError("Invalid source sample rate")
            ffmpeg = _tool("ffmpeg")
            version = _run([ffmpeg, "-version"], budget).stdout.splitlines()[0]
            check_output_path(output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.mkdir(mode=0o700)
            created = True
            # PCM is only a mechanical duration measurement, never an archival copy.
            # The system temporary directory is selected by Python, not a fixed OS path.
            with tempfile.TemporaryDirectory(prefix="research-audio-compress-") as temporary:
                decoded = Path(temporary) / "duration.wav"
                before, input_decode = _decode_pcm(snapshot, decoded, selected["index"], ffmpeg, budget, channels)
                decoded.unlink()
                destination = output / "audio.m4a"
                command = [ffmpeg, "-nostdin", "-v", "error", "-n", "-xerror", "-err_detect", "explode",
                           "-protocol_whitelist", "file", "-format_whitelist", FORMAT_WHITELIST,
                           "-i", str(snapshot), "-map", f"0:{selected['index']}", "-vn", "-sn", "-dn",
                           "-map_metadata", "0", "-map_chapters", "-1"]
                if mode == "remux":
                    command += ["-c:a", "copy"]
                else:
                    command += ["-c:a", "aac", "-profile:a", "aac_low", "-b:a", "64000", "-ar", str(sample_rate)]
                    filters = []
                    if channel is not None:
                        filters.append(f"pan=mono|c0=c{channel}")
                    elif mono and channels > 1:
                        # Equal-weight average: level-neutral when channels carry the
                        # same content. Never `-ac 1` here — its float-pipeline rematrix
                        # is power-normalized (e.g. 0.707 per stereo channel) and raises
                        # sample-identical channels by about 3 dB with clipping peaks.
                        weight = f"{1 / channels:.10g}"
                        terms = "+".join(f"{weight}*c{i}" for i in range(channels))
                        filters.append(f"pan=mono|c0={terms}")
                    if attenuate_db:
                        filters.append(f"volume=-{attenuate_db}dB")
                    if filters:
                        command += ["-af", ",".join(filters)]
                command += ["-movflags", "+faststart", str(destination)]
                _run(command, budget)
                result, output_probe, _ = _probe_snapshot(destination, budget)
                actual = _select_stream(result, None)
                wanted_channels = 1 if mono or channel is not None else channels
                if (len(result["streams"]) != 1 or actual.get("codec_name") != "aac"
                        or actual.get("channels") != wanted_channels
                        or int(actual["sample_rate"]) != sample_rate
                        or mode == "encode" and actual.get("profile") != "LC"):
                    raise ValueError("Output encoding, sample rate or channels differ from the request")
                language = selected.get("tags", {}).get("language")
                if language and actual.get("tags", {}).get("language") != language:
                    raise ValueError("Output language tag differs from the selected stream")
                after, output_decode = _decode_pcm(destination, decoded, actual["index"], ffmpeg, budget, wanted_channels)
                delta = after["duration_seconds"] - before["duration_seconds"]
                if abs(delta) > 0.25:
                    raise ValueError(f"Decoded duration mismatch: {delta} seconds (tolerance 0.25)")
                receipt = {
                    "schema": "media_compression_receipt.v1", "operation": "compress", "mode": mode,
                    "source": identity, "source_media": metadata, "audio_stream_index": selected["index"],
                    "channel": channel, "mono": mono,
                    "unselected_audio_stream_indices": [s["index"] for s in metadata["streams"]
                        if s.get("codec_type") == "audio" and s["index"] != selected["index"]],
                    "target": {"container": "m4a", "codec": "aac", "profile": "LC" if mode == "encode" else selected.get("profile"),
                               "bit_rate": 64000 if mode == "encode" else None,
                               "channels": wanted_channels, "sample_rate": sample_rate},
                    "output_audio": file_identity(destination), "output_media": result,
                    "channel_levels": {"source": before.pop("channel_levels"), "output": after.pop("channel_levels"),
                                       "basis": "full_stream_float_before_downmix_and_resampling",
                                       "clipping_review": "pending"},
                    "duration_check": {"source_decoded": before, "output_decoded": after,
                                       "delta_seconds": delta, "tolerance_seconds": 0.25,
                                       "basis": "full_decode_pcm16_mono_16000_sample_counts"},
                    "time_mapping_review": "pending", "content_review": "pending", "listening_review": "pending",
                    "source_deleted": False, "commands": {"probe": probe_command, "source_decode": input_decode,
                        "convert": command, "output_probe": output_probe, "output_decode": output_decode},
                    "versions": {"ffmpeg": version, "ffprobe": probe_version},
                    "limitations": ["mechanical_checks_do_not_prove_content_or_perceptual_quality",
                        "duration_tolerance_does_not_prove_timestamp_alignment",
                        "one_selected_audio_stream_only; caller_accounts_for_other_tracks_channels_and_video",
                        "nominal_target_bitrate_is_not_exact_measured_bitrate",
                        "output_directory_is_not_a_multi_file_transaction; require receipt.json"],
                }
        budget.remaining()
        write_json_new(output / "receipt.json", receipt)
        return receipt
    except (Exception, KeyboardInterrupt) as error:
        if created:
            failure = {"operation": "compress", "status": "failed", "source": identity,
                       "error_type": type(error).__name__, "error": str(error), "source_deleted": False,
                       "partial_audio_exists": (output / "audio.m4a").exists()}
            if isinstance(error, MediaCommandError):
                failure.update(command=error.command, returncode=error.returncode, stderr=error.stderr)
            try:
                write_json_new(output / "failure.json", failure)
            except OSError:
                pass
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    for operation in ("probe", "prepare", "clip", "clip-many", "compress"):
        child = sub.add_parser(operation)
        child.add_argument("--input", required=True)
        child.add_argument("--output", required=True)
        child.add_argument("--expected-sha256")
        child.add_argument("--timeout", type=float, default=300, help="Shared operation time budget in seconds, at most 3600")
        if operation != "probe":
            child.add_argument("--stream-index", type=int, help="Explicit global audio stream index, required if ambiguous")
        if operation == "clip":
            child.add_argument("--start", type=float, required=True)
            child.add_argument("--end", type=float, required=True)
        if operation == "clip-many":
            child.add_argument("--intervals", required=True, help="JSON list of explicit start/end intervals")
        if operation == "compress":
            child.add_argument("--mode", choices=("encode", "remux"), required=True)
            child.add_argument("--attenuate-db", type=float, default=0,
                               help="Reduce all channels by 0 to 6 dB on encode (default: 0)")
            selection = child.add_mutually_exclusive_group()
            selection.add_argument("--channel", type=int, help="Select one channel from the chosen stream")
            selection.add_argument("--mono", action="store_true", help="Downmix only after caller checks channel contents")
    args = parser.parse_args(argv)
    try:
        check_output_path(args.output)
        keywords = {"expected_sha256": args.expected_sha256, "timeout": args.timeout}
        if args.operation == "probe":
            result = probe(args.input, **keywords)
            write_json_new(args.output, result)
        elif args.operation == "prepare":
            prepare(args.input, args.output, stream_index=args.stream_index, **keywords)
        elif args.operation == "compress":
            compress(args.input, args.output, mode=args.mode, stream_index=args.stream_index,
                     channel=args.channel, mono=args.mono, attenuate_db=args.attenuate_db, **keywords)
        elif args.operation == "clip-many":
            intervals, _ = read_json_checked(args.intervals)
            clip_many(args.input, args.output, intervals=intervals, stream_index=args.stream_index, **keywords)
        else:
            clip(args.input, args.output, start=args.start, end=args.end, stream_index=args.stream_index, **keywords)
        print(str(Path(args.output).absolute()))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, wave.Error) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
