"""Match verified activity and shareholder meeting catalogs to local reports."""
from pathlib import Path
import re

from src.tasks.financial_reports import meeting_catalog
from src.tasks.ir_public_events import catalog as public_catalog
from src.tasks.material_catalog import digest

CATALOGS = {"public": public_catalog, "meetings": meeting_catalog}
CATALOG_FILES = {path for c in CATALOGS.values() for path in (c.CATALOG, c.VIEW)}


def files(source, checks):
    catalog = CATALOGS[source]
    return {catalog.CATALOG.as_posix(): checks["json_sha256"],
            catalog.VIEW.as_posix(): checks["markdown_sha256"]}


def select(root, event_ids=None, *, source="public"):
    """Keep each edition's own hashes. An event ID survives a transfer."""
    if source != "all" and source not in CATALOGS:
        raise ValueError(f"未知清单 {source}")
    checks, entries = {}, {}
    sources = CATALOGS if source == "all" else (source,)
    for key in sources:
        data, checks[key] = CATALOGS[key].read_catalog(root)
        for event in data["events"]:
            entries[event["event_id"]] = dict(event, source=key, category=event.get("meeting_kind", "公开活动"),
                                              catalog_sha256=checks[key]["json_sha256"])
    if source == "all":
        # A transfer between the two locked reads can otherwise hide a row.
        for path, sha in files("public", checks["public"]).items():
            if digest(root / path) != sha:
                raise ValueError("跨清单读取期间版本变化，请重新核对")
    if event_ids is None:
        event_ids = entries.keys()
    unknown = set(event_ids) - entries.keys()
    if unknown:
        raise ValueError(f"清单中没有活动 {sorted(unknown)}")
    return (checks if source == "all" else checks[source]), [entries[key] for key in dict.fromkeys(event_ids)]


def reading(event, sha256=None):
    """Only a single preferred edition, sole non-secondary text or explicit selection."""
    texts = [m for m in event["materials"] if m["kind"] == "reading"]
    if not texts:
        raise ValueError("清单无可用阅读稿")
    if sha256 is not None:
        texts = [m for m in texts if m["sha256"] == sha256]
    else:
        texts = [m for m in texts if m["preferred"] or (len(texts) == 1 and m["preferred"] is None)]
    if len(texts) != 1:
        raise ValueError("须核定同场唯一阅读稿版本")
    text = texts[0]
    if not text.get("audio_sha256") and any(m["kind"] == "audio" for m in event["materials"]):
        raise ValueError("阅读稿与录音配对待核")
    return text


def candidates(event, reports, previous):
    """Match bound IDs first. Legacy path, recording and label hints are review-only."""
    bound = [r for r in reports if r.get("publicEvent", {}).get("event_id") == event["event_id"]]
    if bound:
        return bound
    paths = {Path(m["path"]) for m in event["materials"] if m["kind"] != "attachment"}
    audio = {m["sha256"] for m in event["materials"] if m["kind"] == "audio"}
    direct, possible = [], []
    for rep in reports:
        if "publicEvent" in rep:
            continue
        page = previous[rep["id"]]
        src = Path(rep.get("sourceMd", ""))
        if src in paths or Path(rep.get("audio", "")) in paths or page.get("audioHash") in audio:
            direct.append(rep)
        elif page["date"] == event["event_date"]:
            if any(p.parent == src.parent or p.name == page.get("audioLabel") for p in paths):
                direct.append(rep)
                continue
            labels = " ".join(page.get(k, "") for k in ("localId", "title", "audioLabel"))
            names = (event["company"], event["display_name"], event["ticker"])
            if (any(p.parts[:2] == src.parts[:2] for p in paths)
                    or (event["source_url"] and event["source_url"] == page.get("sourceUrl"))
                    or any(key and re.search(r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])", labels, re.I)
                           for key in names)):
                possible.append(rep)
    return direct or possible


def bind(event, checks, text, rep, data, inputs):
    if data["date"] != event["event_date"] or (
            Path(rep["sourceMd"]).parts[:2] != Path(text["path"]).parts[:2]):
        raise ValueError("对照稿与清单公司目录或活动日期不符")
    if (data.get("audioHash") or None) != text.get("audio_sha256"):
        raise ValueError("对照稿录音与清单阅读稿配对不符")
    inputs.update(files(event["source"], checks))
    inputs[text["path"]] = text["sha256"]
    rep["publicEvent"] = dict(event_id=event["event_id"], catalog_sha256=checks["json_sha256"],
                              reading_sha256=text["sha256"], audio_sha256=text.get("audio_sha256"),
                              bilingual_sha256=inputs[rep["sourceMd"]])


def inspect(event, reports, previous, digest):
    """The event ID identifies a page. Only the actual inputs identify its edition."""
    matches = candidates(event, reports, previous)
    result = dict(event, status="待核", candidates=[
        dict(id=r["id"], html=r["html"], localId=previous[r["id"]].get("localId"))
        for r in matches])
    try:
        text = reading(event)
    except ValueError as exc:
        return dict(result, reason=str(exc))
    result.update(reading_sha256=text["sha256"], audio_sha256=text.get("audio_sha256"))
    if not event["event_date"]:
        return dict(result, reason="活动日期待核")
    if not matches:
        return dict(result, status="缺篇")
    if len(matches) != 1 or "publicEvent" not in matches[0]:
        return dict(result, reason="旧篇身份或底本版本待核")
    rep = matches[0]
    old = rep["publicEvent"]
    page = previous[rep["id"]]
    if page["date"] != event["event_date"] or (page.get("audioHash") or None) != old.get("playback_sha256", old["audio_sha256"]):
        return dict(result, reason="旧篇日期或录音与关联不一致")
    if any(old[k] != result[k] for k in ("reading_sha256", "audio_sha256")):
        return dict(result, status="旧版")
    current = digest(rep.get("sourceMd", ""))
    if not current:
        return dict(result, reason="对照稿待核")
    return dict(result, status="同版" if current == old["bilingual_sha256"] else "旧版")
