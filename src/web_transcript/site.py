#!/usr/bin/env python3
"""共享的双语稿解析与静态渲染。正式报告库使用 python -m src.web_transcript.library。
独立站和示例沿用 parse、render、all、demo，见 src/EXAMPLES.md。
"""
from __future__ import annotations

import argparse
import hashlib
import html as htmllib
import json
import re
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urlsplit

import jsonschema
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[2]
TPL_DIR = Path(__file__).resolve().parent / "templates"
THEME = Path(__file__).resolve().parents[1] / "website/static/theme.css"
SCHEMA_DIR = ROOT / "schemas" / "web-transcript" / "v1.0.0"
LOCAL_CONFIG = ROOT / "config/web_transcript.json"
SAMPLE_CONFIG = ROOT / "config/web_transcript.sample.json"

LIBRARY = ROOT / "output/web/public-events"
LIBRARY_CONFIG = ROOT / "config/web_public_events.json"
ARCHIVED_LIBRARY = ROOT / "output/web/dayu-research-site"

SITE_DEFAULTS = {
    "ticker": "投资研究 · Research Library",
    "subtitle": "中英文逐段对照与时间戳索引。",
    "sectionLabel": "报告库 · Reports",
    "sortNote": "按活动日期倒序",
    "backLabel": "报告库",
    "footer": "来源及定位精度见各篇说明",
    "facts": [
        {"k": "报告", "v": "{count} 篇"},
        {"k": "格式", "v": "EN / 中文逐段"},
    ],
}


