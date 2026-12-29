# DIN-748 — Plan de validación (Raspberry Scanner V2)

**Estado:** preparación sin presencia física completada en repo.  
**Aptitud de vuelo:** no afirmada — toda evidencia en hardware real queda **pendiente en sitio**.  
**Regla transversal (28/12/2026):** la placa conserva **todas** las lecturas físicas recibidas en crudo (sin deduplicación ni descarte por reconocimiento). Solo Dinamic Gemini consolida. Repetición física ≠ reintento de transporte/importación.

Documentación operativa complementaria:

- Runbook: [`docs/RUNBOOK.md`](docs/RUNBOOK.md)
- Checklist imprimible: [`docs/FIELD-CHECKLIST.md`](docs/FIELD-CHECKLIST.md)
- Operación en campo (resumen): [`docs/DIN-748-operational-validation.md`](docs/DIN-748-operational-validation.md)

## Scripts offline (sin hardware)

Desde `raspberry-scanner/`:

| Script | Propósito |
|--------|-----------|
| `scripts/din748_generate_synthetic_data.py` | Dataset reproducible (semilla): ≥1 000 lecturas con repetición/unknown/rechazo + fotos (~94,9 MB por defecto) |
| `scripts/din748_verify_equivalence.py` | Equivalencia tramas recibidas → RAW en disco → ZIP → parser backend (sin prod) |
| `scripts/din748_report_metrics.py` | p50/p95/p99 de latencia, CPU/RAM/temperatura/disco y fallas (Markdown/CSV) |

Ejemplo rápido:

```bash
cd raspberry-scanner
OUT=/tmp/din748-synth
python3 scripts/din748_generate_synthetic_data.py --output "$OUT"
SESSION=$(python3 -c "import json;print(json.load(open('$OUT/synthetic_manifest.json'))['capture_session_id'])")
python3 scripts/din748_verify_equivalence.py \
  --frames "$OUT/frames_received.jsonl" \
  --raw-root "$OUT/raw_session" \
  --session-id "$SESSION"
python3 scripts/din748_report_metrics.py \
  --samples "$OUT/diagnostics_samples.jsonl" \
  --markdown-out "$OUT/metrics.md" \
  --csv-out "$OUT/metrics.csv"
```

## Umbrales globales y criterios de parada

| Métrica | Umbral de alerta | Parada inmediata (abortar fase) |
|---------|------------------|----------------------------------|
| Pérdida de lecturas PHYSICAL (conteo o payload) | Cualquier discrepancia vs log de tramas | **Sí** — investigar antes de continuar |
| `raw_capture_persistence_failed` / adquisición detenida | 1 evento | **Sí** |
| Temperatura CPU Pi (`vcgencmd` / thermal_zone0) | ≥ 80 °C sostenido 2 min | ≥ 85 °C o throttling confirmado |
| Disco libre en rutas de estado | &lt; 2 GiB | &lt; 512 MiB o escritura RAW fallida |
| RAM disponible | &lt; 200 MiB sostenido | OOM o reinicio del servicio |
| Latencia foto p95 (captura→archivo) | &gt; 8 s | &gt; 15 s en 5 disparos seguidos |
| ZIP export / upload | checksum manifest ≠ bytes en archivo | **Sí** |
| Import backend (entorno de prueba) | `raw_physical_event_count` ≠ placa | **Sí** |

Datos sintéticos conocidos (offline): semilla **748**, 1 000 PHYSICAL + 3 TRANSPORT `BUFFER_OVERFLOW`, mezcla de ITEM/POSITION válidos, repetidos, `REJECT-READ`, unknown, UTF-8 inválido y payload vacío; 70 JPEG sintéticos ≈ 94,9 MB (parametrizable).

## Fases de validación

