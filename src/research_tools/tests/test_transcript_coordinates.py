"""Character coordinates and literal coverage, independent of ASR accuracy."""
import unittest

from src.research_tools import transcript_compare as compare


def result(engine, text, segments):
    return {"schema": "transcription_result.v1", "status": "completed_unreviewed",
            "job": {"backend": engine, "audio_sha256": "a" * 64},
            "source": {"sha256": "a" * 64}, "audio": {"duration_seconds": 20},
            "raw_result": {"text": text}, "segments": segments}


class CoordinateTests(unittest.TestCase):
    def test_empty_segments_are_not_timestamp_candidates(self):
        segments = [{"start": 0, "end": 1, "text": "yes"}, {"start": 1, "end": 19, "text": ""},
                    {"start": 19, "end": 20, "text": "no"}]
        pair = compare.compare_results(result("whisper", "yes no", segments),
                                       result("qwen", "yes no", [{"start": 0, "end": 20, "text": "yes no"}]))
        block = compare.locate_alignment_block(pair, 0, 0)
        self.assertEqual([s['segment_index'] for s in block['left']['segments']], [0, 2])
        self.assertNotEqual(block['right']['timestamp_basis'], 'backend_segment_timestamps')

    def comparison(self):
        segments = [{"start": 0, "end": 7, "text": "Revenue 10."},
                    {"start": 7, "end": 20, "text": "Margin 27%."}]
        return compare.compare_results(
            result("whisper", "Different raw prefix. Revenue 10. Margin 27%.", segments),
            result("qwen", "Revenue 10.\nMargin 28%.",
                   [segments[0], {"start": 7, "end": 20, "text": "Margin 28%."}]),
            reference_text="Revenue 10.\nMargin 27%.")

    def test_declared_segment_text_and_whole_chunk_bounds(self):
        comparison = self.comparison()
        blocks = comparison["segment_alignments"][0]["blocks"]
        index = next(i for i, b in enumerate(blocks) if b["kind"] == "replace")
        block = compare.locate_alignment_block(comparison, 0, index)
        self.assertEqual(block["left"]["text"], "27")
        self.assertEqual(block["right"]["text"], "28")
        self.assertEqual(block["left"]["text_field"], "segment_text")
        self.assertEqual(block["left"]["segments"], [{"segment_index": 1,
            "char_range": [12, 23], "start": 7, "end": 20}])
        first = compare.locate_alignment_block(comparison, 0, 0)
        self.assertEqual(first["left"]["segments"][0]["start"], 0)
        self.assertEqual(block["listening_review"], "pending")

    def test_bulk_locations_match_individual_blocks_with_coarse_chunks_and_empty_segments(self):
        pair = compare.compare_results(
            result("whisper", "yes no end", [{"start": 0, "end": 4, "text": "yes"},
                                             {"start": 4, "end": 9, "text": ""},
                                             {"start": 9, "end": 20, "text": "no end"}]),
            result("qwen", "yes maybe no final", [{"start": 0, "end": 20, "text": "yes maybe no final"}]),
            reference_text="no final")
        for collection in ("alignments", "segment_alignments"):
            for i, alignment in enumerate(pair[collection]):
                expected = [compare.locate_alignment_block(pair, i, j, collection=collection)
                            for j in range(len(alignment["blocks"]))]
                self.assertEqual(list(compare.iter_alignment_blocks(pair, i, collection=collection)), expected)
        pair["sources"]["whisper"]["segments"][2]["char_range"] = [0, 1]
        with self.assertRaisesRegex(ValueError, "ordered"):
            list(compare.iter_alignment_blocks(pair, 0))

    def test_raw_text_reference_and_empty_spans_do_not_invent_timestamps(self):
        comparison = self.comparison()
        first = compare.locate_alignment_block(comparison, 0, 0, collection="alignments")
        self.assertEqual(first["left"]["mapping_status"], "unmapped_text_basis")
        self.assertEqual(first["left"]["segments"], [])
        self.assertEqual(first["right"]["mapping_status"], "empty_span")
        reference = compare.locate_alignment_block(comparison, 1, 0)
        self.assertEqual(reference["right"]["mapping_status"], "reference_has_no_audio_timestamps")
        self.assertEqual(reference["right"]["segments"], [])

    def test_sections_preserve_whitespace_unicode_and_global_char_coordinates(self):
        left, right = "首段 10\n\n末段 20", "首段 11\n\n末段 21"
        sections = [{"left_chars": [0, 7], "right_chars": [0, 7]},
                    {"left_chars": [7, len(left)], "right_chars": [7, len(right)]}]
        output = compare.align_sections(left, right, sections, max_tokens=3)
        self.assertTrue(output["literal_coverage_complete"])
        for side, text in (("left", left), ("right", right)):
            self.assertEqual("".join(text[s[side + "_chars"][0]:s[side + "_chars"][1]]
                                     for s in output["sections"]), text)
        block = output["sections"][1]["blocks"][-1]
        a, b = block["left_chars"]
        self.assertEqual(left[a:b], "20")
        self.assertEqual(output["content_review"], "pending")

    def test_sections_reject_gaps_overlap_tail_and_oversized_sections(self):
        for ranges in ([[0, 2], [3, 5]], [[0, 3], [2, 5]], [[0, 4]], [[1, 5]]):
            plan = [{"left_chars": r, "right_chars": r} for r in ranges]
            with self.subTest(ranges=ranges), self.assertRaises(ValueError):
                compare.align_sections("a b c", "a b c", plan)
        with self.assertRaisesRegex(ValueError, "token limit"):
            compare.align_sections("a b c", "a b c", [{"left_chars": [0, 5], "right_chars": [0, 5]}], max_tokens=2)


if __name__ == "__main__":
    unittest.main()