def _validate(instance, schema_file):
    schema = json.loads((SCHEMA_DIR / schema_file).read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(instance)


def load_config(config_arg, *, standalone=False, project_root=None):
    p = (project_root or ROOT) / config_arg
    cfg = json.loads(p.read_bytes())
    validate_config(cfg, p, standalone=standalone, project_root=project_root)
    return cfg


def validate_config(cfg, p, *, standalone=False, project_root=None):
    _validate(cfg, "site-config.schema.json")
    base = project_root or ROOT
    root = (base / cfg["site"]["outDir"]).resolve()
    inputs = {p.resolve(), LOCAL_CONFIG.resolve(), LIBRARY_CONFIG.resolve()}
    targets = ["index.html", "serve.py"] if standalone else ["index.html"]
    ids = set()
    for report in cfg["reports"]:
        if report["id"] in ids:
            raise ValueError("报告 ID 重复")
        ids.add(report["id"])
        inputs.update((base / report[k]).resolve() for k in ("sourceMd", "audio") if report.get(k))
        targets.extend([report["data"], report["html"]])
        if report.get("audio") and report.get("sourceMd"):
            targets.append(audio_target(report))
    seen = {str(path).casefold() for path in inputs}
    protected = [Path(str(d.resolve()).casefold()) for d in (LIBRARY, ARCHIVED_LIBRARY)]
    for name in targets:
        path = (root / name).resolve()
        key = str(path).casefold()
        if standalone and any(Path(key).is_relative_to(d) for d in protected):
            raise ValueError("正式报告库请使用 python -m src.web_transcript.library build --source 稿件.md")
        if (root not in path.parents or key in seen
                or path.exists() and (not path.is_file() or path.stat().st_nlink > 1)):
            raise ValueError("站点路径越界或冲突 " + str(name))
        seen.add(key)


def _esc(s):
    return htmllib.escape(str(s), quote=True)


def seconds(t):
    parts = t.split(":")
    total = 0
    for x in parts:
        total = total * 60 + int(x)
    return total


def _verify_audio(path, expected):
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != expected.lower():
            raise ValueError("音频与声明的 SHA-256 不符")


def page_data(out_dir, rep, data, pending=None):
    merged = {**data, **(rep.get("ui") or {})}
    validate_data(merged)
    if merged.get("audioFile"):
        audio = ((out_dir / rep["html"]).parent / merged["audioFile"]).resolve()
        if not audio.is_relative_to(out_dir.resolve()):
            raise ValueError("音频路径越出站点目录")
        _verify_audio((pending or {}).get(audio, audio), merged["audioHash"])
    return merged


def _link(line):
    inline = MarkdownIt("commonmark", {"html": False}).parse(line)
    links = []
    for block in inline:
        if block.type != "inline":
            continue
        for i, token in enumerate(block.children):
            if token.type == "link_open":
                links.append((token.attrGet("href"), block.children[i + 1].content))
    if not links or not links[0][1]:
        raise ValueError(f"无效的 Markdown 链接：{line[:50]}")
    return links


AUDIO_EXTENSIONS = {".m4a", ".mp3", ".wav", ".ogg", ".flac", ".webm"}


def _audio_link(url):
    path = Path(unquote(url))
    if not url or any(c in url for c in "?#") or urlsplit(url).scheme or path.is_absolute():
        raise ValueError("音频链接须为相对路径")
    return path


def parse_markdown(text):
    """Parse the transcript dialect. Keep literal speech and the entire heading suffix."""
    preface, *sections = re.split(r"(?m)^##[ \t]+全文[ \t]*$", text)
    if len(sections) != 1:
        raise ValueError("须有唯一的 ## 全文")
    header, *reading = re.split(r"(?m)^##[ \t]+阅读说明[ \t]*$", preface)
    if len(reading) > 1:
        raise ValueError("重复的阅读说明")
    data = {"title": "", "notes": [], "segments": [], "audioFile": ""}
    audio = None
    for line in header.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("# ") and not data["title"]:
            data["title"] = line[2:].strip()
            continue
        key, _, value = re.sub("[:：]", "：", line, count=1).partition("：")
        key, value = key.strip(), value.strip()
        if key == "会议日期" and "date" not in data:
            match = re.fullmatch(r"([0-9-]{10})(（.*?）)?[。]\s*资料[：:]\s*(.+)", value)
            if not match:
                raise ValueError("请按“会议日期：YYYY-MM-DD。资料：…”填写")
            data["date"], note, data["material"] = match.groups()
            data["material"] = data["material"].removesuffix("。")
            if note:
                data["notes"].append("会议日期：" + data["date"] + note)
        elif key == "本地文档标识" and "localId" not in data:
            data["localId"] = value.removesuffix("。")
        elif key == "正文语言" and value == "中文" and "language" not in data:
            data["language"] = "zh"
        elif key == "来源" and "sourceUrl" not in data:
            if data.get("language") == "zh" and value and "[" not in value:
                data["sourceUrl"], data["sourceLabel"] = "", value
                continue
            links = _link(value)
            data["sourceUrl"], data["sourceLabel"] = links[0]
            if not urlsplit(data["sourceUrl"]).hostname:
                raise ValueError("来源须为 HTTP(S) 链接")
            for url, label in links[1:]:
                address = urlsplit(url)
                if not address.scheme and Path(unquote(address.path)).suffix.lower() in AUDIO_EXTENSIONS:
                    if audio is not None:
                        raise ValueError("每篇须明确一个播放音频")
                    audio, data["audioLabel"] = _audio_link(url), label
                else:
                    data["notes"].append(f"{label}：{url}" if address.scheme in {"http", "https"} else label)
        elif key == "音频" and audio is None:
            links = _link(value)
            if len(links) != 1:
                raise ValueError("每篇须明确一个播放音频")
            url, data["audioLabel"] = links[0]
            match = re.search(r"SHA-256[：:]\s*([a-fA-F0-9]{64})[。.]?$", value)
            audio = _audio_link(url)
            if match:
                data["audioHash"] = match[1].lower()
            elif "SHA-256" in value.upper():
                raise ValueError("音频 SHA-256 格式不符")
        elif key in {"会议日期", "本地文档标识", "来源", "音频", "正文语言"} or line.startswith("#"):
            raise ValueError(f"重复或非法的稿首字段：{key}")
        elif key != "原文文件":
            data["notes"].append(line)

    if reading:
        if re.search(r"(?m)^音频\s*[：:]", reading[0]):
            raise ValueError("音频链接须放在阅读说明之前")
        data["notes"].extend(x.strip() for x in re.split(r"\n\s*\n", reading[0]) if x.strip())
    leading, *chunks = re.split(r"(?m)^###(?=[ \t]|$)", sections[0])
    if leading.strip() or not chunks or re.search(r"(?m)^[ \t]*(?:###|#{1,2}(?:\s|$))", "\n".join(chunks)):
        raise ValueError("全文须逐段使用三级时间标题")
    for n, chunk in enumerate(chunks, 1):
        heading, _, content = chunk.partition("\n")
        match = re.fullmatch(r"(?:([\d:]+)-([\d:]+)|未定位)[ \t]+(.+)", heading.strip())
        blocks = re.split(r"\n\s*\n", content.strip())
        # A source-only paragraph followed by an annotation is not a translation pair.
        # Legacy drafts may lack the marker. Leave ambiguous text for source review.
        chinese = data.get("language") == "zh"
        if chinese:
            if not re.search(r"[\u3400-\u9fff]", blocks[0]):
                raise ValueError(f"第 {n} 段请核对中文原文")
        elif (blocks[0].startswith("<!-- 中文原文 -->") or
                (re.search(r"[\u3400-\u9fff]", blocks[0]) and not re.search(r"[a-zA-Z]", blocks[0]))):
            raise ValueError(f"第 {n} 段无法确认英中配对，请核对原段映射并保留已核稿")
        if not match or (not chinese and len(blocks) < 2):
            raise ValueError(f"第 {n} 段标题或中英对照不完整：{heading.strip()}")
        start, end, speaker = match.groups()
        data["segments"].append({
            "start": start, "end": end, "startSec": seconds(start) if start is not None else None,
            "speaker": speaker, "role": "host" if speaker.startswith("主持人") or "（主持人）" in speaker else "guest",
            "en": None if chinese else blocks[0].strip(),
            "cn": content.strip() if chinese else "\n".join(b.strip() for b in blocks[1:]),
        })
    return data, audio


def validate_data(data):
    _validate(data, "report-data.schema.json")
    date.fromisoformat(data["date"])
    if data.get("sourceUrl") and urlsplit(data["sourceUrl"]).scheme not in {"http", "https"}:
        raise ValueError("来源链接协议无效")
    for n, seg in enumerate(data["segments"], 1):
        if seg["start"] is not None and not seconds(seg["start"]) == seg["startSec"] <= seconds(seg["end"]):
            raise ValueError(f"第 {n} 段起止或跳转秒数错误")


def audio_target(rep):
    suffix = Path(rep["audio"]).suffix.lower()
    if suffix not in AUDIO_EXTENSIONS:
        raise ValueError("不支持的音频格式 " + suffix)
    return Path(rep.get("assetDir") or "assets/" + rep["id"]) / ("audio" + suffix)


def parse_report(cfg, rep, *, for_render=False):
    """按约定解析源 Markdown -> data.json，并复制音频到本篇资源目录。"""
    src_rel = rep.get("sourceMd")
    if not src_rel:
        data_path = ROOT / cfg["site"]["outDir"] / rep["data"]
        if not data_path.is_file():
            raise FileNotFoundError("无 sourceMd 且 data.json 不存在: " + str(data_path))
        return json.loads(data_path.read_text(encoding="utf-8"))

    src = ROOT / src_rel
    data, link = parse_markdown(src.read_text(encoding="utf-8"))
    out_dir = ROOT / cfg["site"]["outDir"]
    audio_src = rep.get("audio")
    if link and (not audio_src or (src.parent / link).resolve() != (ROOT / audio_src).resolve()):
        raise ValueError("配置与稿件音频链接不符")
    for key, value in rep.get("meta", {}).items():
        if key in data and data[key] != value:
            raise ValueError("配置与稿件不符 " + key)
        data[key] = value
    audio_rel = audio_target(rep).as_posix() if audio_src else ""
    data["audioFile"] = audio_rel
    if audio_rel:
        asset_dir = (out_dir / audio_rel).parent
        asset_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=asset_dir) as temp:
            copied = Path(temp) / Path(audio_rel).name
            shutil.copy2(ROOT / audio_src, copied)
            if not data.get("audioHash"):
                with copied.open("rb") as handle:
                    data["audioHash"] = hashlib.file_digest(handle, "sha256").hexdigest()
            else:
                _verify_audio(copied, data["audioHash"])
            validate_data(data)
            if for_render:
                page_data(out_dir, rep, data, {(out_dir / audio_rel).resolve(): copied})
            copied.replace(out_dir / audio_rel)
    else:
        validate_data(data)
        if for_render:
            page_data(out_dir, rep, data)
    data_path = out_dir / rep["data"]
    data_path.parent.mkdir(parents=True, exist_ok=True)
    data_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    print("  parse", rep["id"], len(data["segments"]), "段")
    return data


