"""Literal text alignment candidates from independent ASR; no listening approval."""
from __future__ import annotations

import argparse
from difflib import SequenceMatcher
import json
import re
import sys

from .artifacts import read_bytes_checked, read_json_checked, write_json_new
from .media_common import check_output_path
from .transcription import check_segments

# Preserve punctuation and Chinese characters as tokens; keep literal char spans.
_TOKENS = re.compile(r"[A-Za-z0-9]+(?:[.,:/%-][A-Za-z0-9]+)*|[\u3400-\u9fff]|[^\w\s]|\w+", re.UNICODE)


def _source(result, engine):
    if not isinstance(result, dict) or result.get("schema") != "transcription_result.v1" or result.get("status") not in (
            "completed_unreviewed", "completed_with_diagnostics"):
        raise ValueError("Only completed canonical ASR results can be compared")
    if result.get("job", {}).get("backend") != engine:
        raise ValueError(f"Expected independent {engine} result")
    source_hash = result.get("source", {}).get("sha256")
    if not isinstance(source_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", source_hash) or result["job"].get("audio_sha256") != source_hash:
        raise ValueError("ASR source identity differs from its job")
    diagnostics = check_segments(result["segments"], result["audio"]["duration_seconds"])
    pieces, ranges, offset = [], [], 0
    for i, segment in enumerate(result["segments"]):
        if not isinstance(segment, dict) or not isinstance(segment.get("text"), str):
            raise ValueError("Unstructured segment text requires explicit review before alignment")
        text = segment["text"]
        pieces.append(text)
        ranges.append({"segment_index": i, "char_range": [offset, offset + len(text)],
                       "start": segment.get("start"), "end": segment.get("end")})
        offset += len(text) + 1
    segment_text = "\n".join(pieces)
    raw_result = result.get("raw_result")
    raw_text = raw_result.get("text") if isinstance(raw_result, dict) else None
    text_issues = []
    basis_time = result.get("timestamp_basis", "backend_segment_timestamps")
    if engine == "qwen" and basis_time != "audio_chunk_bounds_not_word_alignment":
        basis_time = "unknown"
        text_issues.append({"code": "qwen_timestamp_basis_unverified"})
    if not isinstance(raw_text, str) or not raw_text.strip():
        text_issues.append({"code": "raw_full_text_missing_or_invalid", "raw_text_value": raw_text})
        text, basis = segment_text, "segments_fallback_raw_text_unavailable"
    else:
        text, basis = raw_text, "raw_result.text"
        if raw_text != segment_text:
            text_issues.append({"code": "raw_full_text_differs_from_segments",
                                "meaning": "literal_difference_not_automatically_resolved"})
    return {"text": text, "text_basis": basis, "raw_text": raw_text,
            "segment_text": segment_text, "segments": ranges, "segment_ranges_apply_to": "segment_text",
            "text_diagnostics": text_issues, "segment_check": diagnostics,
            "timestamp_basis": basis_time}


def align_text(left, right, *, max_tokens=30000):
    """One bounded global token alignment, preserving complete text and spans.

    Frequent-token suppression is SequenceMatcher's heuristic; matching is a
    candidate, never word accuracy or proof that an unmarked span is correct.
    """
    if not isinstance(left, str) or not isinstance(right, str):
        raise ValueError("Text inputs must be strings")
    if type(max_tokens) is not int or not 1 <= max_tokens <= 100000:
        raise ValueError("max_tokens must be in 1..100000")
    tokens = [list(_TOKENS.finditer(text)) for text in (left, right)]
    if any(len(t) > max_tokens for t in tokens):
        raise ValueError("Text exceeds explicit token limit; provide reviewed bounded sections")
    matcher = SequenceMatcher(None, [m[0] for m in tokens[0]], [m[0] for m in tokens[1]], autojunk=True)
    blocks = []
    for kind, a, b, c, d in matcher.get_opcodes():
        spans = []
        for matches, start, end, text in ((tokens[0], a, b, left), (tokens[1], c, d, right)):
            first = matches[start].start() if start < len(matches) else len(text)
            last = matches[end-1].end() if end > start else first
            spans.append([first, last])
        blocks.append({"kind": kind, "left_tokens": [a, b], "right_tokens": [c, d],
                       "left_chars": spans[0], "right_chars": spans[1]})
    return {"blocks": blocks, "token_counts": [len(t) for t in tokens],
            "literal_text_equal": left == right,
            "limits": ["whitespace_not_tokenized_but_full_text_retained", "heuristic_not_proof_of_alignment_or_accuracy",
                       "equal_blocks_still_require_applicable_content_and_listening_checks"]}


def _char_range(value, length):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(type(n) is not int for n in value)
            or not 0 <= value[0] <= value[1] <= length):
        raise ValueError("Expected a half-open character range within its declared text")
    return value


