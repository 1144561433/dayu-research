"""CLI entry point for version-aware valuation result validation."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.research_tools.valuation_result import main


if __name__ == "__main__":
    main()
