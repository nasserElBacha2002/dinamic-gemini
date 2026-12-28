# DIN-740–748 — Corrections round 2 (PR #272)

## COR mapping

| ID | Status | Notes |
|----|--------|-------|
| COR-01 | Implemented + unit/UI logic | `scanner_summary`, `acquisition_halted` alerts |
| COR-02 | Implemented + tested | RAW counter from `count_physical_events` + drift alert |
| COR-03 | Implemented + tests | Safe JSONL parse, stats index, concurrent read test |
| COR-04 | Implemented | `json()` finish flow, `finishInFlight` guard |
| COR-05 | Partial | Doubtful association label; verified file for last photo |
| COR-06 | Partial | `historySessionId` reset, `aisleDirty`, session id for modal |
| COR-07 | Implemented + tests | `DINAMIC_PANEL_TOKEN`, API auth middleware |
| COR-08 | Implemented + benchmark script | `stats.json`, tail queries; `scripts/benchmark_panel_raw.py` |
| COR-09 | Partial | Async camera open; `picamera2` mode (Pi deps); rpicam still fallback |
| COR-10–13 | Partial | Diagnostics fixes, theme persistence, export RAW endpoint |
| COR-14 | Not complete | Component test only; full serial→ZIP→backend P0 pending SQL |

## Validation executed

- `python3 -m unittest tests.test_panel_auth tests.test_raw_jsonl_concurrent tests.test_din740_raw_integrity tests.test_panel_api …` OK
- `python3 scripts/benchmark_panel_raw.py --counts 1000` → physical=1000, recent5 ~4ms (dev host)

## Pending

- Playwright UI matrix, physical Pi, SQL 0116/0117, full COR-14 E2E