def _alignment(comparison, alignment_index, collection):
    if (not isinstance(comparison, dict) or comparison.get("schema") != "transcript_comparison.v1"
            or collection not in ("alignments", "segment_alignments")):
        raise ValueError("Expected a canonical comparison and a cross-source alignment collection")
    alignments = comparison[collection]
    if type(alignment_index) is not int or not 0 <= alignment_index < len(alignments):
        raise ValueError("Invalid alignment_index")
    return alignments[alignment_index]


def locate_alignment_block(comparison, alignment_index, block_index, *, collection="segment_alignments"):
    """Return literal block text and intersecting whole ASR segments, never token-indexed times."""
    alignment = _alignment(comparison, alignment_index, collection)
    if type(block_index) is not int or not 0 <= block_index < len(alignment["blocks"]):
        raise ValueError("Invalid block_index")
    return _locate(comparison, alignment, alignment["blocks"][block_index])


def iter_alignment_blocks(comparison, alignment_index, *, collection="segment_alignments"):
    """Map an ordered alignment in one sweep, without rebuilding segment offsets."""
    alignment = _alignment(comparison, alignment_index, collection)
    cursors = {}
    for side in ("left", "right"):
        source = comparison["sources"][alignment[side]]
        last = 0
        for segment in source["segments"]:
            start, end = _char_range(segment["char_range"], len(source["segment_text"]))
            if start < last:
                raise ValueError("Segment text ranges must be ordered and disjoint")
            last = end
        cursors[side] = (0, 0)
    for block in alignment["blocks"]:
        yield _locate(comparison, alignment, block, cursors)


def _locate(comparison, alignment, block, cursors=None):
    result = {"kind": block["kind"], "audio_sha256": comparison["audio_sha256"],
              "content_review": "pending", "listening_review": "pending"}
    for side in ("left", "right"):
        name = alignment[side]
        source = comparison["sources"][name]
        field = alignment.get(side + "_field", "text")
        text = source[field]
        if not isinstance(text, str):
            raise ValueError("Alignment field must contain text")
        first, last = _char_range(block[side + "_chars"], len(text))
        spans = []
        if first == last:
            status = "empty_span"
        elif name == "reference":
            status = "reference_has_no_audio_timestamps"
        elif source.get("segment_ranges_apply_to") != "segment_text" or text != source.get("segment_text"):
            status = "unmapped_text_basis"
        else:
            index, previous = cursors[side] if cursors is not None else (0, 0)
            if first < previous:
                raise ValueError("Alignment blocks must be ordered and disjoint")
            for i in range(index, len(source["segments"])):
                segment = source["segments"][i]
                start, end = _char_range(segment["char_range"], len(text))
                if cursors is not None and start >= last:
                    break
                if end <= last:
                    index = i + 1
                if max(start, first) < min(end, last):
                    spans.append(dict(segment))
            if cursors is not None:
                cursors[side] = (index, last)
            status = "segment_candidates" if spans else "no_segment_overlap"
        result[side] = {"source": name, "text_field": field, "char_range": [first, last],
                        "text": text[first:last], "mapping_status": status, "segments": spans,
                        "timestamp_basis": source["timestamp_basis"],
                        "segment_check": source.get("segment_check")}
    return result


def align_sections(left, right, sections, *, max_tokens=30000):
    """Align explicitly paired, exhaustive text sections; no automatic time/proportion split.

    Character offsets in output blocks refer to the original full texts. Token
    offsets remain local to each section. A zero-length side can represent an
    insertion/deletion; both texts must still be covered exactly once in order.
    """
    if not isinstance(left, str) or not isinstance(right, str):
        raise ValueError("Text inputs must be strings")
    if not isinstance(sections, list) or not sections:
        raise ValueError("Provide a nonempty explicit section plan")
    cursor = [0, 0]
    for section in sections:
        if not isinstance(section, dict) or set(section) != {"left_chars", "right_chars"}:
            raise ValueError("Each section must contain left_chars and right_chars")
        for i, (side, text) in enumerate((("left", left), ("right", right))):
            start, end = _char_range(section[side + "_chars"], len(text))
            if start != cursor[i]:
                raise ValueError(f"{side} section coverage has a gap, overlap or reordered range")
            cursor[i] = end
    if cursor != [len(left), len(right)]:
        raise ValueError("Section coverage omits the end of an input text")
    outputs = []
    for section in sections:
        a, b = section["left_chars"]; c, d = section["right_chars"]
        aligned = align_text(left[a:b], right[c:d], max_tokens=max_tokens)
        for block in aligned["blocks"]:
            block["left_chars"] = [v + a for v in block["left_chars"]]
            block["right_chars"] = [v + c for v in block["right_chars"]]
        outputs.append({**section, **aligned, "token_coordinates": "section_local",
                        "character_coordinates": "full_input_text"})
    return {"schema": "text_section_comparison.v1", "left_text": left, "right_text": right,
            "sections": outputs, "literal_coverage_complete": True,
            "content_review": "pending", "listening_review": "pending",
            "limits": ["section_pairing_is_caller_declared_not_verified", "no_audio_time_inference"]}


