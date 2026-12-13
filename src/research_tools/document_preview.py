"""Local Markdown layout diagnostics and selected screenshots, never visual approval."""
from __future__ import annotations

import argparse
from html import escape
import json
import math
import mimetypes
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, Comment
from playwright.sync_api import sync_playwright

from .artifacts import (new_workpaper_directory, read_bytes_checked, sha256_bytes,
                        write_bytes_new, write_json_new)
from .documents import render_markdown_html


CSS = """body{margin:24px;font:16px/1.6 sans-serif;color:#171717}
main{max-width:1160px;margin:auto}img{max-width:100%;height:auto}
table{border-collapse:collapse}td,th{border:1px solid #aaa;padding:6px;vertical-align:top}
pre{background:#f4f4f4;padding:12px}blockquote{border-left:3px solid #bbb;padding-left:16px}
"""


def markdown_sections(text):
    """Split on rendered top-level h2 only; retain code fences and nested HTML."""
    soup = BeautifulSoup(render_markdown_html(text), "html.parser")
    styles = "".join(str(node) for node in soup.find_all("style"))
    removed = []
    for node in list(soup.select("script,iframe,object,embed,base,link,meta")):
        removed.append(node.name)
        node.decompose()
    for node in soup.find_all("style"):
        node.decompose()
    sections, nodes = [], []
    for node in list(soup.contents):
        if isinstance(node, Comment):
            continue
        if getattr(node, "name", None) == "h2" and any(str(part).strip() for part in nodes):
            sections.append("".join(map(str, nodes)))
            nodes = []
        nodes.append(escape(str(node), quote=False) if isinstance(node, str) else node)
    if any(str(part).strip() for part in nodes):
        sections.append("".join(map(str, nodes)))
    return sections or [""], styles, removed


