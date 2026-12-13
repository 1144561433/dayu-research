"""Offline checks shared by contributors and GitHub Actions."""

import argparse
from pathlib import Path
import subprocess
import sys

from jsonschema import Draft202012Validator


from .research_tools.artifacts import strict_json_loads

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    print("+ python", *args, flush=True)
    subprocess.run([sys.executable, *args], cwd=ROOT, check=True)


def check_schemas():
    schemas = ROOT / "schemas"
    paths = sorted(schemas.rglob("*schema.json"))
    if not paths:
        raise RuntimeError("No JSON schemas found")
    for path in paths:
        print("Checking", path.relative_to(ROOT), flush=True)
        Draft202012Validator.check_schema(strict_json_loads(path.read_bytes()))

    run("schemas/watchlist/v0.1.0/validate.py", "config/watchlist.sample.json")
    # Versioned directories are not Python packages and reuse test module names.
    for directory in sorted({path.parent for path in schemas.rglob("test_*.py")}):
        run("-m", "unittest", "discover", "-s", str(directory.relative_to(ROOT)))


def check_core():
    run("-m", "unittest", "discover", "-s", "src/tests")
    run("-m", "unittest", *(
        f"src.research_tools.tests.test_{name}" for name in (
            "artifacts", "capture", "cli_walkthrough", "company_registry", "extraction_primitives",
            "html_evidence", "pdf", "pdf_backend_contract", "pdf_regressions",
            "review_pack", "source_index", "valuation_result", "xbrl",
        )
    ))
    run("-m", "unittest", "discover", "-s", "src/finance_display/tests", "-t", ".")
    run("-m", "unittest", "discover", "-s", "src/website/tests", "-t", ".")
    for directory in ("tasks/financial_reports", "tasks/watchlist_news", "tasks/scheduler",
                      "tasks/patrol", "notifications", "web_transcript"):
        run("-m", "unittest", "discover", "-s", f"src/{directory}/tests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("schemas", "core"))
    args = parser.parse_args()
    if args.suite == "schemas":
        check_schemas()
    else:
        check_core()
