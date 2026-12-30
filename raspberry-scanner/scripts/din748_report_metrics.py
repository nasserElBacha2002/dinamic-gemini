#!/usr/bin/env python3
"""Build p50/p95/p99 metrics report from diagnostics JSONL samples."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from validation.metrics import (  # noqa: E402
    build_metrics_report,
    write_metrics_csv,
    write_metrics_markdown,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--samples",
        type=Path,
        required=True,
        help="diagnostics_samples.jsonl (or host telemetry capture)",
    )
    parser.add_argument("--failures", type=Path, default=None)
    parser.add_argument("--markdown-out", type=Path, default=None)
    parser.add_argument("--csv-out", type=Path, default=None)
    args = parser.parse_args()

    report = build_metrics_report(args.samples, failures_path=args.failures)
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    if args.markdown_out is not None:
        write_metrics_markdown(report, args.markdown_out)
    if args.csv_out is not None:
        write_metrics_csv(report, args.csv_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())