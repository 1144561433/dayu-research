"""Physical locations for migrated business records; never rewrite recorded identities.

New callers use records/. These finite legacy prefixes let an immutable receipt
keep its original path and digest while its owner reads/writes the one current file.
There is no fallback read from orch and no copying or business-state inference.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIXES = (
    ("orch/companies", "records/companies"),
    ("orch/agents", "records/agents"),
    ("orch/data/source_manifest", "records/source_manifest"),
    ("orch/data/财报披露计划.json", "records/disclosure/财报披露计划.json"),
    ("orch/workpapers/schedudle/财报到期下载记录.md", "records/disclosure/财报到期下载记录.md"),
    ("orch/workpapers/schedudle", "records/scheduler"),
    ("orch/news", "records/news"),
    ("orch/website/requests", "records/website/requests"),
    ("orch/website/receipts", "records/website/receipts"),
)


def record_path(path, root=None):
    """Resolve only this project's legacy business addresses, without touching bytes."""
    explicit_root = root is not None
    root = Path(ROOT if root is None else root).resolve()
    value = Path(path)
    absolute = value if value.is_absolute() else (root / value if explicit_root else value.absolute())
    # Do not let a lexical legacy prefix change the meaning of a traversal path.
    absolute = absolute.resolve()
    try:
        relative = absolute.relative_to(root)
    except ValueError:
        return absolute
    for old, new in PREFIXES:
        old = Path(old)
        if relative == old or relative.is_relative_to(old):
            return (root / new / relative.relative_to(old)).resolve()
    parts = relative.parts
    if len(parts) >= 3 and parts[:2] == ("output", "review"):
        return (root / "records/reviews" / parts[2] / "交审包" / Path(*parts[3:])).resolve()
    if len(parts) >= 3 and parts[:2] == ("orch", "workpapers") and parts[2].startswith("patrol_"):
        return (root / "records/patrol" / Path(*parts[2:])).resolve()
    return absolute
