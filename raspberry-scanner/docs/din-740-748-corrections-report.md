# DIN-740–748 — Corrections round 5 (P0/P1 closure)

| ID | Tema | Causa raíz | Solución | Tests | Resultado |
|----|------|------------|----------|-------|-----------|
| P0-01 | Fragmentos RAW grandes | `_recover_jsonl_tail_locked` / `_complete_prefix_byte_length_locked` limitaban la búsqueda del último `\n` a 256 KiB; si no había salto en la ventana, `prefix_len=0` truncaba todo el archivo | Escaneo hacia atrás por bloques (`_find_last_newline_offset_locked`), sufijo incompleto completo (`_read_incomplete_suffix_locked`), forense atómica antes de truncar | `test_raw_large_tail_recovery.py`, `test_raw_crash_safe_recovery.py` | Ejecutado OK |
| P0-02 | UTF-8/JSON intermedio | Decodificación UTF-8 del archivo o del rango entero devolvía conjunto vacío / delta cero | Parsing JSONL por línea en bytes (`_split_complete_jsonl_lines`, `_parse_jsonl_line_bytes`), conteo de errores + blobs forenses por línea; índice incremental alineado a límites de línea | `test_raw_utf8_corruption_parse.py`, `test_raw_index_failure_chain.py` | Ejecutado OK |
| P1-01 | Inversión de locks cámara | `finish()` cerraba cámara bajo `_lock`; apertura async tomaba `_camera_io_lock` luego `_lock` | Cierre fuera de `_lock`; epoch bajo `_lock` y I/O solo bajo `_camera_io_lock`; cierre obsoleto sin invertir orden | `test_capture_lock_ordering.py`, `test_capture_camera_epoch.py` | Ejecutado OK |
| P1-02 | JSONL entre bloques | Lectura inversa por bloques decodificaba cada chunk por separado | Iterador común `_iter_jsonl_line_bytes_backward_locked` con carry entre bloques | `test_raw_block_boundary_reader.py` | Ejecutado OK |

Baseline auditado (inicio ronda 5): `bb2ec389758d625821d680540255d63196805ea8`.

## Validaciones de software (ejecutadas)

```bash
python3 -m compileall raspberry-scanner -q
python3 -m unittest discover -s raspberry-scanner/tests -q
# 284 ran, OK (2 skipped)
```

## Benchmarks

No re-ejecutados en esta ronda (sin regresión de IO de append en tests de presupuesto existentes). Referencia previa: `review/din-740-748-round3-benchmarks.txt`.

## CI

Consultar GitHub Actions del PR #272 tras push de esta ronda.

## Pendiente externo

- SQL Server: migraciones 0116/0117, importación/persistencia real
- Playwright multi-resolución
- Raspberry Pi 4 + GM65-S + Camera Module v2 (protocolo físico DIN-748)

## Veredicto ronda 5

**CODE READY — PHYSICAL/EXTERNAL VALIDATION PENDING** (sin defectos P0/P1 conocidos en el alcance tras suite local).

---

Histórico: ronda 4 (`bb2ec389`), ronda 3 (`a758e018`), ver secciones anteriores en git.