# Checklist de campo — Raspberry Scanner V2 (DIN-748)

Imprimible. Marcar ☐ → ☑. Los ítems marcados **[PI]** requieren persona en el lugar con hardware.

---

## Antes de salir

- [ ] **[PI]** Pi 4, fuente, GM65-S, Camera v2, cables, tablet cargada
- [ ] **[PI]** Tarjeta SD con imagen probada y servicio `dinamic-raspberry-scanner` habilitado
- [ ] **[PI]** Hotspot configurado (`configure-hotspot-networkmanager.sh` o equivalente)
- [ ] **[PI]** `SCANNER_DEVICE` apunta a `/dev/serial/by-id/...` estable
- [ ] **[PI]** `DINAMIC_PANEL_TOKEN` y `DINAMIC_DEVICE_TOKEN` cargados en `/etc/dinamic-raspberry-scanner.env` (no commitear)
- [ ] Backup de `/var/lib/dinamic-raspberry-scanner` si hay sesiones previas valiosas

## Preflight en banco (dron inmovilizado)

- [ ] **[PI]** Panel abre en tablet (`http://<IP>:8080/`)
- [ ] **[PI]** Diagnóstico: temperatura &lt; 80 °C, disco libre &gt; 2 GiB
- [ ] **[PI]** 20 lecturas del mismo código → 20 filas en Lecturas RAW (sequences distintos)
- [ ] **[PI]** ≥ 1 000 lecturas sesión de prueba (incl. unknown/rechazo/repetición)
- [ ] **[PI]** 70 fotos (~94,9 MB) exportadas en ZIP
- [ ] **[PI]** ZIP descargado y checksum manifest verificado
- [ ] **[PI]** `din748_verify_equivalence.py` en Pi o laptop con archivos de la sesión → exit 0
- [ ] **[PI]** Import en Gemini **entorno de prueba** (nunca prod) con conteo RAW coincidente

## Recorrido y multipasillo

- [ ] **[PI]** Recorrido largo ≥ 60 min sin pérdida de contador RAW
- [ ] **[PI]** Segunda sesión / otro pasillo solo con captura detenida entre cambios
- [ ] **[PI]** Muestras de diagnóstico guardadas para `din748_report_metrics.py`

## Pruebas de falla

- [ ] **[PI]** Desconectar scanner 30 s → advertencia + recuperación; RAW sin huecos
- [ ] **[PI]** Wi‑Fi/tablet desconectado 2 min → captura local continúa
- [ ] **[PI]** Export ZIP pesado tras recuperar red
- [ ] **[PI]** Reinicio Pi → historial y RAW reconciliados
- [ ] **[PI]** Disco casi lleno (solo entorno de prueba) → alerta explícita, sin pérdida silenciosa

## Vuelo controlado (solo si preflight OK y autorización)

- [ ] **[PI]** Asociación temporal foto/lectura validada en banco
- [ ] **[PI]** Dron Air 3S — protocolo DIN-688 en sitio; personal fuera de trayectoria
- [ ] **[PI]** Misma verificación equivalencia al aterrizar
- [ ] **No** marcar aptitud de vuelo en informe hasta revisión humana

## Cierre

- [ ] **[PI]** Evidencia archivada: ZIP, logs, `metrics.md`, capturas panel
- [ ] **[PI]** Incidentes anotados con hora UTC y `capture_session_id`
- [ ] Backup final `tar.gz` de `/var/lib/dinamic-raspberry-scanner`

---

_Ítems sin **[PI]**: pueden prepararse en oficina (scripts `din748_*`, tests CI)._