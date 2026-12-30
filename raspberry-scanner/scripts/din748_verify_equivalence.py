#!/usr/bin/env python3
"""Verify RAW equivalence: frames received vs disk vs ZIP vs optional backend audit."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from validation.equivalence import verify_raw_equivalence  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=Path, required=True, help="frames_received.jsonl")
    parser.add_argument(
        "--raw-root",
        type=Path,
        required=True,
        help="RAW store root containing <capture_session_id>/events.jsonl",
    )
    parser.add_argument("--session-id", type=str, required=True)
    parser.add_argument("--zip", type=Path, default=None, dest="zip_path")
    parser.add_argument("--backend-audit", type=Path, default=None)
    args = parser.parse_args()

    report = verify_raw_equivalence(
        frames_received_path=args.frames,
        raw_session_root=args.raw_root,
        capture_session_id=args.session_id,
        zip_path=args.zip_path,
        backend_audit_path=args.backend_audit,
    )
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())