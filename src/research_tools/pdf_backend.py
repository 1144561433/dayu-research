"""PDF parsing/geometry adapter. Never repairs or rewrites source bytes.

ActualText replacements have a span envelope, not invented glyph positions.
pdfminer layout runs with Rotate=0 on a copy; all public boxes are relative to
intersection(CropBox, MediaBox), with a top-left origin in 72/inch points.
"""

from __future__ import annotations

from contextlib import closing
from copy import copy
from io import BytesIO
from importlib.metadata import version
import math

import pdfplumber
from pdfplumber.page import Page, PDFPageAggregatorWithMarkedContent
from pdfminer.pdfdocument import PDFPasswordIncorrect, PDFEncryptionError, PDFXRefFallback
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfminer.pdftypes import resolve1, dict_value
from pdfminer.psparser import PSLiteral
from pdfminer.utils import decode_text
import pypdfium2 as pdfium


ADAPTER_VERSION = 2
PLUMBER_VERSION = version("pdfplumber")
MINER_VERSION = version("pdfminer.six")
PDFIUM_BINDING_VERSION = version("pypdfium2")


def parser_identity(mode="default"):
    if mode not in ("default", "ignore_actualtext"):
        raise ValueError("Unknown text mode")
    return {
        "name": "pdfplumber",
        "version": PLUMBER_VERSION,
        "dependencies": {"pdfminer.six": MINER_VERSION},
        "adapter_version": ADAPTER_VERSION,
        "text_mode": mode,
        "layout": "textmap; layout=false; x/y_tolerance=3; keep_blank_chars=true; expand_ligatures=false",
        "actualtext_geometry": "span envelope",
        "coordinates": "unrotated cropbox top-left",
    }


def renderer_identity():
    return {
        "name": "PDFium",
        "version": str(pdfium.PDFIUM_INFO),
        "pypdfium2": PDFIUM_BINDING_VERSION,
        "adapter_version": ADAPTER_VERSION,
    }


class _Interpreter(PDFPageInterpreter):
    def do_BDC(self, tag, props):
        if isinstance(props, PSLiteral):
            properties = dict_value(self.resources.get("Properties", {}))
            if props.name not in properties:
                raise ValueError(f"Unresolved marked-content property: {props.name}")
            props = resolve1(properties[props.name])
        super().do_BDC(tag, resolve1(props))


class _ActualTextAggregator(PDFPageAggregatorWithMarkedContent):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tags = []

    def begin_tag(self, tag, props=None):
        text = None
        if isinstance(props, dict) and "ActualText" in props:
            raw = resolve1(props["ActualText"])
            if not isinstance(raw, bytes):
                raise ValueError("ActualText must be a PDF text string")
            try:
                if raw.startswith(b"\xfe\xff"):
                    text = raw[2:].decode("utf-16-be")
                elif raw.startswith(b"\xef\xbb\xbf"):
                    text = raw.decode("utf-8-sig")
                else:
                    text = decode_text(raw)
            except UnicodeDecodeError as exc:
                raise ValueError("Invalid ActualText Unicode encoding") from exc
        self.tags.append(
            {"text": text, "chars": [], "previous_tag": self.cur_tag, "previous_mcid": self.cur_mcid}
        )
        super().begin_tag(tag, props)

    def render_char(self, *args, **kwargs):
        adv = super().render_char(*args, **kwargs)
        for scope in self.tags:
            if scope["text"] is not None:
                scope["chars"].append(self.cur_item._objs[-1])
                break
        return adv

    def end_tag(self):
        if not self.tags:
            raise ValueError("Unbalanced marked-content end tag")
        scope = self.tags.pop()
        # An enclosing replacement describes the entire enclosed content.
        if scope["text"] is not None and not any(t["text"] is not None for t in self.tags):
            chars, text = scope["chars"], scope["text"]
            if text and not chars:
                raise ValueError("ActualText has no text glyph geometry; explicit review required")
            if chars:
                box = (
                    min(c.x0 for c in chars),
                    min(c.y0 for c in chars),
                    max(c.x1 for c in chars),
                    max(c.y1 for c in chars),
                )
                for char in chars:
                    char._text = ""
                chars[0]._text = text
                chars[0].set_bbox(box)
                chars[0]._actualtext_span = True
        super().end_tag()
        self.cur_tag = scope["previous_tag"]
        self.cur_mcid = scope["previous_mcid"]

    def end_page(self, page):
        if self.tags:
            raise ValueError("Unclosed marked-content sequence")
        super().end_page(page)


