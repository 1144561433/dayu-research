"""Trial PDF text, location and evidence tools; no financial interpretation or OCR.

Coordinates are unrotated CropBox-relative points (72 points/inch), origin top-left.
Rendering also removes page rotation in memory; original_rotation is retained.
All parsing and images use a single byte snapshot, never a reopened source path.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from copy import deepcopy
from io import BytesIO
import json
import math
from pathlib import Path
import sys

from PIL import Image, ImageDraw
from . import pdf_backend

from .artifacts import within_directory, read_bytes_checked, read_json_checked, write_bytes_new, write_json_new


COORDINATES = "unrotated CropBox-relative page points; top-left origin; 72 points/inch; PNG rotation=0"
PROJECT = Path(__file__).resolve().parents[2]


def _output(path: str | Path) -> Path:
    path = Path(path).absolute()
    resolved = path.resolve()
    if any(within_directory(resolved, PROJECT / name) for name in ("data", "1财报")):
        raise ValueError("Trial outputs must not be written into data/ or 1财报/")
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"Output already exists: {path}")
    return path


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _rectangle(value, bounds, name="bbox") -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError(f"{name} must contain four point coordinates")
    if not all(map(_finite, value)):
        raise ValueError(f"{name} coordinates must be finite numbers")
    x0, y0, x1, y1 = map(float, value)
    if not (bounds[0] <= x0 < x1 <= bounds[2] and bounds[1] <= y0 < y1 <= bounds[3]):
        raise ValueError(f"{name} is empty, inverted, or outside {bounds}")
    return [x0, y0, x1, y1]


def _intersects(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _contains(outer, inner):
    return outer[0] <= inner[0] and outer[1] <= inner[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


class PDFSnapshot:
    """A single read with text and render operations on those exact bytes."""

    def __init__(self, path, expected_sha256=None, *, text_mode="default"):
        if text_mode not in ("default", "ignore_actualtext"):
            raise ValueError("text_mode must be default or ignore_actualtext")
        self.text_mode = text_mode
        self.content, self._identity = read_bytes_checked(path, expected_sha256)
        self.document = pdf_backend.PDFDocument(self.content)
        self._pages = {}

    @property
    def identity(self):
        return dict(self._identity)

    def parser_identity(self, mode=None):
        return pdf_backend.parser_identity(self.text_mode if mode is None else mode)

    @property
    def text_identity(self):
        return {"source_sha256": self.identity["sha256"], "parser": self.parser_identity()}

    def check_text_identity(self, spec):
        # Explicit parser identities must match. Identity-free default-mode maps
        # are manual coordinates; historical generated locations must be regenerated.
        identity = spec.get("text_identity")
        if identity is None and self.text_mode == "default":
            return
        if identity != self.text_identity:
            raise ValueError("text_identity must match PDF bytes, parser version and text mode")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.document.close()

    def page_index(self, number, *, text_mode=None):
        return deepcopy(self._page(number, text_mode=text_mode))

    def _page(self, number, *, text_mode=None):
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= len(self.document):
            raise ValueError(f"Physical page must be an integer from 1 to {len(self.document)}")
        mode = self.text_mode if text_mode is None else text_mode
        parser = self.parser_identity(mode)
        key = (number, mode)
        if key in self._pages:
            return self._pages[key]
        bounds, rotation, tuples = self.document.textmap(number, mode)
        origin_x, origin_y, right, bottom = bounds
        text, chars, blocks = [], [], []
        lines = [[]]
        for character, glyph in tuples:
            for c in character:
                if c == "\n" and glyph is None:
                    lines.append([])
                else:
                    lines[-1].append((c, glyph))
        for line in lines:
            if not line:
                continue
            line_id = f"{len(blocks)}:0"
            start = len(text)
            spans = []
            for c, glyph in line:
                box = ([glyph['x0'] - origin_x, glyph['top'] - origin_y,
                        glyph['x1'] - origin_x, glyph['bottom'] - origin_y] if glyph else None)
                font = glyph.get('fontname') if glyph else None
                size = glyph.get('size') if glyph else None
                if not spans or (font, size) != (spans[-1]['font'], spans[-1]['size']):
                    spans.append({'span_index': len(spans), 'start': len(text), 'end': len(text),
                                  'bbox': box, 'font': font, 'size': size})
                span = spans[-1]
                item = {'offset': len(text), 'char': c, 'bbox': box,
                        'line_id': line_id, 'span_index': span['span_index']}
                if glyph and glyph.get('geometry'):
                    item['geometry'] = glyph['geometry']
                if glyph is None:
                    item['synthetic_layout_whitespace'] = True
                chars.append(item)
                text.append(c)
                span['end'] = len(text)
                if box:
                    span['bbox'] = _union([span['bbox'], box]) if span['bbox'] else box
            boxes = [c['bbox'] for c in chars[start:] if c['bbox'] is not None]
            line_box = _union(boxes) if boxes else [0, 0, 0, 0]
            blocks.append({'block_index': len(blocks), 'type': 0, 'bbox': line_box,
                           'lines': [{'line_id': line_id, 'bbox': line_box,
                                      'start': start, 'end': len(text), 'spans': spans}]})
            chars.append({'offset': len(text), 'char': "\n", 'bbox': None,
                          'line_id': line_id, 'synthetic_line_separator': True})
            text.append("\n")
        result = {'physical_page': number, 'bounds': [0, 0, right - origin_x, bottom - origin_y],
                  'original_rotation': rotation, 'text': ''.join(text),
                  'characters': chars, 'blocks': blocks,
                  'native_text_status': 'present' if any(c['bbox'] and not c['char'].isspace() for c in chars) else 'no_native_text',
                  'text_identity': {'source_sha256': self.identity['sha256'], 'parser': parser},
                  'parser_diagnostics': self.document.diagnostics}
        self._pages[key] = result
        return result

    def index(self, pages=None):
        selected = list(pages) if pages is not None else list(range(1, len(self.document) + 1))
        if not selected or len(set(selected)) != len(selected):
            raise ValueError("Select at least one physical page without duplicates")
        indexed = [self.page_index(p) for p in selected]
        return {"tool_status": "trial_candidate", "source": self.identity, "coordinate_system": COORDINATES,
                "parser": self.parser_identity(), "text_identity": self.text_identity,
                "parser_diagnostics": self.document.diagnostics,
                "page_count": len(self.document), "pages": indexed}



def locate_quote(index, quote, mode="exact"):
    """Return every occurrence, including overlapping matches; never choose a winner."""
    if mode not in ("exact", "whitespace") or not isinstance(quote, str) or not quote:
        raise ValueError("A nonempty quote and mode exact or whitespace are required")
    needle = "".join(c for c in quote if not c.isspace()) if mode == "whitespace" else quote
    if not needle:
        raise ValueError("Quote is empty after whitespace removal")
    matches = []
    for page in index["pages"]:
        chars = page["characters"]
        positions = [i for i, c in enumerate(chars) if mode == "exact" or not c["char"].isspace()]
        haystack = "".join(chars[i]["char"] for i in positions)
        start = haystack.find(needle)
        while start >= 0:
            offsets = positions[start:start + len(needle)]
            a, end = offsets[0], offsets[-1] + 1
            by_line = defaultdict(list)
            for i in offsets:
                if chars[i]["bbox"] is not None:
                    by_line[chars[i]["line_id"]].append(chars[i]["bbox"])
            matches.append({"physical_page": page["physical_page"], "start": a, "end": end,
                            "original_text": page["text"][a:end],
                            "line_bboxes": [{"line_id": key, "bbox": _union(boxes)} for key, boxes in by_line.items()]})
            start = haystack.find(needle, start + 1)
    return {"tool_status": "trial_candidate", "source": index["source"], "coordinate_system": COORDINATES,
            "parser": index["parser"], "text_identity": index.get("text_identity"),
            "parser_diagnostics": index.get("parser_diagnostics"),
            "quote": quote, "match_mode": mode,
            "normalization": "none" if mode == "exact" else "remove Unicode whitespace only; preserve all other characters",
            "status": "not_found" if not matches else "found" if len(matches) == 1 else "ambiguous",
            "matches": matches, "searched_pages": [p["physical_page"] for p in index["pages"]],
            "pages_without_native_text": [p["physical_page"] for p in index["pages"] if p["native_text_status"] == "no_native_text"]}


def read_cells(source: PDFSnapshot, cell_map):
    """Read only explicitly mapped boxes; text is a candidate, never a verified fact."""
    if not isinstance(cell_map, dict) or cell_map.get("source_sha256") != source.identity["sha256"]:
        raise ValueError("cell_map.source_sha256 must match the actual PDF byte snapshot")
    source.check_text_identity(cell_map)
    cells = cell_map.get("cells")
    if not isinstance(cells, list) or not cells:
        raise ValueError("cell_map.cells must be a nonempty list")
    results = []
    seen = set()
    for cell in cells:
        if not isinstance(cell, dict) or not isinstance(cell.get("cell_id"), str) or not cell["cell_id"] or cell["cell_id"] in seen:
            raise ValueError("Each cell needs a distinct nonempty cell_id")
        seen.add(cell["cell_id"])
        page = source._page(cell.get("physical_page"))
        box = _rectangle(cell.get("bbox"), page["bounds"])
        selected, partial = [], []
        for char in page["characters"]:
            if char["bbox"] is None:
                continue
            if _contains(box, char["bbox"]):
                # Layout gaps have no glyph box. Preserve only those bounded
                # by two consecutive selected runs on the same source line.
                if selected and selected[-1]["line_id"] == char["line_id"]:
                    gap = page["characters"][selected[-1]["offset"] + 1:char["offset"]]
                    if gap and all(c.get("synthetic_layout_whitespace") for c in gap):
                        selected.extend(gap)
                selected.append(char)
            elif _intersects(box, char["bbox"]) and not char["char"].isspace():
                partial.append(char)
        lines = defaultdict(list)
        fragments = []
        for char in selected:
            lines[char["line_id"]].append(char["char"])
            if fragments and fragments[-1]["end"] == char["offset"]:
                fragments[-1]["text"] += char["char"]
                fragments[-1]["end"] += 1
            else:
                fragments.append({"start": char["offset"], "end": char["offset"] + 1,
                                  "line_id": char["line_id"], "text": char["char"]})
        raw = "\n".join("".join(x) for x in lines.values())
        diagnostics = []
        if not raw.strip():
            diagnostics.append("empty_native_text")
        if partial:
            diagnostics.append("cut_character_boundary")
        if len(fragments) > len(lines):
            diagnostics.append("disjoint_fragments_in_source_line")
        result = {"cell_id": cell["cell_id"], "physical_page": page["physical_page"], "bbox": box,
                  "raw_text": raw, "fragments": fragments, "characters": selected,
                  "partially_intersected_characters": partial, "overlaps_with": [], "diagnostics": diagnostics}
        if "expected_raw" in cell:
            if not isinstance(cell["expected_raw"], str):
                raise ValueError("expected_raw must be a string")
            result["expected_raw"] = cell["expected_raw"]
            result["expected_raw_equal"] = raw == cell["expected_raw"]
            strip_space = lambda value: "".join(c for c in value if not c.isspace())
            result["expected_raw_difference"] = (
                "equal" if result["expected_raw_equal"] else
                "whitespace_only" if strip_space(raw) == strip_space(cell["expected_raw"]) else "characters")
            if not result["expected_raw_equal"]:
                diagnostics.append("expected_raw_mismatch")
        results.append(result)
    for i, a in enumerate(results):
        for b in results[i + 1:]:
            if a["physical_page"] == b["physical_page"] and _intersects(a["bbox"], b["bbox"]):
                a["overlaps_with"].append(b["cell_id"])
                b["overlaps_with"].append(a["cell_id"])
    for result in results:
        if result["overlaps_with"]:
            result["diagnostics"].append("overlapping_cell_boxes")
    return {"tool_status": "trial_candidate", "source": source.identity, "coordinate_system": COORDINATES,
            "parser": source.parser_identity(), "text_identity": source.text_identity,
            "parser_diagnostics": source.document.diagnostics,
            "text_assembly": "Fully contained glyphs in layout order with intervening inferred spaces and line breaks. Partial glyphs excluded and reported; fragments preserve exact original offsets.",
            "cells": deepcopy(results), "financial_interpretation": "not_performed", "ocr": "not_performed"}


def validate_render_plan(source: PDFSnapshot, plan):
    """Validate explicit geometry only; context roles are caller assertions."""
    if not isinstance(plan, dict) or plan.get("source_sha256") != source.identity["sha256"]:
        raise ValueError("render plan.source_sha256 must match the actual PDF byte snapshot")
    if not isinstance(plan.get("issue_id"), str) or not plan["issue_id"].strip():
        raise ValueError("render plan requires a nonempty issue_id")
    source.check_text_identity(plan)
    number = plan.get("physical_page")
    indexed = source._page(number)
    crop = _rectangle(plan.get("crop", indexed["bounds"]), indexed["bounds"], "crop")
    scale = plan.get("scale", 2)
    if not _finite(scale) or not 0 < scale <= 8:
        raise ValueError("scale must be finite and greater than 0, at most 8")
    if not isinstance(plan.get("marks"), list) or not plan["marks"]:
        raise ValueError("render plan requires explicit marks")
    marks = []
    for mark in plan["marks"]:
        if not isinstance(mark, dict) or not isinstance(mark.get("role"), str) or not mark["role"].strip():
            raise ValueError("Each mark requires an explicit role")
        marks.append({"role": mark["role"], "bbox": _rectangle(mark.get("bbox"), crop, "mark bbox")})
    context = plan.get("context", [])
    if not isinstance(context, list):
        raise ValueError("context must be a list of explicit role/bbox regions")
    checked_context = []
    for region in context:
        if not isinstance(region, dict) or not isinstance(region.get("role"), str) or not region["role"].strip():
            raise ValueError("Each context region requires an explicit role")
        checked_context.append({"role": region["role"], "bbox": _rectangle(region.get("bbox"), crop, "context bbox")})
    return {**plan, "crop": crop, "scale": scale, "marks": marks, "context": checked_context}


def prepare_render_plan(source: PDFSnapshot, regions, padding=6):
    """Suggest a crop around caller-selected marks and unmarked context."""
    if not isinstance(regions, dict) or "crop" in regions:
        raise ValueError("Supply explicit regions without crop; existing crops are never silently widened")
    if not _finite(padding) or padding < 0:
        raise ValueError("padding must be finite and nonnegative")
    bounds = source._page(regions.get("physical_page"))["bounds"]
    plan = validate_render_plan(source, {**regions, "crop": bounds})
    box = _union([r["bbox"] for r in plan["marks"] + plan["context"]])
    plan["crop"] = [max(bounds[0], box[0]-padding), max(bounds[1], box[1]-padding),
                    min(bounds[2], box[2]+padding), min(bounds[3], box[3]+padding)]
    plan["text_identity"] = source.text_identity
    plan["parser_diagnostics"] = source.document.diagnostics
    return validate_render_plan(source, plan)


def compare_text_modes(source: PDFSnapshot, pages=None):
    selected = source.index(pages)["pages"]
    rows = []
    for page in selected:
        number = page["physical_page"]
        default = source._page(number, text_mode="default")["text"]
        alternate = source._page(number, text_mode="ignore_actualtext")["text"]
        rows.append({"physical_page": number, "default_text": default,
                     "ignore_actualtext_text": alternate, "equal": default == alternate})
    return {"tool_status": "trial_candidate", "source": source.identity,
            "parsers": [source.parser_identity(m) for m in ("default", "ignore_actualtext")],
            "parser_diagnostics": source.document.diagnostics,
            "pages": rows, "interpretation": "Text difference only; no mode is automatically selected or certified"}


def render_evidence(source: PDFSnapshot, plan, output_dir, *, plan_identity=None):
    """Render a fresh full original page and cropped marked image plus manifest."""
    return _render_evidence(source, plan, output_dir, plan_identity=plan_identity)


def _render_evidence(source, plan, output_dir, *, plan_identity=None, originals=None,
                     originals_dir=None, receipt=None):
    plan = validate_render_plan(source, plan)
    number, crop, scale, marks = (plan[k] for k in ("physical_page", "crop", "scale", "marks"))
    indexed = source._page(number)
    rotation = indexed["original_rotation"]
    output = _output(output_dir)
    # Cache lifetime is one batch and one source snapshot. No previous files or
    # visual-review records are consulted. Crop/marks never share this cache.
    key = (number, scale)
    original_image = originals.get(key) if originals is not None else None
    if original_image is None:
        full = pdf_backend.render_image(source.content, number, indexed['bounds'], scale)
    else:
        raw, _ = read_bytes_checked(original_image['path'], original_image['sha256'])
        with Image.open(BytesIO(raw)) as cached:
            full = cached.convert('RGB')
    pixel_box = [math.floor(crop[0] * scale), math.floor(crop[1] * scale),
                 math.ceil(crop[2] * scale), math.ceil(crop[3] * scale)]
    image = full.crop(pixel_box)
    draw = ImageDraw.Draw(image)
    for mark in marks:
        x0, y0, x1, y1 = mark["bbox"]
        pixels = [x0 * scale - pixel_box[0], y0 * scale - pixel_box[1],
                  x1 * scale - pixel_box[0], y1 * scale - pixel_box[1]]
        # Pillow includes the right and bottom pixels. Keep the continuous
        # PDF coordinates in the manifest but paint within the raster.
        box = [min(math.floor(n), size-1) for n,size in zip(pixels, image.size*2)]
        draw.rectangle(box, outline=(220, 0, 0), width=max(1, round(scale)))
        mark["image_bbox"] = pixels
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    # No input file is modified. Directory is new and never reused as a cache.
    output.mkdir(parents=True, exist_ok=False)
    if original_image is None:
        destination = output / "original.png" if originals is None else originals_dir / f"{len(originals):06d}.png"
        full_buffer = BytesIO()
        full.save(full_buffer, format="PNG")
        original = write_bytes_new(destination, full_buffer.getvalue())
        if receipt:
            receipt.saved(original)
        original_image = {**original, "size": [full.width, full.height], "scope": "full unrotated page"}
        if originals is not None:
            originals[key] = original_image
    annotated = write_bytes_new(output / "marked.png", buffer.getvalue())
    if receipt:
        receipt.saved(annotated)
    manifest = {"tool_status": "trial_candidate", "issue_id": plan["issue_id"], "source": source.identity,
                "physical_page": number, "original_rotation": rotation, "coordinate_system": COORDINATES,
                "page_bounds": list(indexed["bounds"]), "crop": crop, "scale": scale,
                "parser_diagnostics": source.document.diagnostics,
                "renderer": pdf_backend.renderer_identity(),
                "original_image": dict(original_image),
                "marked_image": {**annotated, "size": [image.width, image.height], "pixel_origin": [pixel_box[0], pixel_box[1]], "scope": "explicit crop"},
                "marks": marks, "context": plan["context"], "text_identity": source.text_identity,
                "visual_review": "pending"}
    if plan_identity is not None:
        manifest["plan_input"] = plan_identity
    saved = write_json_new(output / "manifest.json", manifest)
    if receipt:
        receipt.saved(saved)
    return manifest


def render_evidence_batch(source: PDFSnapshot, plans, output_dir):
    """Render explicit plans for one PDF, sharing only in-run unmarked pages.

    Output is a new directory containing shared originals, per-item plans and
    manifests, and batch.json. Failed items retain an error and any partial
    files; retries use a new directory. Every successful item remains pending
    visual review. Different sources require separate calls/snapshots.
    """
    if not isinstance(plans, (list, tuple)) or not plans:
        raise ValueError("plans must be a nonempty list or tuple of explicit render plans")
    output = _output(output_dir)
    output.mkdir(parents=True, exist_ok=False)
    originals, items = {}, []
    for index, plan in enumerate(plans):
        item_dir = output / f"item-{index:06d}"
        item = {"index": index, "output_dir": str(item_dir), "status": "failed"}
        items.append(item)
        try:
            checked = validate_render_plan(source, plan)
            plan_identity = write_json_new(output / "plans" / f"{index:06d}.json", checked)
            manifest = _render_evidence(source, checked, item_dir,
                                        plan_identity=plan_identity, originals=originals,
                                        originals_dir=output / "originals")
            item.update(status="generated", issue_id=checked["issue_id"],
                        manifest=str(item_dir / "manifest.json"),
                        original_image=manifest["original_image"],
                        marked_image=manifest["marked_image"], visual_review="pending")
        except (OSError, ValueError, TypeError) as exc:
            item["error"] = f"{type(exc).__name__}: {exc}"
    report = {"tool_status": "trial_candidate", "source": source.identity,
              "text_identity": source.text_identity,
              "renderer": pdf_backend.renderer_identity(),
              "parser_diagnostics": source.document.diagnostics,
              "coordinate_system": COORDINATES, "items": items,
              "generated": sum(i["status"] == "generated" for i in items),
              "failed": sum(i["status"] == "failed" for i in items),
              "original_images_written": len(originals), "visual_review": "pending",
              "reuse_scope": "unmarked original pages within this call and source snapshot only"}
    write_json_new(output / "batch.json", report)
    return report


def _pages(value):
    result = []
    try:
        for part in value.split(","):
            if "-" in part:
                a, b = map(int, part.split("-"))
                if a > b:
                    raise ValueError
                result.extend(range(a, b + 1))
            else:
                result.append(int(part))
    except ValueError:
        raise argparse.ArgumentTypeError("pages must look like 1,3-5") from None
    return result


def _main(argv=None, receipt=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="Optional --receipt PATH saves success/failure details in a new JSON file.")
    commands = parser.add_subparsers(dest="command", required=True)
    option_sets = {}
    for name in ("index", "locate", "cells", "render", "plan", "compare"):
        sub = commands.add_parser(name)
        options = option_sets[name] = {"--help": False, "-h": False}

        def add(*flags, **kwargs):
            action = sub.add_argument(*flags, **kwargs)
            options.update(dict.fromkeys(action.option_strings, kwargs.get("type") is Path))

        add("--input", required=True, type=Path)
        add("--expected-sha256")
        add("--text-mode", choices=("default", "ignore_actualtext"), default="default")
        add("--output", required=True, type=Path, help="New JSON file, or new directory for render")
        if name in ("index", "locate", "compare"):
            add("--pages", type=_pages)
        if name == "locate":
            add("--quote", required=True)
            add("--mode", choices=("exact", "whitespace"), default="exact")
        if name in ("cells", "render", "plan"):
            add("--map" if name == "cells" else "--plan", required=True, type=Path)
        if name == "plan":
            add("--padding", type=float, default=6)
    arguments = list(sys.argv[1:] if argv is None else argv)
    if receipt:
        # Check path declarations independently of errors/help in other arguments.
        # Match abbreviations against the full command option set, as argparse does.
        options = option_sets.get(arguments[0] if arguments else "",
                                  {key: value for group in option_sets.values() for key, value in group.items()})
        for index, token in enumerate(arguments):
            if token == "--":
                break
            flag, equals, value = token.partition("=")
            matches = ([flag] if flag in options else
                       [key for key in options if flag.startswith("--") and key.startswith(flag)])
            if len(matches) == 1 and options[matches[0]]:
                if not equals:
                    value = arguments[index+1] if index+1 < len(arguments) else ""
                if value and (equals or not value.startswith("--")):
                    receipt.protect_paths([value])
    args = parser.parse_args(arguments)
    if receipt:
        receipt.expect_outputs([args.output / n for n in ("original.png", "marked.png", "manifest.json")]
                               if args.command == "render" else [args.output])
    try:
        _output(args.output)
        spec, spec_identity = (None, None)
        if args.command in ("cells", "render", "plan"):
            spec, spec_identity = read_json_checked(args.map if args.command == "cells" else args.plan)
        with PDFSnapshot(args.input, args.expected_sha256, text_mode=args.text_mode) as source:
            if args.command == "render":
                # Keep the actual plan input version in the manifest.
                result = _render_evidence(source, spec, args.output, plan_identity=spec_identity, receipt=receipt)
            elif args.command == "cells":
                result = read_cells(source, spec)
            elif args.command == "plan":
                result = prepare_render_plan(source, spec, args.padding)
            elif args.command == "compare":
                result = compare_text_modes(source, args.pages)
            else:
                index = source.index(args.pages)
                result = index if args.command == "index" else locate_quote(index, args.quote, args.mode)
            if args.command != "render":
                if spec_identity:
                    result["plan_input" if args.command == "plan" else "map_input"] = spec_identity
                saved = write_json_new(args.output, result)
                if receipt:
                    receipt.saved(saved)
        print(json.dumps({"output": str(args.output), "tool_status": "trial_candidate",
                          "status": result.get("status", result.get("visual_review", "generated"))}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, TypeError) as exc:
        print(f"PDF tool failed: {exc}", file=sys.stderr)
        return 2


def main(argv=None):
    from .invocations import run_cli
    return run_cli(_main, argv, code_paths=[__file__, Path(__file__).with_name("artifacts.py"),
                                           Path(__file__).with_name("invocations.py"),
                                           Path(__file__).with_name("pdf_backend.py")])


if __name__ == "__main__":
    raise SystemExit(main())
