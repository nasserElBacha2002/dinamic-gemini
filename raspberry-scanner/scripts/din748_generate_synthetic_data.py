#!/usr/bin/env python3
"""Generate reproducible DIN-748 synthetic validation datasets (no hardware)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from validation.synthetic_data import (  # noqa: E402
    DEFAULT_PHOTO_COUNT,
    DEFAULT_PHOTO_TOTAL_BYTES,
    DEFAULT_PHYSICAL_COUNT,
    DEFAULT_SEED,
    generate_synthetic_bundle,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Directory where the synthetic bundle will be written",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--physical-count", type=int, default=DEFAULT_PHYSICAL_COUNT)
    parser.add_argument("--photo-count", type=int, default=DEFAULT_PHOTO_COUNT)
    parser.add_argument(
        "--photo-total-bytes",
        type=int,
        default=DEFAULT_PHOTO_TOTAL_BYTES,
        help="Target total bytes across all synthetic JPEG files",
    )
    args = parser.parse_args()

    manifest = generate_synthetic_bundle(
        args.output,
        seed=args.seed,
        physical_count=args.physical_count,
        photo_count=args.photo_count,
        photo_total_bytes=args.photo_total_bytes,
    )
    print(json.dumps(manifest.to_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())