| Fase | Objetivo | Setup | Evidencia a capturar | Requiere presencia física |
|------|----------|-------|----------------------|---------------------------|
| **0 — Preflight repo** | Scripts y tests offline verdes | VM/CI, sin Pi | Salida de `din748_*`, `test_din748_validation_scripts` | **No** |
| **1 — Banco (Pi quieto)** | Serial + cámara + panel en mesa; repetición 70 fotos / 94,9 MB y ≥1 000 lecturas | Pi 4, GM65-S, Camera v2, tablet en hotspot; dron **inmovilizado** | `frames_received` vía export/log, `events.jsonl`, ZIP, capturas pantalla panel, `diagnostics_samples` | **Sí** |
| **2 — Recorrido largo** | ≥1 h continua, contador RAW estable, fotos asociadas | Misma red; operador caminando pasillo de prueba | Métricas p50/p95/p99, temperatura, CSV/ZIP final | **Sí** |
| **3 — Multipasillo** | Varias sesiones / pasillos sin mezclar contexto | Cambio de pasillo solo con captura detenida | Un ZIP por sesión + verificador equivalencia | **Sí** |
| **4 — Fallas: desconexión** | USB scanner y/o Wi‑Fi | Desenchufar scanner 30 s; modo avión tablet 2 min | TRANSPORT diagnostics + recuperación; RAW sin huecos | **Sí** |
| **5 — Fallas: energía/temperatura** | Estrés térmico controlado | Carga CPU opcional + captura; monitoreo ≥ 80 °C | Log temperatura + parada si umbral rojo | **Sí** |
| **6 — Fallas: Wi‑Fi / ZIP pesado** | Offline prolongado + export grande | Apagar AP upstream; finalizar sesión con ZIP ~95 MB | Tiempo export/upload; checksums | **Sí** |
| **7 — Recuperación** | Reinicio Pi con sesión abierta o terminada | `reboot` durante captura y tras `finish` | Historial + RAW reconciliado post-boot | **Sí** |
| **8 — Vuelo controlado** | Solo tras fases 1–7 OK y asociación temporal validada | DJI Air 3S según protocolo DIN-688 **en sitio** | Video + telemetría + mismo verificador equivalencia | **Sí** (operador + dron) |

### Detalle por fase (criterios de parada locales)

**Fase 1 — Banco**

- Repetir manualmente el mismo código ≥ 20 veces: 20 filas PHYSICAL, `sequence` distintos, mismo payload.
- Ejecutar set sintético equivalente en Pi (importar o reproducir ráfaga scriptada) hasta ≥1 000 lecturas.
- Captura de 70 fotos (~94,9 MB total): verificar manifiesto de fotos y asociación en panel.
- **Parada:** cualquier fallo del verificador de equivalencia o alerta crítica de almacenamiento.

**Fase 2 — Recorrido largo**

- Duración mínima 60 min o 3 000 lecturas (el mayor).
- Muestrear diagnóstico cada 30 s (`diagnostics_samples.jsonl` o export manual API).
- **Parada:** drift &gt; 0 entre lecturas UART contadas y `count_physical_events`.

**Fases 4–7 — Fallas**

- Desconexión scanner: debe existir fila `TRANSPORT` `BUFFER_OVERFLOW` o equivalente; **no** sustituye PHYSICAL perdido.
- Wi‑Fi caído: persistencia local continúa; subida diferida al recuperar red.
- Reinicio: sesión recuperable en Historial; conteo RAW post-reboot ≥ pre-reboot (misma sesión).

**Fase 8 — Vuelo controlado**

- Solo si Nasser/operador aprueba tras preflight.
- No declarar aptitud de vuelo desde este documento ni desde CI.

## Repetición aceptación DIN-688 / ticket

| Prueba | Cantidad | Offline automatizado | En Pi/tablet |
|--------|----------|----------------------|--------------|
| Lecturas PHYSICAL | ≥ 1 000 con repetición/unknown/rechazo | `din748_generate_synthetic_data.py` + `test_raw_e2e_circuit` | Pendiente |
| Fotos | 70 (~94,9 MB) | Generador sintético | Pendiente |
| Equivalencia RAW ↔ ZIP ↔ backend parser | 100 % bytes/count | `din748_verify_equivalence.py` + tests | Pendiente con ZIP real |
| Métricas p50/p95/p99 | Latencia + host | `din748_report_metrics.py` | Pendiente muestras reales |

## Verificación automatizada en repo (sin hardware)

```bash
cd raspberry-scanner
python3 -m compileall -q .
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_din748_validation_scripts -v
```

Suite completa del monorepo: ver `scripts/quality_gate.sh` / CI (ejecutar antes de merge).

## Pendiente explícito en sitio

- Raspberry Pi 4, GM65-S, Camera Module v2, tablet, red hotspot real.
- Operador en almacén para fases 1–8 y captura de evidencia.
- SQL Server con migraciones 0116/0117 para auditoría backend **en entorno de prueba** (no producción).
- Vuelo DJI: protocolo aparte; resultado **no** cubierto por este PR.