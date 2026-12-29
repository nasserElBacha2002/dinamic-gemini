# Runbook operativo — Raspberry Scanner V2 (DIN-748)

Operaciones en Pi/tablet. No incluye despliegue a producción ni carga en VPS productivo.

## Rutas y archivos de estado

| Variable / ruta | Contenido |
|-----------------|-----------|
| `StateDirectory` systemd → `/var/lib/dinamic-raspberry-scanner` | Datos persistentes |
| `DINAMIC_RAW_CAPTURE_DIRECTORY` | `events.jsonl` por sesión (lecturas PHYSICAL/TRANSPORT) |
| `DINAMIC_CAPTURE_SESSIONS_DIRECTORY` | Metadatos de sesión |
| `DINAMIC_PHOTOS_DIRECTORY` | JPEG por captura |
| `DINAMIC_PACKAGE_EXPORT_DIRECTORY` | ZIP `DINAMIC_LOCAL_AISLE_EXPORT` v2 |
| `/etc/dinamic-raspberry-scanner.env` | Variables del servicio (sin secretos en git) |

## systemd

```bash
sudo cp systemd/dinamic-raspberry-scanner.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dinamic-raspberry-scanner
sudo systemctl status dinamic-raspberry-scanner
journalctl -u dinamic-raspberry-scanner -f
```

Reinicio seguro: detener captura desde el panel antes de `systemctl restart` cuando sea posible. Tras reinicio inesperado, verificar **Historial** y contador RAW.

## Hotspot (NetworkManager)

Script: `scripts/configure-hotspot-networkmanager.sh` (root, no se ejecuta desde `app.py`).

```bash
cd /opt/dinamic-raspberry-scanner
sudo WIFI_INTERFACE=wlan0 \
  HOTSPOT_NAME=Dinamic-Scanner \
  HOTSPOT_PASSWORD='contraseña-segura' \
  ./scripts/configure-hotspot-networkmanager.sh
```

Obtener IP: salida del script o `nmcli -g IP4.ADDRESS device show wlan0`. Tablet: `http://<IP>:8080/` (puerto según `SCANNER_PORT`).

Si la imagen no usa NetworkManager, configurar AP con el stack de red de esa imagen y mantener el servicio web separado.

## Backup y retención

**Qué respaldar antes de actualizar software o borrar estado:**

1. Directorio completo `DINAMIC_RAW_CAPTURE_DIRECTORY` (evidencia legal de lecturas).
2. `DINAMIC_CAPTURE_SESSIONS_DIRECTORY`.
3. ZIP exportados en `DINAMIC_PACKAGE_EXPORT_DIRECTORY`.
4. Copia de `/etc/dinamic-raspberry-scanner.env` (sin commitear; almacén seguro de secretos).

**Retención sugerida (operación):**

- RAW JSONL: conservar hasta confirmar import en Gemini + ventana acordada con cliente (mínimo 30 días en pruebas).
- Fotos: mismo ciclo que el ZIP asociado.
- ZIP exportados: no borrar hasta checksum verificado en backend de **prueba**.

**Backup manual ejemplo:**

```bash
sudo systemctl stop dinamic-raspberry-scanner
sudo tar -czf "/backup/dinamic-scanner-$(date -u +%Y%m%dT%H%M%SZ).tar.gz" \
  /var/lib/dinamic-raspberry-scanner
sudo systemctl start dinamic-raspberry-scanner
```

## Operación diaria

1. Panel → verificar cliente/inventario/pasillo y que el scanner esté **detenido** antes de cambiar selección.
2. Iniciar captura de pasillo; confirmar contador **TOTAL DE LECTURAS FÍSICAS RAW**.
3. Finalizar → exportar ZIP → subir cuando hay red (no bloquea persistencia local).
4. Diagnóstico: temperatura, disco libre, estado cámara/scanner.

## Troubleshooting

| Síntoma | Acción |
|---------|--------|
| `waiting_for_scanner` | Revisar `SCANNER_DEVICE`, grupo `dialout`, cable USB, `dmesg` |
| Contador RAW no sube pero hay beeps | Ver errores RAW en panel; espacio en disco; permisos en `DINAMIC_RAW_CAPTURE_DIRECTORY` |
| `raw_capture_persistence_failed` | **Detener captura**; liberar disco; revisar `journalctl`; no continuar hasta RAW estable |
| Fotos fallidas, RAW OK | Esperado bajo fallo cámara; ver `DINAMIC_CAMERA_MODE=rpicam` y cable cámara |
| ZIP rechazado en Gemini | Ejecutar `din748_verify_equivalence.py` localmente; comparar manifest `raw_events` |
| Tablet no carga panel | Hotspot activo, IP correcta, firewall, token panel `DINAMIC_PANEL_TOKEN` |
| Temperatura alta | Pausar captura; ventilar; no iniciar vuelo |

## Validación post-incidente

```bash
python3 scripts/din748_verify_equivalence.py \
  --frames /path/to/frames_received.jsonl \
  --raw-root "$DINAMIC_RAW_CAPTURE_DIRECTORY" \
  --session-id "<capture_session_id>" \
  --zip /path/to/package.zip
```

Código de salida distinto de 0 = no continuar operación hasta resolver pérdida o divergencia.