class _Page(Page):
    def __init__(self, *args, mode="default", **kwargs):
        self.mode = mode
        super().__init__(*args, **kwargs)

    @property
    def layout(self):
        if hasattr(self, "_layout"):
            return self._layout
        if self.mode == "ignore_actualtext":
            return super().layout
        device = _ActualTextAggregator(self.pdf.rsrcmgr, pageno=self.page_number, laparams=self.pdf.laparams)
        _Interpreter(self.pdf.rsrcmgr, device).process_page(self.page_obj)
        self._layout = device.get_result()
        return self._layout

    def process_object(self, obj):
        item = super().process_object(obj)
        if getattr(obj, "_actualtext_span", False):
            item["geometry"] = "actualtext_span"
        return item


class PDFDocument:
    def __init__(self, content):
        self.stream = BytesIO(content)
        self.pdf = None
        self.missing_eof = not content.rstrip().endswith(b"%%EOF")
        try:
            self.pdf = pdfplumber.open(self.stream)
            # Be conservative even when permissions allow extraction without a password.
            if self.pdf.doc.encryption:
                raise PDFPasswordIncorrect
            self.pages = [p.page_obj for p in self.pdf.pages]
            if not self.pages:
                raise ValueError("PDF is empty")
        except Exception as exc:
            # pdfplumber wraps pdfminer errors. Closing a partially opened PDF
            # would enumerate its broken page tree again, masking the cause.
            self.stream.close()
            if isinstance(exc, (PDFPasswordIncorrect, PDFEncryptionError)) or isinstance(
                exc.__context__, (PDFPasswordIncorrect, PDFEncryptionError)
            ):
                raise ValueError("Password-protected PDF requires an explicit separate workflow") from exc
            raise ValueError(
                f"PDF parse failed (invalid, truncated or damaged): {type(exc).__name__}: {exc}"
            ) from exc

    def __len__(self):
        return len(self.pages)

    def close(self):
        try:
            self.pdf.close()
        finally:
            self.stream.close()

    @property
    def diagnostics(self):
        fallback = any(isinstance(xref, PDFXRefFallback) for xref in self.pdf.doc.xrefs)
        return {
            "xref_reconstructed": fallback,
            "missing_eof": self.missing_eof,
            "detection": "pdfminer.six PDFXRefFallback and terminal %%EOF check",
            "source_rewritten": False,
            "repair_tool_used": False,
            "limits": "Parser recovery signal only; does not certify source integrity or completeness",
        }

    def page(self, number, mode="default"):
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= len(self):
            raise ValueError(f"Physical page must be an integer from 1 to {len(self)}")
        source = self.pages[number - 1]
        rotation = source.rotate % 360
        if rotation not in (0, 90, 180, 270):
            raise ValueError("PDF rotation must be a multiple of 90 degrees")
        if resolve1(source.attrs.get("UserUnit", 1)) != 1:
            raise ValueError("PDF UserUnit other than 1 requires a separate coordinate workflow")
        normalized = copy(source)
        normalized.attrs = {**source.attrs, "Rotate": 0}
        normalized.rotate = 0
        page = _Page(self.pdf, normalized, number, mode=mode)
        # PDFium uses the intersection of these boxes; text must do the same.
        m, c = page.mediabox, page.cropbox
        box = (max(m[0], c[0]), max(m[1], c[1]), min(m[2], c[2]), min(m[3], c[3]))
        if not all(math.isfinite(v) for v in box) or box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("PDF has invalid or disjoint MediaBox/CropBox")
        page.canonical_box = box
        page.original_rotation = rotation
        return page

    def textmap(self, number, mode):
        page = self.page(number, mode)
        try:
            box = page.canonical_box
            # Do not truncate partially intersecting glyphs: retain their real bbox.
            chars = [
                c
                for c in page.chars
                if c["text"]
                and c["x1"] > box[0]
                and c["x0"] < box[2]
                and c["bottom"] > box[1]
                and c["top"] < box[3]
            ]
            tuples = (
                pdfplumber.utils.chars_to_textmap(
                    chars,
                    layout=False,
                    x_tolerance=3,
                    y_tolerance=3,
                    keep_blank_chars=True,
                    expand_ligatures=False,
                ).tuples
                if chars
                else []
            )
            return box, page.original_rotation, tuples
        except Exception as exc:
            raise ValueError(f"PDF page {number} parse failed: {type(exc).__name__}: {exc}") from exc
        finally:
            # PDFSnapshot retains the public index. Release the much larger
            # layout tree before the next page, including during format checks.
            page.close()


def render_image(content, number, bounds, scale):
    try:
        with pdfium.PdfDocument(content) as document:
            with closing(document[number - 1]) as page:
                page.set_rotation(0)
                width, height = page.get_size()
                if not (
                    math.isclose(width, bounds[2], abs_tol=0.01)
                    and math.isclose(height, bounds[3], abs_tol=0.01)
                ):
                    raise ValueError("PDF parser/renderer page bounds disagree; explicit review required")
                with closing(page.render(scale=scale)) as bitmap:
                    return bitmap.to_pil().convert("RGB")
    except Exception as exc:
        raise ValueError(f"PDF render failed: {type(exc).__name__}: {exc}") from exc
