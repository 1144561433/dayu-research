"""Render explicit regions of one local HTML snapshot; never choose financial evidence.

Caller supplies unique CSS selectors and expected visible text for the region and
marks, optionally narrowing a mark to unique text within its element.
Page scripts and outbound requests are disabled. Only pending-review
artifacts are emitted, with explicit per-plan failures and blocked resources.
"""
from __future__ import annotations

import argparse
import codecs
from io import BytesIO
import json
from pathlib import Path
import re
import sys

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

from .artifacts import (new_workpaper_directory, read_bytes_checked, read_json_checked,
                        sha256_bytes, write_bytes_new, write_json_new)


def _text(value):
    return " ".join(value.split())


def _plans(plans):
    if not isinstance(plans, list) or not plans:
        raise ValueError("plans must be a nonempty array")
    seen = set()
    for plan in plans:
        if not isinstance(plan, dict) or set(plan) != {"id", "selector", "expected_text", "marks"}:
            raise ValueError("Each plan requires id, selector, expected_text and marks only")
        if (not isinstance(plan["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]+", plan["id"])
                or plan["id"] in seen):
            raise ValueError("Plan IDs must be unique filename-safe labels")
        seen.add(plan["id"])
        if not isinstance(plan["marks"], list) or not plan["marks"]:
            raise ValueError("Each plan requires explicit marks")
        for target in [plan, *plan["marks"]]:
            if not isinstance(target, dict) or any(not isinstance(target.get(k), str) or
                    not target[k].strip() for k in ("selector", "expected_text")):
                raise ValueError("Selectors and expected_text must be explicit nonempty strings")
            if target is not plan:
                if set(target) not in ({"selector", "expected_text"}, {"selector", "expected_text", "text"}):
                    raise ValueError("Marks require selector, expected_text and optional text")
                if "text" in target and (not isinstance(target["text"], str) or not target["text"].strip()):
                    raise ValueError("Mark text must be an explicit nonempty string")
    return plans


def _target(locator, expected):
    if locator.count() != 1:
        raise ValueError("Selector is missing or ambiguous")
    if not locator.is_visible():
        raise ValueError("Selected source element is hidden")
    # innerText includes transparent glyphs. Do not certify their geometry
    # as evidence, including when the hidden text is nested in a visible box.
    if locator.evaluate("""element => {
        const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
        let node;
        while ((node = walker.nextNode())) {
            if (!node.data.trim()) continue;
            const range = document.createRange();
            range.selectNodeContents(node);
            if (!range.getClientRects().length) continue;
            for (let p=node.parentElement; p; p=p.parentElement)
                if (getComputedStyle(p).opacity === '0') return true;
        }
        return false;
    }"""):
        raise ValueError("Transparent source text requires a narrower visible selector")
    visible = locator.inner_text()
    if _text(visible) != _text(expected):
        raise ValueError("Visible source text differs from explicitly expected text")
    return visible


# Map only visible text nodes; require their joined text to match innerText.
# This deliberately rejects layout-generated separators / transformed text
# instead of attempting to reimplement the browser's text layout algorithm.
_TEXT_RECTS = r"""(element, needle) => {
    const normalize = s => s.replace(/\s+/gu, ' ').trim();
    const nodes = [], positions = [];
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    let node, text = '', space = null;
    while ((node = walker.nextNode())) {
        const parent = node.parentElement;
        if (parent.closest('script,style,template') ||
            getComputedStyle(parent).visibility !== 'visible') continue;
        const visible = document.createRange();
        visible.selectNodeContents(node);
        if (![...visible.getClientRects()].some(r => r.width > 0 && r.height > 0)) continue;
        const index = nodes.push(node) - 1;
        for (let offset = 0; offset < node.length; offset++) {
            const point = {index, offset}, char = node.data[offset];
            if (/\s/u.test(char)) {
                if (text && space === null) space = point;
            } else {
                if (space !== null) {
                    text += ' '; positions.push(space); space = null;
                }
                text += char; positions.push(point);
            }
        }
    }
    if (text !== normalize(element.innerText))
        throw Error('Text layout needs narrower mark selectors');
    const wanted = normalize(needle), start = text.indexOf(wanted);
    if (!wanted || start < 0) throw Error('Mark text is missing');
    if (text.indexOf(wanted, start + 1) !== -1) throw Error('Mark text is ambiguous');
    const first = positions[start], last = positions[start + wanted.length - 1];
    const boxes = [];
    // Per-text-node ranges avoid adding enclosing span rectangles that would
    // frame unrelated whitespace or whole multiline elements.
    for (let index = first.index; index <= last.index; index++) {
        const range = document.createRange(), part = nodes[index];
        range.setStart(part, index === first.index ? first.offset : 0);
        range.setEnd(part, index === last.index ? last.offset + 1 : part.length);
        for (const rect of range.getClientRects()) {
            if (rect.width > 0 && rect.height > 0)
                boxes.push({x: rect.x, y: rect.y, width: rect.width, height: rect.height});
        }
    }
    return boxes;
}"""


def _mark_boxes(region, mark, bounds):
    selected = region.locator("css=" + mark["selector"])
    _target(selected, mark["expected_text"])
    boxes = (selected.evaluate(_TEXT_RECTS, mark["text"]) if "text" in mark
             else [selected.bounding_box()])
    if not boxes or any(box is None for box in boxes):
        raise ValueError("Mark has no visible geometry")
    relative = []
    for box in boxes:
        box = {**box, "x": box["x"] - bounds["x"], "y": box["y"] - bounds["y"]}
        if (box["x"] < -0.5 or box["y"] < -0.5 or
                box["x"] + box["width"] > bounds["width"] + 0.5 or
                box["y"] + box["height"] > bounds["height"] + 0.5):
            raise ValueError("Mark lies outside the captured region")
        relative.append(box)
    return relative


def render_evidence(input_path, plans, output_dir, *, expected_sha256=None,
                    width=1280, height=960, scale=1, max_height=12000,
                    encoding=None, channel=None):
    """Share one browser/source load across explicit regions; no cross-run cache."""
    _plans(plans)
    if (type(width) is not int or not 320 <= width <= 4096 or type(height) is not int
            or not 200 <= height <= 4096 or type(scale) not in (int, float) or not 1 <= scale <= 3
            or type(max_height) is not int or not height <= max_height <= 20000):
        raise ValueError("Invalid viewport, scale or maximum region height")
    if encoding is not None:
        encoding = codecs.lookup(encoding).name
    raw, source = read_bytes_checked(input_path, expected_sha256)
    output = new_workpaper_directory(output_dir)
    blocked, results = [], []
    url = "http://source.invalid/document"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, channel=channel)
        try:
            context = browser.new_context(viewport={"width": width, "height": height},
                                          device_scale_factor=scale, java_script_enabled=False,
                                          service_workers="block")

            def route(request):
                if request.request.url == url and request.request.is_navigation_request():
                    request.fulfill(body=raw, content_type="text/html" + (";charset=" + encoding if encoding else ""))
                else:
                    blocked.append(request.request.url)
                    request.abort()

            context.route("**/*", route)
            page = context.new_page()
            page.set_default_timeout(15000)
            page.goto(url, wait_until="load")
            page.evaluate("document.fonts.ready")
            for plan in plans:
                item = {"id": plan["id"], "plan": plan,
                        "plan_sha256": sha256_bytes(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()),
                        "visual_review": "pending", "content_review": "pending"}
                results.append(item)
                try:
                    region = page.locator("css=" + plan["selector"])
                    item["visible_text"] = _target(region, plan["expected_text"])
                    region.scroll_into_view_if_needed()
                    bounds = region.bounding_box()
                    if not bounds or bounds["height"] > max_height or bounds["width"] > width:
                        raise ValueError("Region exceeds explicit capture bounds; supply smaller regions")
                    marks = []
                    for mark in plan["marks"]:
                        boxes = _mark_boxes(region, mark, bounds)
                        marks.append({**mark, **({"rects_relative_to_region": boxes} if "text" in mark
                                                else {"bounds_relative_to_region": boxes[0]})})
                    # Element screenshots own scrolling/cropping. Marks use region-relative
                    # geometry, so deep-page absolute offsets never enter the PNG coordinates.
                    picture = region.screenshot(animations="disabled", type="png")
                    _target(region, plan["expected_text"])
                    after = region.bounding_box()
                    if not after or any(abs(after[k] - bounds[k]) > 0.5 for k in ("width", "height")):
                        raise ValueError("Region layout changed during capture")
                    for mark in marks:
                        current = _mark_boxes(region, mark, after)
                        previous = (mark["rects_relative_to_region"] if "text" in mark
                                    else [mark["bounds_relative_to_region"]])
                        if len(current) != len(previous) or any(
                                abs(a[k] - b[k]) > 0.5 for a, b in zip(current, previous)
                                for k in ("x", "y", "width", "height")):
                            raise ValueError("Mark layout changed during capture")
                    with Image.open(BytesIO(picture)) as image:
                        image = image.convert("RGB")
                        sx, sy = image.width / bounds["width"], image.height / bounds["height"]
                        # Integer pixel edges can add a pixel to a short region
                        # (e.g. a 16px paragraph at y=471.53 becomes 17px).
                        if (abs(image.width - bounds["width"] * scale) > 2 * scale or
                                abs(image.height - bounds["height"] * scale) > 2 * scale):
                            raise ValueError("Screenshot dimensions do not match captured region geometry")
                        draw = ImageDraw.Draw(image)
                        for mark in marks:
                            boxes = (mark["rects_relative_to_region"] if "text" in mark
                                     else [mark["bounds_relative_to_region"]])
                            pixels = [[box["x"] * sx, box["y"] * sy,
                                       (box["x"] + box["width"]) * sx, (box["y"] + box["height"]) * sy]
                                      for box in boxes]
                            for rect in pixels:
                                draw.rectangle(rect, outline="#e00000", width=max(1, round(2 * scale)))
                            mark["pixel_rects" if "text" in mark else "pixel_bounds"] = pixels if "text" in mark else pixels[0]
                        marked = BytesIO()
                        image.save(marked, format="PNG")
                        size = [image.width, image.height]
                    item.update(status="rendered_pending_review", marks=marks, dimensions_pixels=size,
                                original=write_bytes_new(output / (plan["id"] + "-original.png"), picture),
                                annotated=write_bytes_new(output / (plan["id"] + "-marked.png"), marked.getvalue()))
                except Exception as error:
                    item.update(status="failed", error=f"{type(error).__name__}: {error}")
        finally:
            browser.close()
    result = {"schema": "html_evidence.v1", "source": source, "plans": results,
              "render": {"width": width, "height": height, "scale": scale, "max_height": max_height,
                         "encoding": encoding, "channel": channel, "scripts": "disabled",
                         "network": "blocked; explicit source bytes fulfilled locally"},
              "blocked_requests": sorted(set(blocked)),
              "implementation_sha256": sha256_bytes(Path(__file__).read_bytes()),
              "limitations": ["No financial selection, source authority or visual/content approval.",
                              "Expected text uses visible innerText with whitespace collapsed only.",
                              "External resources are blocked; inspect their effect on appearance.",
                              "CSS visibility and geometry do not prove readability, contrast or semantic correctness."]}
    write_json_new(output / "receipt.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--plans", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--encoding")
    parser.add_argument("--channel")
    args = parser.parse_args(argv)
    try:
        plans, _ = read_json_checked(args.plans)
        result = render_evidence(args.input, plans, args.output, expected_sha256=args.expected_sha256,
                                 encoding=args.encoding, channel=args.channel)
        failed = sum(p["status"] == "failed" for p in result["plans"])
        print(json.dumps({"output": str(args.output), "plans": len(result["plans"]), "failed": failed,
                          "blocked_resources": len(result["blocked_requests"]), "visual_review": "pending"}))
        return 1 if failed or result["blocked_requests"] else 0
    except Exception as error:
        print(f"html_evidence: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