def _display_title(merged):
    # The page and the library already identify the bilingual format.
    title = merged["title"]
    return title.removesuffix("（中英文对照）").strip() or title


def _card_html(merged, filename, category=""):
    year, month, day = merged["date"].split("-")
    playable = merged.get("audioFile") and any(s["startSec"] is not None for s in merged["segments"])
    text = "中文原文" if merged.get("language") == "zh" else "双语文字"
    tags = merged.get("cardTags") or [str(len(merged["segments"])) + " 段",
                                      "可回听" if playable else text]
    tag_html = "".join("<span>" + _esc(t) + "</span>" for t in tags)
    if category:
        tag_html = '<span class="category">' + _esc(category) + '</span>' + tag_html
    description = merged.get("cardDescription") or merged.get("material") or ""
    source = merged.get("cardTicker") or merged.get("sourceLabel") or ""
    if source and (merged.get("cardTicker") or source not in description):
        tag_html += '<span class="source">' + _esc(source) + '</span>'
    f = _esc(filename)
    return """    <a class="item" href="{f}" data-href="{f}" data-category="{category}">
      <time class="datebox" datetime="{date}"><b>{month}.{day}</b><span>{year}</span></time>
      <div class="body">
        <h3>{title}</h3>
        <p>{desc}</p>
        <div class="meta">{tags}</div>
      </div>
      <span class="arrow" aria-hidden="true"></span>
    </a>""".format(f=f, category=_esc(category), date=_esc(merged["date"]),
                   year=_esc(year), month=_esc(month), day=_esc(day),
                   title=_esc(merged.get("cardTitle") or _display_title(merged)),
                   desc=_esc(description), tags=tag_html)


