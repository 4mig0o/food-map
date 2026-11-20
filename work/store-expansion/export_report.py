"""Compatibility launcher for the record-level address-expansion report."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from export_store_expansion_report import main

if __name__ == "__main__":
    raise SystemExit(main())
