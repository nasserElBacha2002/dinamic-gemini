# DIN-748 — Operación en campo (Raspberry Scanner V2)

## Equipo objetivo

- DJI Air 3S (dron inmovilizado durante pruebas iniciales)
- Raspberry Pi 4 + Raspberry Pi Camera v2
- Escáner Grow GM65-S
- Tablet o celular en la misma red que la placa
- Backend Dinamic Gemini

## Instalación y actualización

1. Desplegar el código del repositorio en la Pi (`raspberry-scanner/`).
2. Variables mínimas (ver `.env.example` del proyecto o documentación de despliegue existente):
   - `SCANNER_DEVICE`, `SCANNER_BAUD_RATE`
   - `DINAMIC_EXPORT_DIRECTORY`, `DINAMIC_CAPTURE_SESSIONS_DIRECTORY`, `DINAMIC_RAW_CAPTURE_DIRECTORY`, `DINAMIC_PHOTOS_DIRECTORY`
   - `DINAMIC_CAMERA_MODE=rpicam` en hardware real (o `fake` en banco)
   - `DINAMIC_BACKEND_URL`, `DINAMIC_DEVICE_TOKEN` cuando hay conectividad
3. Iniciar el servicio HTTP: `python3 app.py --host 0.0.0.0 --port 8080`
4. Abrir en tablet: `http://<ip-de-la-pi>:8080/`

## Uso del panel (6 pantallas)

| Pantalla | Propósito |
|----------|-----------|
| Inicio | Contador RAW principal, última foto, alertas críticas, controles de captura |
| Lecturas RAW | Consulta paginada de cada recepción física (incluye repetidas) |
| Fotografías | Galería por estado de asociación |
| Historial | Sesiones persistidas, exportación y subida |
| Diagnóstico | CPU, memoria, disco, temperatura, componentes |
| Configuración | Cliente, inventario, pasillo, import offline, tema |

El contador **TOTAL DE LECTURAS FÍSICAS RAW** proviene del registro durable JSONL, no del CSV productivo.

## Protocolo de validación física (reproducible)

Ejecutar primero con el dron **inmovilizado** y personal fuera de la trayectoria.

1. **Repeticiones**: escanear el mismo código ≥ 20 veces; verificar en Lecturas RAW que hay 20 filas con el mismo payload y `sequence` distinto.
2. **Desconocidos**: códigos fuera de catálogo; deben aparecer como rechazados o pendientes sin dejar de contar en RAW.
3. **Velocidad**: ráfagas de lecturas; el contador RAW debe incrementar sin pérdidas.
4. **Cámara**: desconectar o simular fallo (`DINAMIC_CAMERA_MODE`); las lecturas RAW deben continuar; fotos en estado fallido/pendiente.
5. **Escáner**: desconectar USB/serial; el panel debe mostrar advertencia; al reconectar, reanudar sin borrar RAW.
6. **Red**: apagar WiFi; captura y persistencia local deben continuar; export ZIP al recuperar red.
7. **Reinicio**: reiniciar la Pi con captura activa o sesión recuperable; verificar historial y conteo RAW vía ZIP.
8. **Almacenamiento**: llenar disco en entorno de prueba; la adquisición debe detenerse con alerta explícita (no silenciosa).
9. **ZIP**: finalizar sesión, descargar ZIP, importar en Dinamic Gemini; verificar eventos RAW en backend (migraciones 0116/0117 cuando hay SQL Server disponible).

## Criterios de aceptación

- Ninguna pérdida silenciosa entre lecturas físicas y líneas PHYSICAL en `events.jsonl`.
- Repeticiones visibles en UI y presentes en ZIP.
- Última fotografía exitosa permanece en Inicio aunque la lectura más reciente no tenga foto.

## Herramientas y documentación (sin hardware)

- Plan completo y fases: [`../VALIDATION.md`](../VALIDATION.md)
- Runbook hotspot/systemd/backup: [`RUNBOOK.md`](RUNBOOK.md)
- Checklist imprimible: [`FIELD-CHECKLIST.md`](FIELD-CHECKLIST.md)
- Scripts: `scripts/din748_generate_synthetic_data.py`, `din748_verify_equivalence.py`, `din748_report_metrics.py`

## Estado de verificación

| Prueba | Automatizada | Física en Pi |
|--------|--------------|--------------|
| 1000 eventos + duplicados | `tests/test_din740_raw_integrity.py` | Pendiente operador |
| UI / API panel | `tests/test_panel_api.py` | Pendiente tablet |
| Cámara persistente (warmup) | `tests/test_capture_photos.py` (regresión) | Pendiente Camera v2 |
| Import Gemini + SQL 0116/0117 | Backend tests si hay DB | Pendiente entorno SQL |

No marcar como ejecutadas las filas «Pendiente» hasta correrlas en hardware real.