def _prepare_images(fragment, directory, snapshots=None):
    if snapshots is None:
        snapshots = {}
    soup = BeautifulSoup(fragment, "html.parser")
    resources, identities, issues = {}, [], []
    # No alternate source is silently selected; require explicit local img src.
    for source in soup.find_all("source"):
        source.decompose()
        issues.append({"code": "picture_source_unsupported"})
    for index, img in enumerate(soup.find_all("img")):
        src = img.get("src", "")
        img["loading"] = "eager"
        if img.has_attr("srcset"):
            del img["srcset"]
            issues.append({"code": "srcset_unsupported", "target": src})
        url = f"http://preview.invalid/images/{index}"
        img["src"] = url
        try:
            parsed = urlsplit(src)
            if parsed.scheme or parsed.netloc or not parsed.path or parsed.query or parsed.fragment:
                raise ValueError("Only local image paths without query parameters or fragments are supported")
            path = (directory / unquote(parsed.path)).resolve()
            if path not in snapshots:
                snapshots[path] = read_bytes_checked(path)
            raw, identity = snapshots[path]
            identities.append({"target": src, **identity})
            resources[url] = (raw, mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        except (OSError, ValueError) as error:
            issues.append({"code": "image_unavailable", "target": src, "error": str(error)})
    return str(soup), resources, identities, issues


LAYOUT = """() => {
 const hidden = e => {for(let n=e;n && n.nodeType===1;n=n.parentElement){
   const s=getComputedStyle(n); if(s.display==='none'||['hidden','collapse'].includes(s.visibility)||Number(s.opacity)===0)return true;
 } return !e.getClientRects().length;};
 const inClosedDetails = e => {for(let n=e.parentElement;n;n=n.parentElement){
   if(n.tagName==='DETAILS'&&!n.open){const summary=n.querySelector(':scope > summary');
     if(!summary || !summary.contains(e))return true;}}
   return false;};
 const images=Array.from(document.querySelectorAll('main img')).map((e,index)=>{
   const r=e.getBoundingClientRect();return {index,loaded:e.complete&&e.naturalWidth>0,
    natural_width:e.naturalWidth,natural_height:e.naturalHeight,width:r.width,height:r.height,
    hidden:hidden(e),closed_details:inClosedDetails(e)};});
 const overflow=Array.from(document.querySelectorAll('main table,main pre,main p,main blockquote,main div'))
   .filter(e=>!inClosedDetails(e)&&!hidden(e)&&e.scrollWidth>e.clientWidth+2)
   .map(e=>({tag:e.tagName,width:e.clientWidth,scroll_width:e.scrollWidth,text:e.textContent.slice(0,100)}));
 return {images,overflow,body_width:document.documentElement.scrollWidth,
   viewport_width:innerWidth,page_overflow:document.documentElement.scrollWidth>innerWidth+2,
   height:document.documentElement.scrollHeight,tables:document.querySelectorAll('main table').length,
   headings:Array.from(document.querySelectorAll('main h1,main h2,main h3')).map(e=>e.textContent),
   text_characters:document.querySelector('main').textContent.trim().length};
}"""


def preview_documents(inputs, output_dir, *, width=1280, height=960, details="both",
                      screenshot_sections=(0,), timeout=30, channel=None):
    """Render all top-level sections, screenshot selected sections' first viewport.

    The declared CSS/section preview is a diagnostic environment, not a promise
    of the final client's layout. Remote resources and document scripts are blocked.
    """
    inputs = list(inputs)
    screenshot_sections = set(screenshot_sections)
    if not inputs or type(width) is not int or type(height) is not int or width < 320 or height < 200:
        raise ValueError("Provide Markdown inputs and viewport >= 320 x 200")
    if details not in {"default", "expanded", "both"} or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Invalid details state or timeout")
    if any(type(n) is not int or n < 0 for n in screenshot_sections):
        raise ValueError("Screenshot section indices must be nonnegative integers")
    output = new_workpaper_directory(output_dir)
    report = {"tool": "research_tools.document_preview", "maturity": "trial_candidate",
              "scope": "mechanical_layout_diagnostics_only", "visual_review": "pending",
              "code_sha256": sha256_bytes(Path(__file__).read_bytes()),
              "renderer_sha256": sha256_bytes(Path(__file__).with_name("documents.py").read_bytes()),
              "parameters": {"width": width, "height": height, "details": details,
                  "screenshot_sections": sorted(screenshot_sections), "timeout_seconds": timeout, "channel": channel},
              "css": CSS, "documents": [], "issues": [],
              "limitations": ["All sections are measured; screenshots cover selected sections' first viewport only.",
                  "Top-level h2 sections render separately; CSS depending on siblings outside a section may differ.",
                  "Only local img src resources are served. Scripts, external CSS/fonts/media and network are disabled.",
                  "This preview CSS/browser is not the final client; manual visual and source checks remain pending."]}
    states = ["default", "expanded"] if details == "both" else [details]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**({"channel": channel} if channel else {}))
        try:
            report["browser_version"] = browser.version
            context = browser.new_context(viewport={"width": width, "height": height},
                                          java_script_enabled=False, service_workers="block")
            for doc_index, path in enumerate(inputs):
                document = {"input": str(path), "sections": [], "issues": []}
                report["documents"].append(document)
                try:
                    raw, identity = read_bytes_checked(path)
                    document["identity"] = identity
                    sections, styles, removed = markdown_sections(raw.decode("utf-8"))
                    document["section_count"] = len(sections)
                    document["removed_active_elements"] = removed
                    if removed:
                        document["issues"].append({"code": "unsupported_active_elements", "tags": removed})
                    missing = screenshot_sections - set(range(len(sections)))
                    if missing:
                        document["issues"].append({"code": "screenshot_section_missing", "indices": sorted(missing)})
                    snapshots = {}
                    for section_index, fragment in enumerate(sections):
                        html, resources, images, issues = _prepare_images(fragment, Path(identity["path"]).parent, snapshots)
                        section = {"index": section_index, "image_inputs": images, "issues": issues, "states": []}
                        document["sections"].append(section)
                        page = context.new_page()
                        page.set_default_timeout(timeout * 1000)
                        blocked = set()
                        def route_resource(route):
                            resource = resources.get(route.request.url)
                            if resource is None:
                                blocked.add(route.request.url)
                                route.abort()
                            else:
                                route.fulfill(body=resource[0], content_type=resource[1])
                        page.route("**/*", route_resource)
                        try:
                            csp = "default-src 'none'; img-src http://preview.invalid; style-src 'unsafe-inline'"
                            page.set_content(f'<html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
                                f'content="{csp}"><style>{CSS}</style>{styles}</head><body><main>{html}</main></body></html>',
                                wait_until="load", timeout=timeout * 1000)
                            for state in states:
                                if state == "expanded":
                                    page.evaluate("() => document.querySelectorAll('details').forEach(e=>e.open=true)")
                                page.wait_for_function("() => Array.from(document.images).every(e=>e.complete)", timeout=timeout * 1000)
                                layout = page.evaluate(LAYOUT)
                                result = {"state": state, "layout": layout, "issues": []}
                                section["states"].append(result)
                                if not layout["text_characters"] and not layout["images"]:
                                    result["issues"].append({"code": "empty_rendered_section"})
                                if layout["page_overflow"] or layout["overflow"]:
                                    result["issues"].append({"code": "horizontal_overflow"})
                                for img in layout["images"]:
                                    if not img["loaded"]:
                                        result["issues"].append({"code": "broken_image", "index": img["index"]})
                                    elif not img["closed_details"] and (img["hidden"] or img["width"] <= 0 or img["height"] <= 0):
                                        result["issues"].append({"code": "hidden_or_zero_image", "index": img["index"]})
                                if section_index in screenshot_sections:
                                    screenshot = page.screenshot(full_page=False, animations="disabled", timeout=timeout * 1000)
                                    result["screenshot"] = write_bytes_new(output / f"{doc_index:03d}-{section_index:04d}-{state}.png", screenshot)
                                    result["screenshot_coverage"] = {"top": 0, "height": height, "full_section": layout["height"] <= height}
                            section["blocked_requests"] = sorted(blocked)
                            if blocked:
                                issues.append({"code": "blocked_resource_requests", "urls": sorted(blocked)})
                        except Exception as error:
                            section["issues"].append({"code": "render_error", "error": str(error)})
                        finally:
                            page.close()
                except (OSError, ValueError) as error:
                    document["issues"].append({"code": "document_unreadable", "error": str(error)})
                document["issue_count"] = len(document["issues"]) + sum(len(s["issues"]) +
                    sum(len(v["issues"]) for v in s["states"]) for s in document["sections"])
                write_json_new(output / f"{doc_index:03d}-result.json", document)
            context.close()
        finally:
            browser.close()
    report["issue_count"] = sum(doc["issue_count"] for doc in report["documents"])
    write_json_new(output / "report.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, action="append", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=960)
    parser.add_argument("--details", choices=("default", "expanded", "both"), default="both")
    parser.add_argument("--screenshot-sections", default="0", help="Comma-separated zero-based indices; empty means none")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--channel", help="Installed Playwright browser channel; default bundled Chromium")
    args = parser.parse_args(argv)
    try:
        report = preview_documents(args.input, args.output_dir, width=args.width, height=args.height,
            details=args.details, screenshot_sections=[int(s) for s in args.screenshot_sections.split(",") if s],
            timeout=args.timeout, channel=args.channel)
        print(json.dumps({"report": str(args.output_dir / "report.json"), "documents": len(report["documents"]),
                          "issue_count": report["issue_count"], "visual_review": "pending"}, ensure_ascii=False))
        return 1 if report["issue_count"] else 0
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