def compare_results(whisper, qwen, *, reference_text=None, max_tokens=30000):
    sources = {"whisper": _source(whisper, "whisper"), "qwen": _source(qwen, "qwen")}
    if whisper["source"]["sha256"] != qwen["source"]["sha256"] or whisper["audio"] != qwen["audio"]:
        raise ValueError("Independent ASR inputs must be the same prepared audio")
    if reference_text is not None:
        if not isinstance(reference_text, str):
            raise ValueError("reference_text must be explicit text")
        sources["reference"] = {"text": reference_text, "segments": [], "timestamp_basis": "none"}
    pairs = [("whisper", "qwen")]
    if reference_text is not None:
        pairs += [("whisper", "reference"), ("qwen", "reference")]
    alignments = []
    segment_alignments, source_alignments = [], []
    for name, source in sources.items():
        if source.get("text_basis") == "raw_result.text" and source["text"] != source["segment_text"]:
            source_alignments.append({"source": name, "left_field": "raw_text", "right_field": "segment_text",
                **align_text(source["text"], source["segment_text"], max_tokens=max_tokens)})
    for left, right in pairs:
        alignment = align_text(sources[left]["text"], sources[right]["text"], max_tokens=max_tokens)
        # Offsets refer to the retained complete text; segment ranges separately
        # map any block to whole ASR segments/chunks, not invented word timestamps.
        alignments.append({"left": left, "right": right, **alignment})
        if any(sources[name].get("segment_text", sources[name]["text"]) != sources[name]["text"] for name in (left, right)):
            segment_alignments.append({"left": left, "right": right,
                "left_field": "segment_text" if left != "reference" else "text",
                "right_field": "segment_text" if right != "reference" else "text",
                **align_text(sources[left].get("segment_text", sources[left]["text"]),
                             sources[right].get("segment_text", sources[right]["text"]), max_tokens=max_tokens)})
    return {"schema": "transcript_comparison.v1", "audio_sha256": whisper["source"]["sha256"],
            "sources": sources, "alignments": alignments,
            "segment_alignments": segment_alignments, "within_source_alignments": source_alignments,
            "content_review": "pending", "listening_review": "pending",
            "limits": ["no_automatic_correction_or_reference_authority_judgement",
                       "segment_times_may_be_coarse_chunk_bounds", "no_financial_number_or_speaker_validation"]}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for engine in ("whisper", "qwen"):
        p.add_argument("--" + engine, required=True)
        p.add_argument("--" + engine + "-sha256", required=True)
    p.add_argument("--reference"); p.add_argument("--reference-sha256")
    p.add_argument("--max-tokens", type=int, default=30000)
    p.add_argument("--output", required=True)
    a = p.parse_args(argv)
    try:
        check_output_path(a.output)
        whisper, wi = read_json_checked(a.whisper, a.whisper_sha256)
        qwen, qi = read_json_checked(a.qwen, a.qwen_sha256)
        reference, ri = None, None
        if bool(a.reference) != bool(a.reference_sha256):
            raise ValueError("Reference requires both path and SHA-256")
        if a.reference:
            raw, ri = read_bytes_checked(a.reference, a.reference_sha256)
            reference = raw.decode("utf-8")
        result = compare_results(whisper, qwen, reference_text=reference, max_tokens=a.max_tokens)
        result["inputs"] = {"whisper": wi, "qwen": qi, "reference": ri}
        write_json_new(a.output, result)
        print(json.dumps({"output": a.output, "content_review": "pending", "listening_review": "pending"}))
        return 0
    except (ValueError, OSError, TypeError, KeyError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