def _fill(template, values):
    text = (TPL_DIR / template).read_text(encoding="utf-8")
    values["THEME"] = THEME.read_text(encoding="utf-8")
    return re.sub(r"__([A-Z_]+)__", lambda m: values[m[1]], text)


def report_page(site, merged, *, category=""):
    return _fill("report.html", {
        "LANGUAGE": "中文原文" if merged.get("language") == "zh" else "中英对照",
        "CONTENTS": "时间轴" if merged.get("audioFile") else "段落目录",
        "CATEGORY": _esc(category),
        "TITLE": _esc(merged["title"]),
        "HEADING": _esc(_display_title(merged)),
        "SITE_TICKER": _esc(site["ticker"]),
        "DATA": json.dumps(merged, ensure_ascii=False).replace("<", r"\u003c"),
        "BACK_LABEL": _esc(site["backLabel"]),
    })


def home_page(site, entries, *, categories=None):
    entries.sort(key=lambda x: x[0].get("date") or "", reverse=True)
    cards = "\n".join(_card_html(d, f, (categories or {}).get(f, "")) for d, f in entries)
    facts = "\n".join(
        '      <div><span class="k">' + _esc(x["k"]) + '</span><span class="v">'
        + _esc(x["v"].replace("{count}", str(len(entries)))) + '</span></div>'
        for x in site["facts"])
    return _fill("index.html", {
        "SITE_TITLE": _esc(site["title"]), "SITE_TICKER": _esc(site["ticker"]),
        "SITE_SUB": _esc(site["subtitle"]), "SITE_FOOTER": _esc(site["footer"]),
        "SECTION_LABEL": _esc(site["sectionLabel"]), "SORT_NOTE": _esc(site["sortNote"]),
        "FACTS": facts, "CARDS": cards,
    })


def render_site(cfg):
    site = {**SITE_DEFAULTS, **cfg["site"]}
    out_dir = ROOT / site["outDir"]
    entries = []
    for rep in cfg["reports"]:
        data = json.loads((out_dir / rep["data"]).read_bytes())
        merged = page_data(out_dir, rep, data)
        page = report_page(site, merged)
        target = out_dir / rep["html"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page, encoding="utf-8")
        entries.append((merged, rep["html"]))
        print(f"  render {rep['html']}: {len(merged['segments'])} 段")
    (out_dir / "index.html").write_text(home_page(site, entries), encoding="utf-8")
    shutil.copyfile(Path(__file__).with_name("serve_range.py"), out_dir / "serve.py")
    return out_dir


def select_config(command, config):
    if command == "demo":
        return SAMPLE_CONFIG
    if config is not None:
        return ROOT / config
    try:
        LOCAL_CONFIG.lstat()
    except FileNotFoundError:
        return SAMPLE_CONFIG
    return LOCAL_CONFIG


def main(argv=None):
    ap = argparse.ArgumentParser(description="电话会中英对照站点模板构建器")
    ap.add_argument("command", nargs="?", default="all",
                    choices=["parse", "render", "all", "demo"])
    ap.add_argument("--config", type=Path, help="站点配置，相对项目根目录。demo 始终使用内置样例")
    args = ap.parse_args(argv)

    path = select_config(args.command, args.config)
    cfg = load_config(path, standalone=True)
    example = path == SAMPLE_CONFIG
    if example:
        print("离线演示，仅使用虚构样例。配置:", path.relative_to(ROOT))
    print("站点:", cfg["site"]["title"], "| 输出:", cfg["site"]["outDir"],
          "| 报告:", len(cfg["reports"]))
    out_dir = ROOT / cfg["site"]["outDir"]
    for rep in cfg["reports"]:
        # Only the bundled example can bootstrap a render from its own Markdown.
        if args.command != "render" or (example and not (out_dir / rep["data"]).exists()):
            parse_report(cfg, rep, for_render=args.command != "parse")
    if args.command != "parse":
        render_site(cfg)
        print("首页:", out_dir / "index.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
