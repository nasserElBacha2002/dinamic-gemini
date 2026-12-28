# DIN-740–748 — Cierre ronda 6 (tres correcciones finales)

| ID | Tema | Causa raíz | Solución | Tests | Resultado |
|----|------|------------|----------|-------|-----------|
| C01 | Paginación RAW | `_rows_from_backward_lines_locked` invertía el orden (más antiguo primero) y `scan_budget` truncaba líneas | Lista en orden descendente (monitor); paginación por `offset/limit` sin techo artificial de líneas | `test_raw_pagination.py` | OK |
| C02 | Ciclo de vida cámara | Apertura obsoleta podía `close` la cámara de una sesión nueva | Tras abrir: reclamar solo si epoch vigente; cierre tardío solo si no hay `owner` más nuevo | `test_capture_lock_ordering.py`, `test_capture_camera_epoch.py` | OK |
| C03 | Exportación recuperada | `_count_jsonl_records` sobre bytes crudos + forense no idempotente | `build_export_jsonl_bytes` (válidos solamente); manifest `integrity_recovered`; forense por offset+hash | `test_raw_recovered_export.py` | OK |

Baseline ronda 6: `7600b06fb5a3e989cb9d614d27f627439dbb77b1`.

## Validaciones ejecutadas

```bash
python3 -m compileall raspberry-scanner -q
python3 -m unittest discover -s raspberry-scanner/tests -q
# 293 OK (2 skipped)
DINAMIC_E2E_PHYSICAL_COUNT=1000 python3 -m unittest raspberry-scanner.tests.test_raw_e2e_circuit -q
```

## Pendiente externo / físico

- Raspberry Pi 4 + GM65-S + Camera v2 (DIN-748)
- SQL Server 0116/0117, importación real
- Playwright multi-resolución

## Veredicto

**CODE READY — PHYSICAL/EXTERNAL VALIDATION PENDING**

---

Histórico: ronda 5 (`7600b06f`), ronda 4 (`bb2ec389`), ver git.