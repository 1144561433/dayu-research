"""Single-file media/ASR composition and literal machine-transcript exports.

No download, model discovery, batch scheduling, transcript correction, or source
deletion. Existing ASR results can be exported without loading a model again.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import json
import math
from pathlib import Path
import re
import sys

from . import media, transcription
from .artifacts import read_json_checked, write_bytes_new, write_json_new
from .media_common import check_output_path, file_identity


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("Expected a SHA-256")
    return value.lower()


def _md(value):
    text = html.escape(str(value), quote=False)
    text = re.sub(r"([\\`*_{}\[\]()#+.!|])", r"\\\1", text)
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def _stamp(milliseconds):
    return (f"{milliseconds // 3600000:02d}:{milliseconds // 60000 % 60:02d}:"
            f"{milliseconds // 1000 % 60:02d},{milliseconds % 1000:03d}")


def validate_result(result, media_receipt):
    if not isinstance(result, dict) or result.get("schema") != "transcription_result.v1":
        raise ValueError("Expected a transcription_result.v1 result")
    if result.get("status") not in ("completed_unreviewed", "completed_with_diagnostics"):
        raise ValueError("Only completed machine ASR results can be exported")
    duration = result["audio"]["duration_seconds"]
    segments = result["segments"]
    checked = transcription.check_segments(segments, duration)
    source_hash = _digest(result["source"]["sha256"])
    if source_hash != _digest(result["job"]["audio_sha256"]):
        raise ValueError("ASR input and job audio identities differ")
    if not isinstance(result.get("diagnostics"), list):
        raise ValueError("ASR diagnostics must be a list")
    for field in ("model_files", "raw_result"):
        if not isinstance(result.get(field), dict) or not result[field]:
            raise ValueError(f"Missing ASR {field}")
    if (result["job"].get("backend") == "qwen"
            and result.get("timestamp_basis") != "audio_chunk_bounds_not_word_alignment"):
        raise ValueError("Qwen timestamps must identify audio chunk bounds")
    if media_receipt:
        receipt = media_receipt["value"]
        if not isinstance(receipt, dict) or receipt.get("operation") not in ("prepare", "clip"):
            raise ValueError("Expected a media prepare/clip receipt")
        if (_digest(receipt["output_audio"]["sha256"]) != source_hash or
                receipt["output_audio"]["duration_seconds"] != duration):
            raise ValueError("Media receipt does not match ASR audio")

    return checked


def _products(result, identity, *, title, source_description, media_receipt):
    checked = validate_result(result, media_receipt)
    segments = result["segments"]
    duration = result["audio"]["duration_seconds"]
    windows, subtitles, srt_issues = [], [], []
    rows = []
    issues_by_index = {}
    for diagnostic in checked["diagnostics"]:
        if "index" in diagnostic:
            issues_by_index.setdefault(diagnostic["index"], []).append(diagnostic["code"])
    if not segments:
        srt_issues.append({"code": "no_segments"})
    timestamp_basis = result.get("timestamp_basis", "backend_segment_timestamps")
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            srt_issues.append({"code": "invalid_segment", "index": index})
            rows.append(f"| {index} | — | — | {_md(json.dumps(segment, ensure_ascii=False))} |")
            windows.append({"id": f"segment-{index}", "segment_index": index,
                            "start": None, "end": None, "raw_segment": segment,
                            "reasons": list(issues_by_index.get(index, [])),
                            "valid_audio_interval": False, "listening_review": "pending"})
            continue
        start, end, text = segment.get("start"), segment.get("end"), segment.get("text")
        valid_time = (all(isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t)
                          for t in (start, end)) and 0 <= start < end <= duration)
        reasons = list(issues_by_index.get(index, []))
        if isinstance(text, str) and re.search(r"\d", text):
            reasons.append("contains_digits_not_financially_checked")
        if reasons:
            windows.append({"id": f"segment-{index}", "segment_index": index, "start": start, "end": end,
                            "text": text, "reasons": reasons, "valid_audio_interval": valid_time,
                            "listening_review": "pending"})
        rows.append(f"| {index} | {_md(start)} | {_md(end)} | {_md(text)} |")
        if not valid_time or not isinstance(text, str) or not text.strip():
            srt_issues.append({"code": "invalid_subtitle_segment", "index": index})
            continue
        first, last = round(start * 1000), round(end * 1000)
        display_text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if last <= first or re.search(r"\n[ \t]*\n", display_text) or "\x00" in display_text:
            srt_issues.append({"code": "not_representable_in_srt", "index": index})
            continue
        subtitles.append(f"{index+1}\n{_stamp(first)} --> {_stamp(last)}\n{display_text}\n")
    for index, (start, end) in enumerate(checked["timestamp_coverage"]["uncovered_intervals"]):
        windows.append({"id": f"gap-{index}", "start": start, "end": end,
                        "reasons": ["uncovered_timestamp_interval_may_be_silence_or_unrecognized_speech"],
                        "valid_audio_interval": True, "listening_review": "pending"})

    package = {"schema": "transcript_products.v1", "title": title,
               "source_description": {"text": source_description, "authority": "caller_supplied_not_tool_verified"},
               "label": "本地语音识别衍生稿，非公司发布逐字稿", "asr_input": identity,
               "asr_result": result, "media_receipt": media_receipt,
               "content_review": "pending", "listening_review": "pending",
               "time_axis": "input_wav_samples_from_zero; original_video_mapping_not_asserted",
               "timestamp_basis": timestamp_basis,
               "segment_check": checked, "srt_issues": srt_issues,
               "presentation": "JSON retains literal segments; Markdown escapes markup; SRT rounds to nearest millisecond and normalizes line endings only"}
    review = {"schema": "transcript_review_windows.v1", "asr_input": identity,
              "time_axis": package["time_axis"], "listening_review": "pending", "windows": windows,
              "timestamp_basis": timestamp_basis,
              "limits": ["machine_suggestions_not_exhaustive_review", "digit_detection_omits_spelled_numbers",
                         "no_financial_comparison_or_correctness_judgement", "no_automatic_clips_or_corrections"]}
    markdown = "\n".join([f"# {_md(title)}", "", "> 本地语音识别衍生稿，非公司发布逐字稿；内容和原音核听均待核。", "",
                           f"来源说明（调用方提供）：{_md(source_description)}", "",
                           f"识别结果 SHA-256：`{identity['sha256']}`。时间轴为输入 WAV 零点，不自动等同原视频时间。", "",
                           "[完整来源、模型与原始识别](transcript.json) · [待核听候选窗口](review_windows.json)", "",
                           "窗口只提示数字字符、结构诊断和时间戳空白；无提示也不代表已核听或数字正确。", "",
                           "| 段序号 | 起始秒 | 结束秒 | 识别原文 |", "| --- | --- | --- | --- |", *rows, ""])
    if timestamp_basis == "audio_chunk_bounds_not_word_alignment":
        markdown = markdown.replace("| 段序号 |", "Qwen 时间范围对应输入音频分块，句内及逐词位置尚待定位；分块覆盖不证明识别完整。\n\n| 分块序号 |", 1)
    return package, review, markdown, None if srt_issues else "\n".join(subtitles)


def export_products(asr_path, output_dir, *, title, source_description,
                    expected_sha256=None, media_receipt_path=None):
    """Export an existing canonical result; never load a model or edit its bytes."""
    output = check_output_path(output_dir)
    _text(title, "title"); _text(source_description, "source_description")
    result, identity = read_json_checked(asr_path, expected_sha256)
    receipt = None
    if media_receipt_path is not None:
        value, receipt_identity = media.read_receipt(media_receipt_path)
        receipt = {"identity": receipt_identity, "value": value}
    package, review, markdown, srt = _products(result, identity, title=title,
                                             source_description=source_description, media_receipt=receipt)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.mkdir()
    files = []
    try:
        files.append(write_json_new(output / "transcript.json", package))
        files.append(write_json_new(output / "review_windows.json", review))
        files.append(write_bytes_new(output / "transcript.md", markdown.encode("utf-8")))
        if srt is not None:
            files.append(write_bytes_new(output / "transcript.srt", srt.encode("utf-8")))
        diagnostics = (result["status"] == "completed_with_diagnostics" or result["diagnostics"]
                       or package["segment_check"]["diagnostics"] or package["srt_issues"])
        manifest = {"schema": "transcript_export_receipt.v1",
                    "status": "completed_with_diagnostics" if diagnostics else "completed_unreviewed",
                    "asr_input": identity, "files": files, "srt_generated": srt is not None,
                    "srt_issues": package["srt_issues"], "content_review": "pending", "listening_review": "pending"}
        write_json_new(output / "receipt.json", manifest)
        return manifest
    except (Exception, KeyboardInterrupt) as error:
        _failure(output, "export", error)
        raise


def _failure(output, stage, error):
    try:
        write_json_new(output / "failure.json", {"status": "failed", "stage": stage,
                       "error": {"type": type(error).__name__, "message": str(error)},
                       "finished_at": datetime.now(timezone.utc).isoformat(),
                       "meaning": "Partial artifacts may remain; no automatic retry or completion approval"})
    except (OSError, ValueError):
        pass


def run_pipeline(job, output_dir):
    """Compose the existing prepare/run/export functions for one explicit file."""
    output = check_output_path(output_dir)
    required = {"schema", "input", "input_sha256", "title", "source_description", "transcription"}
    optional = {"stream_index", "media_timeout_seconds"}
    if not isinstance(job, dict) or required - job.keys() or job.keys() - required - optional:
        raise ValueError("Invalid audio pipeline job fields")
    if job["schema"] != "audio_pipeline_job.v1":
        raise ValueError("Expected audio_pipeline_job.v1")
    for name in ("input", "title", "source_description"):
        _text(job[name], name)
    source_hash = _digest(job["input_sha256"])
    options = job["transcription"]
    allowed = {"backend", "model_dir", "model_id", "model_revision", "language", "parameters", "timeout_seconds"}
    if not isinstance(options, dict) or options.keys() - allowed:
        raise ValueError("transcription must contain only explicit model/runtime options")
    # Pure option validation before decoding; the future WAV binding is replaced
    # with actual prepare output before saving a job or invoking ASR.
    validated = transcription.validate_job({**options, "schema": transcription.SCHEMA,
                         "audio_path": str(output / "prepared/audio.wav"), "audio_sha256": source_hash})
    stream = job.get("stream_index")
    if stream is not None and (type(stream) is not int or stream < 0):
        raise ValueError("stream_index must be a nonnegative integer")
    timeout = job.get("media_timeout_seconds", 300)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 3600:
        raise ValueError("media_timeout_seconds must be in (0, 3600]")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.mkdir()
    stage = "prepare"
    try:
        write_json_new(output / "request.json", job)
        prepared = media.prepare(job["input"], output / "prepared", expected_sha256=source_hash,
                                 stream_index=stream, timeout=timeout)
        actual_job = {**validated, "audio_path": prepared["output_audio"]["path"],
                      "audio_sha256": prepared["output_audio"]["sha256"]}
        write_json_new(output / "asr_job.json", actual_job)
        stage = "transcription"
        result = transcription.run_job(actual_job, output / "asr.json")
        if result["status"] == "failed":
            raise RuntimeError("ASR failed; see asr.json for preserved backend details")
        stage = "export"
        exported = export_products(output / "asr.json", output / "products", title=job["title"],
                                   source_description=job["source_description"],
                                   media_receipt_path=output / "prepared/receipt.json")
        receipt = {"schema": "audio_pipeline_receipt.v1", "status": exported["status"],
                   "source": prepared["source"], "content_review": "pending", "listening_review": "pending",
                   "artifacts": [file_identity(output / name) for name in
                                 ("request.json", "prepared/receipt.json", "asr_job.json", "asr.json", "products/receipt.json")]}
        write_json_new(output / "receipt.json", receipt)
        return receipt
    except (Exception, KeyboardInterrupt) as error:
        _failure(output, stage, error)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--job", required=True)
    export = commands.add_parser("export")
    export.add_argument("--input", required=True)
    export.add_argument("--expected-sha256")
    export.add_argument("--media-receipt")
    export.add_argument("--title", required=True)
    export.add_argument("--source-description", required=True)
    for sub in (run, export):
        sub.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            job, _ = read_json_checked(args.job)
            result = run_pipeline(job, args.output)
        else:
            result = export_products(args.input, args.output, title=args.title,
                                     source_description=args.source_description, expected_sha256=args.expected_sha256,
                                     media_receipt_path=args.media_receipt)
        print(json.dumps({"output": str(Path(args.output).absolute()), "status": result["status"]}))
        return 1 if result["status"] == "completed_with_diagnostics" else 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, TypeError, KeyError, RuntimeError, OverflowError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
