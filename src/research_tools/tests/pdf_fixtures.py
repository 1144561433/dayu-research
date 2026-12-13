"""Synthetic PDFs only; no company disclosures or engine under test used here."""

from io import BytesIO

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)
from reportlab.pdfgen.canvas import Canvas


def make_pdf(
    path,
    pages=None,
    *,
    size=(300, 200),
    rotation=0,
    crop=None,
    media=None,
    content=None,
    properties=None,
    password=None,
    rotations=None,
    draw=None,
):
    stream = BytesIO()
    canvas = Canvas(stream, pagesize=size, invariant=1)
    for lines in pages if pages is not None else [[]]:
        for values in lines:
            x, top, text = values[:3]
            canvas.setFont(values[3] if len(values) > 3 else "Helvetica", 12)
            canvas.drawString(x, size[1] - top, text)
        if draw:
            draw(canvas)
        canvas.showPage()
    canvas.save()
    reader = PdfReader(BytesIO(stream.getvalue()))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    page = writer.pages[0]
    if media:
        page.mediabox = ArrayObject([NumberObject(v) for v in media])
    if crop:
        page.cropbox = ArrayObject([NumberObject(v) for v in crop])
    if rotation:
        page.rotate(rotation)
    if rotations:
        for item, angle in zip(writer.pages, rotations):
            if angle:
                item.rotate(angle)
    if content is not None:
        data = DecodedStreamObject()
        data.set_data(content)
        page[NameObject("/Contents")] = writer._add_object(data)
    if properties:
        page["/Resources"][NameObject("/Properties")] = DictionaryObject(
            {
                NameObject("/" + name): DictionaryObject({NameObject("/ActualText"): TextStringObject(text)})
                for name, text in properties.items()
            }
        )
    if password:
        writer.encrypt(password, algorithm="AES-256")
    writer.write(path)


def actual(text):
    return b"<feff" + text.encode("utf-16-be").hex().encode() + b">"


def show(text, x=30, y=140):
    return f"BT /F1 12 Tf {x} {y} Td ({text}) Tj ET\n".encode()
