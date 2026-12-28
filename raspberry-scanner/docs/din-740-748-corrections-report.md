# DIN-740–748 — Corrections round 4 (surgical closure)

| Hallazgo | Estado |
|----------|--------|
| P0-01 Crash-safe RAW recovery | CORREGIDO Y VALIDADO (`test_raw_crash_safe_recovery.py`) |
| P0-02 Parser/index reconciliation | CORREGIDO Y VALIDADO (`test_raw_index_failure_chain.py`, stats typing) |
| P1-01 Append IO budget | CORREGIDO Y VALIDADO (`test_raw_append_io_budget.py`) |
| P1-02 Camera epoch race | CORREGIDO Y VALIDADO (`test_capture_camera_epoch.py`) |
| P1-03 Photo cache/order | IMPLEMENTADO, VALIDACIÓN PARCIAL (Playwright pendiente) |
| P1-04 RAW monitor semantics | CORREGIDO (physical totals unificados) |
| P1-05 Alerts/auth UX | IMPLEMENTADO PARCIAL |
| SQL / Pi / Playwright | BLOQUEADO POR ENTORNO |

Baseline auditado: `a758e018`. Suite: `python3 -m unittest discover -s raspberry-scanner/tests` → **272 OK** (2 skipped).

# DIN-740–748 — Corrections round 3 (final pass)

| Item | State | Evidence |
|------|-------|----------|
| P0-01 RAW stats reconciliation | CORREGIDO Y VALIDADO | `test_raw_stats_recovery.py` (8 tests) |
| P0-02 JSONL tail recovery | CORREGIDO Y VALIDADO | forensic tail + resume/append tests |
| P0-03 E2E circuit | IMPLEMENTADO, VALIDACIÓN PARCIAL | `test_raw_e2e_circuit.py` 200 default / 1000 executed; no SQL Server |
| P1-01 Panel auth | IMPLEMENTADO, VALIDACIÓN PARCIAL | token UI + authFetch/blob downloads; Playwright pending |
| P1-02 Performance | IMPLEMENTADO, VALIDACIÓN PARCIAL | `benchmark_panel_raw.py` 10k/50k dev host |
| P1-03 Photos | IMPLEMENTADO PARCIAL | auth images, doubtful state preserved |
| P1-04 Camera lifecycle | IMPLEMENTADO PARCIAL | epoch guard `test_capture_camera_epoch.py` |
| P1-05 Scanner/diagnostics | Parcial | prior round + ongoing |
| P2 RAW/history/UX | Parcial | paginated RAW window; history upload retry visible |

## Commits

- Baseline audited: `a40c430c`
- Round 3: (see `git log` on branch)

## Tests (local)

```bash
python3 -m unittest discover -s raspberry-scanner/tests -q
# 267 ran, 266 OK, 1 error: test_capture (typing_extensions) unless backend venv deps installed
DINAMIC_E2E_PHYSICAL_COUNT=1000 python3 -m unittest discover -s raspberry-scanner/tests -p test_raw_e2e_circuit.py
```

## Benchmarks (development host, not Pi)

See `review/din-740-748-round3-benchmarks.txt`.

## Pending

- Raspberry Pi + GM65 + Camera v2 field protocol (DIN-748)
- SQL migrations 0116/0117 on isolated SQL Server
- Playwright UI screenshots multi-resolution
- Full backend import persistence E2E with SQL