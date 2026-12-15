"""Match the verified public-event catalog to local reports. No collection or writes."""
from pathlib import Path
import re

from src.tasks.ir_public_events.catalog import CATALOG, VIEW, read_catalog


def select(root, event_ids=None):
    data, checks = read_catalog(root)
    entries = {e["event_id"]: e for e in data["events"]}
    if event_ids is None:
        return checks, list(entries.values())
    unknown = set(event_ids) - entries.keys()
    if unknown:
        raise ValueError(f"清单中没有活动 {sorted(unknown)}")
    return checks, [entries[key] for key in dict.fromkeys(event_ids)]


def reading(event, sha256=None):
    """Only a single preferred edition, sole non-secondary text or explicit selection."""
    texts = [m for m in event["materials"] if m["kind"] == "reading"]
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
    inputs[CATALOG.as_posix()] = checks["json_sha256"]
    inputs[VIEW.as_posix()] = checks["markdown_sha256"]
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
