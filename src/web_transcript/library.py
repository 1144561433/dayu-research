"""Build a reviewable local library from selected transcripts, then apply that exact preview."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from bs4 import BeautifulSoup
from jsonschema import ValidationError

from schemas.file_transactions import locked, write_bytes
from src.research_tools.media import probe
from . import events, site

ROOT = site.ROOT
CONFIG = site.LIBRARY_CONFIG
OUT = site.LIBRARY
WORK = ROOT / "orch/workpapers/public-events"


def _digest(path):
    if not path.exists():
        return None
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _target(name, *, out=None):
    """Site names are literal relative file paths. Never follow a link into other content."""
    out = out or OUT
    path = out / name
    if (not name or ":" in name or Path(name).is_absolute() or path.resolve() != path
            or not path.is_relative_to(out) or path == out or path.is_symlink()
            or any(c in name for c in "\\?#%")):
        raise ValueError(f"非站内文件名：{name}")
    return path


def _current(*, root=None):
    root = root or ROOT
    config = root / CONFIG.relative_to(ROOT)
    if config.exists():
        cfg = site.load_config(config, project_root=root)
        if cfg["site"]["outDir"] != OUT.relative_to(ROOT).as_posix():
            raise ValueError("本机配置指向其他站点")
        return cfg
    out = root / OUT.relative_to(ROOT)
    if out.exists() and any(out.iterdir()):
        raise ValueError("站点已存在但缺少配置，请先核实原清单")
    return {"schema_version": "1.0.0", "reports": [], "site": {
        "title": "公司活动双语报告库", "outDir": OUT.relative_to(ROOT).as_posix(),
    }}


def _identity(data):
    return data.get("localId", "").rstrip("。").strip()


def _match(reports, previous, path, data):
    if "localId" not in data:
        # Seed a local key on first publication only. The saved key survives revisions.
        prior = next((r for r in reports if r.get("sourceMd") == path), None)
        data["localId"] = (_identity(previous[prior["id"]]) if prior else
                           "local-" + hashlib.sha256(path.encode()).hexdigest()[:20])
    key = _identity(data)
    if not key or not data.get("sourceLabel") or not data.get("material"):
        raise ValueError("须填写稳定的本地文档标识、资料和来源")
    matches = [r for r in reports if r.get("sourceMd") == path or _identity(previous[r["id"]]) == key]
    if len(matches) > 1:
        raise ValueError("同一稿件匹配多篇，须核实原文档标识和路径")
    if matches:
        rep = matches[0]
        old = previous[rep["id"]]
        if _identity(old) != key or old["date"] != data["date"]:
            raise ValueError("稿件路径、标识或活动日期与旧篇冲突")
        if rep.get("sourceMd"):
            if Path(rep["sourceMd"]).parts[:2] != Path(path).parts[:2]:
                raise ValueError("相同文档标识指向不同公司目录")
        elif old.get("sourceUrl") != data["sourceUrl"]:
            raise ValueError("无原稿路径的旧篇与新稿来源不一致")
        # Preserve stable locations, not stale descriptions or overrides.
        return {k: rep[k] for k in ("id", "html", "data", "assetDir") if k in rep}
    if any(d["title"] == data["title"] and d["date"] == data["date"] for d in previous.values()):
        raise ValueError("同日同标题的旧篇标识不同，请先核实身份")
    rid = "report-" + hashlib.sha256(key.encode()).hexdigest()[:20]
    if rid in previous:
        raise ValueError("新 ID 与已有条目冲突")
    return {"id": rid, "html": f"{rid}.html", "data": f"assets/{rid}/data.json"}


def _continuous_copy(source, dest):
    """Rebuild timestamps for single-track AAC-LC timed by contiguous decoded samples."""
    command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
               "-format_whitelist", "mov", "-i"]
    def pcm(path):
        return subprocess.check_output([*command, str(path), "-map", "0:a:0", "-af", "asetpts=N/SR/TB",
                                        "-c:a", "pcm_f32le", "-f", "hash", "-hash", "sha256", "-"],
                                       timeout=300).strip()
    subprocess.run([*command, str(source), "-map", "0:a:0", "-c:a", "copy", "-bsf:a",
                    "setts=ts=STARTPTS+N*1024:duration=1024", "-map_metadata", "-1", "-n", str(dest)],
                   check=True, timeout=300)
    original = pcm(source)
    if not original.startswith(b"SHA256=") or original != pcm(dest):
        raise ValueError("站内音频与原录音的解码内容不一致")


def _recording(src, link, data, rep, continuous_audio):
    audio = (src.parent / link).resolve(strict=True)
    if not audio.is_relative_to(ROOT / "1财报" / src.relative_to(ROOT).parts[1]):
        raise ValueError("音频须位于同一公司目录")
    rep["audio"] = audio.relative_to(ROOT).as_posix()
    data["audioFile"] = site.audio_target(rep).as_posix()
    receipt = probe(audio, expected_sha256=data.get("audioHash"))
    data["audioHash"] = receipt["source"]["sha256"]
    media = receipt["media"]
    fmt = media["format"]
    ext = audio.suffix.lower()[1:]
    if ext not in fmt["format_name"].split(",") or not any(s["codec_type"] == "audio" for s in media["streams"]):
        raise ValueError(f"音频容器与扩展名不符：{audio.name}")
    if continuous_audio:
        streams = media["streams"]
        if (ext != "m4a" or len(streams) != 1 or streams[0].get("codec_name") != "aac"
                or streams[0].get("profile") != "LC"
                or streams[0].get("time_base") != "1/" + streams[0]["sample_rate"]):
            raise ValueError("连续时间轴仅支持以采样为时基的单轨 AAC-LC M4A")
        return  # Check the actual playback timeline after remuxing.
    _check_duration(fmt, data)


def _check_duration(fmt, data):
    if not fmt.get("duration"):
        raise ValueError("无法核实音频播放时长")
    duration = float(fmt["duration"])
    for i, seg in enumerate(data["segments"], 1):
        if seg["startSec"] is None:
            continue
        if seg["startSec"] >= duration or site.seconds(seg["end"]) > math.ceil(duration):
            raise ValueError(f"第 {i} 段超出录音时长 {duration} 秒")


def _read_source(src, reports, previous, inputs, local_id=None, continuous_audio=False):
    src = (ROOT / src).resolve(strict=True)
    if (not src.is_relative_to(ROOT / "1财报") or len(src.relative_to(ROOT).parts) < 3
            or src.suffix.lower() != ".md"):
        raise ValueError("请选择 1财报/<公司>/ 下的对照稿 .md")
    path = src.relative_to(ROOT).as_posix()
    raw = src.read_bytes()
    inputs[path] = hashlib.sha256(raw).hexdigest()
    data, link = site.parse_markdown(raw.decode("utf-8-sig").replace("\r\n", "\n"))
    site.validate_data(data)
    if re.search(r"(?<![\w/])(?:records|orch|1财报|/Users|/home)/", json.dumps(data, ensure_ascii=False)):
        raise ValueError("稿面含内部路径，请改用可读的依据名称")
    if local_id is not None:
        local_id = local_id.rstrip("。").strip()
        if not local_id or local_id not in {_identity(d) for d in previous.values()}:
            raise ValueError("换路径须使用已核实的旧篇标识")
        if "localId" in data and _identity(data) != local_id:
            raise ValueError("稿件与指定的旧篇标识冲突")
        data["localId"] = local_id
    rep = _match(reports, previous, path, data)
    rep["sourceMd"] = path
    if link:
        _recording(src, link, data, rep, continuous_audio)
        inputs[rep["audio"]] = data["audioHash"]
    elif previous.get(rep["id"], {}).get("audioFile"):
        raise ValueError("旧篇有录音，请核实稿件音频链接")
    return rep, data


def _json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def _snapshot(cfg, *, root=None):
    out = (root or ROOT) / OUT.relative_to(ROOT)

    def target(name):
        return _target(name, out=out)

    categories = {}
    before = {"index.html": _digest(target("index.html"))}
    previous = {}
    owners = {}
    for rep in cfg["reports"]:
        data = json.loads(target(rep["data"]).read_bytes())
        site.validate_data(data)
        page = BeautifulSoup(target(rep["html"]).read_bytes(), "html.parser", from_encoding="utf-8")
        if page.body and page.body.get("data-category"):
            categories[rep["html"]] = page.body["data-category"]
        payload = page.select_one("#payload")
        embedded = json.loads(payload.string) if payload else {}
        expected = {**data, **(rep.get("ui") or {})}
        # Legacy pages omitted the sentence-ending punctuation on the same local ID.
        if ("publicEvent" not in rep and isinstance(embedded, dict) and "localId" in expected
                and embedded.get("localId") == expected["localId"].removesuffix("。")):
            embedded["localId"] = expected["localId"]
        if embedded != expected:
            raise ValueError("旧页和数据不一致，请先核对未完成写入 " + rep["id"])
        previous[rep["id"]] = data
        names = [rep["html"], rep["data"]]
        if Path(rep["html"]).parent != Path("."):
            raise ValueError("报告页应与首页同级")
        if data.get("audioFile"):
            names.append(data["audioFile"])
        for name in names:
            if name.casefold() in owners:
                raise ValueError("旧资源路径冲突 " + name)
            owners[name.casefold()] = rep["id"]
            before[name] = _digest(target(name))
            if not before[name]:
                raise ValueError("缺少旧资源 " + name)
        if data.get("audioFile") and before[data["audioFile"]] != data["audioHash"].lower():
            raise ValueError("旧篇录音与摘要不符 " + rep["id"])
    if previous:
        home = BeautifulSoup(target("index.html").read_text(encoding="utf-8"), "html.parser")
        if sorted(a.get("href", "") for a in home.select("a.item")) != sorted(r["html"] for r in cfg["reports"]):
            raise ValueError("首页与配置不一致，请先核对未完成写入")
    return previous, before, owners, categories


def catalog(event_ids=None, *, source="public", root=None):
    """Read a business root using this module's schemas, without staging a site.

    source is public, meetings or all. For all, checks are keyed by source.
    Each local row includes source, category, catalog_sha256, status and candidates.
    Materials and review paths are for the caller, not for browser responses.
    """
    root = Path(root).resolve() if root is not None else ROOT
    checks, entries = events.select(root, event_ids, source=source)

    def source_digest(name):
        path = (root / name).resolve()
        return _digest(path) if path.is_relative_to(root / "1财报") and path.is_file() else None

    with locked(root / CONFIG.relative_to(ROOT)):
        cfg = _current(root=root)
        previous, _, _, _ = _snapshot(cfg, root=root)
        rows = [events.inspect(e, cfg["reports"], previous, source_digest) for e in entries]
    return {"checks": checks, "events": rows}


def build(sources, *, local_id=None, source="public", event_id=None, catalog_sha256=None,
          reading_sha256=None, attachment_sha256=None, continuous_audio=False):
    """Fix the comparison baseline before preparing the candidate. No lock during review."""
    if continuous_audio and not event_id:
        raise ValueError("调整站内播放时间轴须绑定清单活动及原录音")
    if local_id is not None and len(sources) != 1:
        raise ValueError("指定旧篇标识时只接收一份修订稿")
    if source not in events.CATALOGS:
        raise ValueError("构建须指定单份清单")
    if source != "public" or any(x is not None for x in (event_id, catalog_sha256, reading_sha256, attachment_sha256)):
        if not event_id or not catalog_sha256 or bool(reading_sha256) == bool(attachment_sha256) or len(sources) != 1:
            raise ValueError("清单构建须指定一篇稿件、活动 ID、清单及阅读稿或附件 SHA-256")
        checks, (event,) = events.select(ROOT, [event_id], source=source)
        if checks["json_sha256"] != catalog_sha256:
            raise ValueError("清单版本已变化，请核对原选篇")
        text = events.attachment(event, attachment_sha256) if attachment_sha256 else events.reading(event, reading_sha256)
    with locked(CONFIG):
        cfg = _current()
        config_hash = _digest(CONFIG)
        previous, before, owners, categories = _snapshot(cfg)

    inputs, selected = {}, set()
    reports = {r["id"]: r for r in cfg["reports"]}
    if event_id:
        matches = events.candidates(event, reports.values(), previous)
        if matches and "publicEvent" in matches[0]:
            if len(matches) != 1:
                raise ValueError("同一活动已关联多篇，请先核实")
            if local_id is None:
                local_id = _identity(previous[matches[0]["id"]])
    for draft in sources:
        try:
            rep, data = _read_source(draft, reports.values(), previous, inputs, local_id, continuous_audio)
        except ValidationError as exc:
            raise ValueError(f"{draft} {exc.json_path}：{exc.message}") from exc
        except (ValueError, OSError, RuntimeError) as exc:
            raise ValueError(f"{draft}：{exc}") from exc
        rid = rep["id"]
        if rid in selected:
            raise ValueError("重复的文档标识 " + _identity(data))
        old = reports.get(rid, {}).get("publicEvent")
        if old and old["event_id"] != event_id:
            raise ValueError("旧篇已关联活动，请沿用原活动 ID 并核对所属清单")
        if event_id:
            if matches and rid not in {r["id"] for r in matches}:
                raise ValueError("有旧篇候选，请先核实并沿用原标识")
            if not matches and rid in reports:
                raise ValueError("旧篇缺少同场依据，请核实活动及稿件身份")
            events.bind(event, checks, text, rep, data, inputs)
            categories[rep["html"]] = event["category"]
            if continuous_audio and not data.get("audioFile"):
                raise ValueError("缺少录音，不能调整播放时间轴")
        reports[rid] = rep
        selected.add(rid)
        previous[rid] = data
    cfg["reports"] = list(reports.values())
    site.validate_config(cfg, CONFIG)
    return _preview(cfg, previous, selected, before, owners, inputs, config_hash, continuous_audio, categories)


def restyle():
    """Preview the current edition with new templates. Only HTML can be applied."""
    with locked(CONFIG):
        cfg = _current()
        if not cfg["reports"]:
            raise ValueError("没有可更新样式的网页")
        previous, before, owners, categories = _snapshot(cfg)
        config = CONFIG.read_bytes()
    inputs = {}
    bound = {r["publicEvent"]["event_id"]: r["html"] for r in cfg["reports"] if "publicEvent" in r}
    for key, catalog_module in events.CATALOGS.items():
        if not bound or not any((ROOT / path).exists() for path in (catalog_module.CATALOG, catalog_module.VIEW)):
            continue
        checks, rows = events.select(ROOT, source=key)
        inputs.update(events.files(key, checks))
        for row in rows:
            if row["event_id"] in bound:
                categories[bound[row["event_id"]]] = row["category"]
    return _preview(cfg, previous, set(), before, owners, inputs, hashlib.sha256(config).hexdigest(),
                    False, categories, unchanged_config=config)


def _preview(cfg, data_by_id, selected, before, owners, inputs, config_hash, continuous_audio,
             categories, *, unchanged_config=None):
    WORK.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=WORK))
    preview = folder / "site"
    preview.mkdir()
    settings = {**site.SITE_DEFAULTS, **cfg["site"]}
    if any(d.get("language") == "zh" for d in data_by_id.values()):
        if settings["title"] in ("活动双语报告库", "公司活动双语报告库"):
            settings["title"] = "公司活动报告库"
        settings["subtitle"] = cfg["site"].get("subtitle", "按场次阅读原文或双语对照，有录音时可逐段回听。")
        if "facts" not in cfg["site"]:
            settings["facts"] = [settings["facts"][0], {"k": "格式", "v": "双语 / 中文"}]
    elif settings["title"] == "活动双语报告库":
        settings["title"] = "公司活动双语报告库"
    entries, resources, pages = [], [], []

    def stage(name, content, owner):
        target = _target(name)
        if name not in before:
            if target.exists() or name.casefold() in owners:
                raise ValueError("拒绝覆盖未登记资源 " + name)
            before[name] = None
        elif name != "index.html" and owners[name.casefold()] != owner:
            raise ValueError("资源属于其他篇目 " + name)
        path = preview / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, Path):
            shutil.copyfile(content, path)
        else:
            path.write_bytes(content)

    def reuse(name, owner):
        stage(name, _target(name), owner)
        if _digest(preview / name) != before[name]:
            raise ValueError("旧资源在预览期间改变 " + name)

    for rep in cfg["reports"]:
        rid = rep["id"]
        data = data_by_id[rid]
        if rid in selected:
            if data.get("audioFile"):
                source = ROOT / rep["audio"]
                if continuous_audio:
                    copy = folder / "playback.m4a"
                    _continuous_copy(source, copy)
                    receipt = probe(copy)
                    _check_duration(receipt["media"]["format"], data)
                    data["audioHash"] = rep["publicEvent"]["playback_sha256"] = receipt["source"]["sha256"]
                    source = copy
                stage(data["audioFile"], source, rid)
                resources.append(data["audioFile"])
            stage(rep["data"], _json(data), rid)
            resources.append(rep["data"])
        else:
            reuse(rep["data"], rid)
            if data.get("audioFile"):
                reuse(data["audioFile"], rid)
        merged = site.page_data(preview, rep, json.loads((preview / rep["data"]).read_bytes()))
        if rid in selected or unchanged_config is not None:
            page = site.report_page(settings, merged, category=categories.get(rep["html"], ""))
            stage(rep["html"], page.encode(), rid)
            pages.append(rep["html"])
            embedded = BeautifulSoup(page, "html.parser").select_one("#payload")
            if not embedded or json.loads(embedded.string) != merged:
                raise ValueError(f"{rid}：网页与稿件数据不一致")
        else:
            reuse(rep["html"], rid)
        entries.append((merged, rep["html"]))

    home = site.home_page(settings, entries, categories=categories)
    stage("index.html", home.encode(), None)
    (folder / "config.json").write_bytes(unchanged_config if unchanged_config is not None else _json(cfg))
    plan = {"inputs": inputs, "before": before, "configBefore": config_hash,
            "configAfter": _digest(folder / "config.json"),
            "targets": {name: _digest(preview / name) for name in resources + pages + ["index.html"]}}
    encoded = _json(plan)
    path = folder / (hashlib.sha256(encoded).hexdigest() + ".json")
    path.write_bytes(encoded)
    return path


def apply(plan_path, *, resume=False):
    """Preflight every file under the shared lock. Same plan can resume after any write."""
    path = (ROOT / plan_path).resolve(strict=True)
    if path.parent.parent != WORK:
        raise ValueError("请选择 build 返回的预览清单")
    encoded = path.read_bytes()
    if hashlib.sha256(encoded).hexdigest() != path.stem:
        raise ValueError("预览清单已改变")
    plan = json.loads(encoded)
    preview = path.parent / "site"
    with locked(CONFIG):
        targets = plan["targets"]
        pending = set()
        started = False
        for name, before in plan["before"].items():
            target = _target(name)
            after = targets.get(name, before)
            current = _digest(target)
            if current not in (before, after):
                raise ValueError("正式站有并发变化，请重新构建 " + name)
            if name in targets and _digest(preview / name) != after:
                raise ValueError("预览内容已改变 " + name)
            if current != after:
                pending.add(name)
            elif before != after:
                started = True
        config = path.parent / "config.json"
        if _digest(config) != plan["configAfter"]:
            raise ValueError("预览配置已改变")
        current = _digest(CONFIG)
        if current not in (plan["configBefore"], plan["configAfter"]):
            raise ValueError("正式配置有并发变化，请重新构建")
        writes = [(_target(n), preview / n, h) for n, h in targets.items() if n in pending]
        if current != plan["configAfter"]:
            writes.append((CONFIG, config, plan["configAfter"]))
        # A reviewed, hash-bound preview is self-contained. Only an explicit
        # recovery of a demonstrably partial write may finish from that version.
        if not (resume and started and writes):
            for name, expected in plan["inputs"].items():
                src = (ROOT / name).resolve()
                if Path(name) in events.CATALOG_FILES and src == ROOT / name:
                    if _digest(src) != expected:
                        raise ValueError("清单版本已变化，请核对原选篇")
                elif not src.is_relative_to(ROOT / "1财报") or _digest(src) != expected:
                    raise ValueError("稿件或录音已变化 " + name)
        writes.sort(key=lambda entry: entry[0] == OUT / "index.html")
        for target, candidate, expected in writes:
            content = candidate.read_bytes()
            if hashlib.sha256(content).hexdigest() != expected:
                raise ValueError("预览文件发生变化 " + candidate.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            write_bytes(target, content)
    print(f"写入并读回 {len(writes)} 个文件。首页 {OUT / 'index.html'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("catalog", help="只读核对累计清单和已有网页")
    inspect.add_argument("--catalog", choices=[*events.CATALOGS, "all"], default="public")
    inspect.add_argument("--event-id", action="append", help="可重复指定，省略时核对整份清单")
    prepare = actions.add_parser("build")
    prepare.add_argument("--source", type=Path, nargs="+", required=True)
    prepare.add_argument("--local-id", help="单篇换路径时指定已核旧篇的 localId")
    prepare.add_argument("--catalog", choices=events.CATALOGS, default="public")
    prepare.add_argument("--event-id")
    prepare.add_argument("--catalog-sha256")
    prepare.add_argument("--reading-sha256")
    prepare.add_argument("--attachment-sha256", help="仅有附件时指定已核中文原件摘要")
    prepare.add_argument("--continuous-audio", action="store_true",
                         help="仅在原段按连续解码采样定位且容器时间轴失真时，无重编码重封装站内录音")
    actions.add_parser("restyle", help="使用现有站内数据和录音预览全站样式，只更新 HTML")
    install = actions.add_parser("apply")
    install.add_argument("plan", type=Path)
    install.add_argument("--resume", action="store_true", help="按仍获授权的原预览完成已部分写入的版本")
    args = parser.parse_args()
    try:
        if args.action == "catalog":
            print(json.dumps(catalog(args.event_id, source=args.catalog), ensure_ascii=False))
        elif args.action in ("build", "restyle"):
            plan = restyle() if args.action == "restyle" else build(
                args.source, local_id=args.local_id, source=args.catalog, event_id=args.event_id,
                catalog_sha256=args.catalog_sha256, reading_sha256=args.reading_sha256,
                attachment_sha256=args.attachment_sha256, continuous_audio=args.continuous_audio)
            print("预览", plan.parent / "site/index.html")
            print("清单", plan.relative_to(ROOT))
        else:
            apply(args.plan, resume=args.resume)
    except (ValueError, OSError, RuntimeError, ValidationError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
