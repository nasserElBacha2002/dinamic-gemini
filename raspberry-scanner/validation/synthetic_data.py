"""Reproducible synthetic validation datasets for Raspberry Scanner V2 (DIN-748)."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from random import Random
from typing import Any, Iterable

from raw_capture_store import RawCaptureEventStore

DEFAULT_SEED = 748
DEFAULT_PHYSICAL_COUNT = 1000
DEFAULT_PHOTO_COUNT = 70
DEFAULT_PHOTO_TOTAL_BYTES = 94_900_000  # acceptance benchmark (~94,9 MB)
PHOTO_JPEG_MAGIC = b"\xff\xd8\xff\xe0"


@dataclass(frozen=True)
class SyntheticBundleManifest:
    schema_version: int
    seed: int
    capture_session_id: str
    device_id: str
    physical_frame_count: int
    transport_diagnostic_count: int
    photo_count: int
    photo_total_bytes: int
    expected_physical_rows: int
    payload_sha256_chain: str
    photos_manifest_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _payload_b64(payload: bytes) -> str:
    return base64.b64encode(payload).decode("ascii")


def _sha256_chain(payloads: Iterable[bytes]) -> str:
    digest = hashlib.sha256()
    for payload in payloads:
        digest.update(hashlib.sha256(payload).digest())
    return digest.hexdigest()


def _iter_synthetic_payloads(rng: Random, count: int) -> list[bytes]:
    valid_item = b"ITEM|A1B2C3D4E5|SKU|1"
    valid_position = b"POSITION|POS-LABEL|1|L"
    repeat_pool = [valid_item, valid_position, b"REPEAT-CODE-748"]
    payloads: list[bytes] = []
    for index in range(count):
        bucket = index % 20
        if bucket == 0:
            payloads.append(valid_item)
        elif bucket == 1:
            payloads.append(valid_position)
        elif bucket in (2, 3, 4):
            payloads.append(rng.choice(repeat_pool))
        elif bucket == 5:
            payloads.append(b"REJECT-READ")
        elif bucket == 6:
            payloads.append(f"UNKNOWN-{rng.randint(1000, 9999)}".encode("utf-8"))
        elif bucket == 7:
            payloads.append(bytes([0xFF, 0xFE, index % 256]))
        elif bucket == 8:
            payloads.append(b"")
        else:
            payloads.append(f"X-{index}-{rng.randint(0, 9)}".encode("utf-8"))
    return payloads


def _write_frames_log(
    path: Path,
    *,
    physical_payloads: list[bytes],
    transport_rows: list[dict[str, Any]],
) -> None:
    lines: list[str] = []
    scanner_sequence = 0
    for line_index, payload in enumerate(physical_payloads):
        scanner_sequence += 1
        row = {
            "line_index": line_index,
            "entry_kind": "physical",
            "scanner_sequence": scanner_sequence,
            "payload_b64": _payload_b64(payload),
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
        }
        lines.append(json.dumps(row, separators=(",", ":"), sort_keys=True))
    base_index = len(physical_payloads)
    for offset, transport in enumerate(transport_rows):
        lines.append(
            json.dumps(
                {
                    "line_index": base_index + offset,
                    "entry_kind": "transport_diagnostic",
                    **transport,
                },
                separators=(",", ":"),
                sort_keys=True,
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _build_transport_diagnostic_specs(rng: Random) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for index in range(3):
        partial = f"PARTIAL-{index}-{rng.randint(0, 99)}".encode("utf-8")
        specs.append(
            {
                "transport_kind": "BUFFER_OVERFLOW",
                "transport_detail": f"synthetic overflow #{index}",
                "scanner_sequence": 10_000 + index,
                "payload_b64": _payload_b64(partial),
            }
        )
    return specs


def _allocate_photo_sizes(total_bytes: int, photo_count: int) -> list[int]:
    if photo_count <= 0:
        return []
    base = total_bytes // photo_count
    remainder = total_bytes - base * photo_count
    sizes = [base] * photo_count
    for index in range(remainder):
        sizes[index % photo_count] += 1
    return sizes


def _synthetic_jpeg_bytes(*, seed: int, sequence: int, size_bytes: int) -> bytes:
    if size_bytes < 32:
        size_bytes = 32
    header = PHOTO_JPEG_MAGIC + struct.pack(">H", min(size_bytes, 0xFFFF))
    body_seed = hashlib.sha256(f"{seed}:{sequence}".encode("utf-8")).digest()
    chunk = (body_seed * ((size_bytes // len(body_seed)) + 2))[: max(0, size_bytes - len(header) - 2)]
    return header + chunk + b"\xff\xd9"


def generate_synthetic_bundle(
    output_directory: Path,
    *,
    seed: int = DEFAULT_SEED,
    physical_count: int = DEFAULT_PHYSICAL_COUNT,
    photo_count: int = DEFAULT_PHOTO_COUNT,
    photo_total_bytes: int = DEFAULT_PHOTO_TOTAL_BYTES,
    device_id: str = "din748-synthetic-device",
) -> SyntheticBundleManifest:
    """Write a reproducible bundle under ``output_directory``."""
    output_directory.mkdir(parents=True, exist_ok=True)
    rng = Random(seed)
    capture_session_id = f"synthetic-{seed}-{uuid.uuid4().hex[:8]}"
    physical_payloads = _iter_synthetic_payloads(rng, physical_count)
    transport_specs = _build_transport_diagnostic_specs(rng)

    raw_root = output_directory / "raw_session"
    store = RawCaptureEventStore(raw_root, device_id)
    store.begin_session(
        capture_session_id=capture_session_id,
        aisle_code="SYNTH-A1",
        started_at=_utc_now_iso(),
        inventory_id="inv-synthetic",
        aisle_id="aisle-synthetic",
        client_id="client-synthetic",
        supplier_id=None,
    )

    monotonic = 1000.0
    for scanner_sequence, payload in enumerate(physical_payloads, start=1):
        store.append_physical_event(
            scanner_sequence=scanner_sequence,
            payload=payload,
            received_at_utc=_utc_now_iso(),
            received_at_monotonic=monotonic,
            transport_kind="EMPTY_PAYLOAD" if payload == b"" else "LINE",
        )
        monotonic += 0.01

    for spec in transport_specs:
        payload = base64.b64decode(spec["payload_b64"].encode("ascii"))
        store.append_transport_diagnostic(
            scanner_sequence=int(spec["scanner_sequence"]),
            payload=payload,
            received_at_utc=_utc_now_iso(),
            received_at_monotonic=monotonic,
            transport_kind="BUFFER_OVERFLOW",
            transport_detail=str(spec["transport_detail"]),
        )
        monotonic += 0.01

    store.end_session(capture_session_id)

    frames_path = output_directory / "frames_received.jsonl"
    _write_frames_log(frames_path, physical_payloads=physical_payloads, transport_rows=transport_specs)

    photos_dir = output_directory / "photos"
    photos_dir.mkdir(parents=True, exist_ok=True)
    photo_sizes = _allocate_photo_sizes(photo_total_bytes, photo_count)
    photos_manifest: list[dict[str, Any]] = []
    for sequence, size_bytes in enumerate(photo_sizes, start=1):
        capture_photo_id = f"photo-{sequence:04d}"
        file_name = f"{capture_photo_id}.jpg"
        data = _synthetic_jpeg_bytes(seed=seed, sequence=sequence, size_bytes=size_bytes)
        (photos_dir / file_name).write_bytes(data)
        photos_manifest.append(
            {
                "capture_photo_id": capture_photo_id,
                "sequence_number": sequence,
                "file_name": file_name,
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    photos_manifest_bytes = json.dumps(
        photos_manifest, indent=2, sort_keys=True
    ).encode("utf-8")
    (output_directory / "photos_manifest.json").write_bytes(photos_manifest_bytes)

    diagnostics_path = output_directory / "diagnostics_samples.jsonl"
    diag_lines: list[str] = []
    for sample_index in range(120):
        diag_lines.append(
            json.dumps(
                {
                    "sample_index": sample_index,
                    "ts_utc": _utc_now_iso(),
                    "cpu_load_percent": round(20.0 + (sample_index % 40) * 0.9 + rng.random(), 2),
                    "memory_used_bytes": 512_000_000 + sample_index * 1024,
                    "memory_total_bytes": 4_096_000_000,
                    "temperature_celsius": round(48.0 + (sample_index % 15) * 0.3, 1),
                    "disk_free_bytes": 8_000_000_000 - sample_index * 50_000,
                    "latency_ms": max(1.0, 8.0 + rng.gauss(0, 4) + (sample_index % 7)),
                    "component": "synthetic",
                },
                separators=(",", ":"),
                sort_keys=True,
            )
        )
    diagnostics_path.write_text("\n".join(diag_lines) + "\n", encoding="utf-8")

    manifest = SyntheticBundleManifest(
        schema_version=1,
        seed=seed,
        capture_session_id=capture_session_id,
        device_id=device_id,
        physical_frame_count=len(physical_payloads),
        transport_diagnostic_count=len(transport_specs),
        photo_count=photo_count,
        photo_total_bytes=sum(photo_sizes),
        expected_physical_rows=len(physical_payloads),
        payload_sha256_chain=_sha256_chain(physical_payloads),
        photos_manifest_sha256=hashlib.sha256(photos_manifest_bytes).hexdigest(),
    )
    (output_directory / "synthetic_manifest.json").write_text(
        json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest