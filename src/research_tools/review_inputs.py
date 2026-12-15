"""Assemble explicit, in-memory candidates for review_pack in a new workpaper."""
from pathlib import Path

from .artifacts import new_workpaper_directory, write_json_new
from .review_pack import VERSIONS, _manifest


def write_review_inputs(output_dir, *, subject, raw_files, reported_source_ids,
                        adjustments, notes, source_availability):
    """Write a draft and return its manifest path. No discovery or approval.

    raw_files yields (filename, Raw packet) pairs. The caller supplies the
    independently determined reported IDs and the notes reviewed for these
    exact inputs. Supply explicit lists even when empty. Check the resulting
    files with review_pack before using them.
    """
    companion = {"id": subject["id"], "name": subject["name"]}
    manifest = _manifest({"manifest_version": "1", "subject_id": subject["id"],
                          "reported_source_ids": reported_source_ids, "files": []})
    if not all(isinstance(items, list) for items in (adjustments, notes, source_availability)):
        raise ValueError("adjustments, notes and source_availability must be explicit lists")
    output = new_workpaper_directory(output_dir)

    def emit(kind, filename, package, **extra):
        count = len(package["notes" if kind == "reading_notes" else "records"])
        identity = write_json_new(output / filename, package)
        manifest["files"].append(dict(kind=kind, path=filename, record_count=count,
                                      sha256=identity["sha256"], **extra))
        return identity["sha256"]

    hashes = {}
    for name, packet in raw_files:
        if not isinstance(name, str) or Path(name).name != name or not name.endswith(".json"):
            raise ValueError("Raw filename must be a single .json filename")
        if packet["subject"]["id"] != subject["id"]:
            raise ValueError(f"Raw subject mismatch: {name}")
        sid = packet["source"]["id"]
        if sid in hashes:
            raise ValueError(f"Duplicate Raw source: {sid}")
        hashes[sid] = emit("raw", "Raw/" + name, packet, source_id=sid)
    if not hashes:
        raise ValueError("At least one Raw packet is required")
    missing = set(reported_source_ids) - hashes.keys()
    if missing:
        raise ValueError(f"Missing declared Raw sources: {sorted(missing)}")

    coverage = [{"source_id": sid, "content_sha256": hashes[sid]} for sid in reported_source_ids]
    emit("normalize", "Normalize.json", {
        "schema_version": VERSIONS["normalize"][1], "kind": "normalize",
        "subject": companion, "records": adjustments,
    })
    emit("reading_notes", "读取附注.json", {
        "schema_version": VERSIONS["reading_notes"][1], "kind": "reading_notes",
        "subject": companion, "covered_sources": coverage,
        "notes": notes, "source_availability": source_availability,
    })
    path = output / "清单.json"
    write_json_new(path, _manifest(manifest))
    return path
