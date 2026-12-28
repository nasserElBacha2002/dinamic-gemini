# DIN-735. RAW lossless ZIP contract

Raspberry Scanner V2 delivers **every physical reading** to Dinamic Gemini inside
`DINAMIC_LOCAL_AISLE_EXPORT` v2. Gemini is the only layer that interprets,
deduplicates, and consolidates productive inventory results.

## Package layout

```
results.csv              # productive / audit CSV rows (cardinality may be < physical events)
manifest.json            # v2 envelope + optional raw_events section
raw_events.jsonl         # optional lossless DIN-734 log (PHYSICAL/TRANSPORT/ENRICHMENT)
photos/<file>            # declared ORIGINAL JPEGs only
```

`raw_events.jsonl` is a byte-for-byte copy of the session `events.jsonl` from
DIN-734. Lines are not rewritten, reordered, or deduplicated.

## Version compatibility

| Producer | `package_version` | `raw_events.jsonl` | Backend |
| --- | --- | --- | --- |
| Mobile / legacy ZIP v2 / CSV 1.1 | 1 or 2 | absent | parsed as before; `raw_event_count=0` |
| Raspberry after DIN-735 | 2 | present when the session has RAW | RAW persisted as evidence |
| Partial photo packages | 2, `status=PARTIAL` | present when RAW exists | photos + RAW both validated |

No simultaneous device upgrade is required. Missing RAW is not an error.

## Manifest `raw_events` (schema_version 1)

Declared only when the JSONL file is included:

- `physical_event_count` — PHYSICAL + TRANSPORT rows
- `raw_record_count` — all JSONL records including ENRICHMENT
- `classification_counts` — counts of enrichment `classification` values only
- `photo_complete_event_count` / `photo_failed_event_count` / `photo_absent_event_count`
- `productive_row_count` — CSV `LOCAL_CODE_SCAN` rows, not assumed equal to physical events
- `checksum_sha256` of the JSONL bytes

Statistics are never invented. Events without enrichment do not contribute a classification.

## Physical events vs productive results

| Concept | Source | Cardinality |
| --- | --- | --- |
| Physical event | one UART reception / TRANSPORT diagnostic | 1 per scan |
| Identified label | recognition on that event | 0..1 |
| Productive CSV row | `results.csv` after local product rules | 0..N, often less than physical |
| Photograph | `photos/` or `missing_photos` | 0..1 per event |
| Import retry | same `export_id` | idempotent; no new physical events |

Ten scans of the same SKU produce ten RAW events. Productive confirm may collapse
them using existing Gemini rules.

## Backend persistence

Migration `0116_din735_package_raw_events.sql` adds:

- `local_inventory_packages.raw_event_count`
- `local_inventory_packages.raw_events_checksum_sha256`
- `local_inventory_package_raw_events` (unique `(inventory_id, export_id, event_id)`)

Rollback: `0116_din735_package_raw_events.down.sql` drops the table and columns.
Existing CSV/package rows are unchanged.

Preview stores RAW evidence even when the CSV has no productive rows.
Confirm still uses `PACKAGE_NO_PRODUCTIVE_ROWS` and does **not** mark a productive
inventory confirmed from RAW-only evidence. Rejected labels never become products
and do not create empty positions (DIN-686 / DIN-690).

## Integrity

The parser rejects:

- checksum / size mismatches
- undeclared ZIP entries and path traversal
- duplicate `event_id` / physical `sequence`
- enrichment that references an unknown event or undeclared photo
- `capture_session_id` that does not match the package envelope
