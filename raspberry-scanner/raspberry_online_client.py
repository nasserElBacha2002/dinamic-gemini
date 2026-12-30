"""HTTP client for DIN-757 Raspberry online endpoints (stdlib only)."""

from __future__ import annotations

import http.client
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inventory_backend_client import InventoryBackendClientError, inventory_backend_client_from_environment
from session_package_upload import device_id_from_environment


@dataclass(frozen=True)
class RaspberryOnlineClientConfig:
    base_url: str
    device_token: str
    device_id: str
    timeout_seconds: float = 60.0


def raspberry_online_client_from_environment() -> RaspberryOnlineClientConfig:
    base = inventory_backend_client_from_environment()
    device_token = (os.environ.get("DINAMIC_DEVICE_TOKEN") or "").strip()
    if not device_token:
        raise InventoryBackendClientError(
            "DEVICE_AUTH_NOT_CONFIGURED",
            "DINAMIC_DEVICE_TOKEN is required for Raspberry online features",
        )
    return RaspberryOnlineClientConfig(
        base_url=base.base_url,
        device_token=device_token,
        device_id=device_id_from_environment(),
        timeout_seconds=base.timeout_seconds,
    )


class RaspberryOnlineClient:
    def __init__(self, config: RaspberryOnlineClientConfig) -> None:
        self._config = config

    def _headers(self, *, json_body: bool = False) -> dict[str, str]:
        headers = {
            "X-Device-Token": self._config.device_token,
            "X-Device-Id": self._config.device_id,
            "Accept": "application/json",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def post_heartbeat(self, *, software_version: str | None, catalog: dict[str, Any] | None) -> None:
        url = f"{self._config.base_url}/api/v3/raspberry/heartbeat"
        body = json.dumps(
            {"software_version": software_version, "catalog": catalog},
            separators=(",", ":"),
        ).encode("utf-8")
        self._request(url, method="POST", body=body, json_body=True, expect_empty=True)

    def list_pending_transfers(self) -> list[dict[str, Any]]:
        url = f"{self._config.base_url}/api/v3/raspberry/remote-package-transfers"
        raw = self._request(url, method="GET")
        items = raw.get("items")
        if not isinstance(items, list):
            raise InventoryBackendClientError(
                "BACKEND_INVALID_JSON",
                "remote-package-transfers response missing items",
            )
        return [item for item in items if isinstance(item, dict)]

    def preview_remote_transfer(
        self,
        *,
        transfer_id: str,
        file_name: str,
        zip_path: Path | None = None,
        zip_bytes: bytes | None = None,
    ) -> dict[str, Any]:
        boundary = f"dinamic-transfer-{transfer_id[:8]}"
        safe_name = file_name.replace('"', "_")
        header = b"".join(
            [
                f"--{boundary}\r\n".encode(),
                (
                    f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
                    f"Content-Type: application/zip\r\n\r\n"
                ).encode(),
            ]
        )
        footer = f"\r\n--{boundary}--\r\n".encode()
        if zip_path is not None:
            return self._post_multipart_file(
                url_path=(
                    f"/api/v3/raspberry/remote-package-transfers/"
                    f"{urllib.parse.quote(transfer_id, safe='')}/preview"
                ),
                header=header,
                footer=footer,
                file_path=zip_path,
                content_type=f"multipart/form-data; boundary={boundary}",
            )
        elif zip_bytes is not None:
            body = header + zip_bytes + footer
        else:
            raise InventoryBackendClientError(
                "BACKEND_INVALID_REQUEST",
                "zip_path or zip_bytes is required for remote transfer preview",
            )
        url = (
            f"{self._config.base_url}/api/v3/raspberry/remote-package-transfers/"
            f"{urllib.parse.quote(transfer_id, safe='')}/preview"
        )
        return self._request(
            url,
            method="POST",
            body=body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )

    def _post_multipart_file(
        self,
        *,
        url_path: str,
        header: bytes,
        footer: bytes,
        file_path: Path,
        content_type: str,
    ) -> dict[str, Any]:
        parsed = urllib.parse.urlparse(self._config.base_url)
        if not parsed.hostname:
            raise InventoryBackendClientError("BACKEND_INVALID_URL", "invalid backend base URL")
        content_length = len(header) + file_path.stat().st_size + len(footer)
        conn: http.client.HTTPConnection | http.client.HTTPSConnection
        if parsed.scheme == "https":
            conn = http.client.HTTPSConnection(
                parsed.hostname,
                parsed.port or 443,
                timeout=self._config.timeout_seconds,
                context=ssl.create_default_context(),
            )
        else:
            conn = http.client.HTTPConnection(
                parsed.hostname,
                parsed.port or 80,
                timeout=self._config.timeout_seconds,
            )
        try:
            conn.putrequest("POST", url_path)
            for key, value in self._headers().items():
                conn.putheader(key, value)
            conn.putheader("Content-Type", content_type)
            conn.putheader("Content-Length", str(content_length))
            conn.endheaders()
            conn.send(header)
            with file_path.open("rb") as handle:
                while True:
                    piece = handle.read(1024 * 1024)
                    if not piece:
                        break
                    conn.send(piece)
            conn.send(footer)
            response = conn.getresponse()
            raw_bytes = response.read()
            status = response.status
        except OSError as exc:
            raise InventoryBackendClientError(
                "BACKEND_UNAVAILABLE",
                f"backend unavailable: {exc}",
            ) from exc
        finally:
            conn.close()
        if status < 200 or status >= 300:
            raise InventoryBackendClientError(
                "BACKEND_HTTP_ERROR",
                f"unexpected HTTP status {status}",
                http_status=status,
            )
        if not raw_bytes:
            return {}
        parsed_json = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(parsed_json, dict):
            raise InventoryBackendClientError("BACKEND_INVALID_JSON", "expected JSON object")
        return parsed_json

    def _request(
        self,
        url: str,
        *,
        method: str,
        body: bytes | None = None,
        json_body: bool = False,
        content_type: str | None = None,
        expect_empty: bool = False,
    ) -> dict[str, Any]:
        headers = self._headers(json_body=json_body)
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self._config.timeout_seconds) as response:
                raw_bytes = response.read()
                status = int(response.status)
        except urllib.error.HTTPError as exc:
            raise _http_error(exc) from exc
        except urllib.error.URLError as exc:
            raise InventoryBackendClientError(
                "BACKEND_UNAVAILABLE",
                f"backend unavailable: {getattr(exc, 'reason', exc)}",
            ) from exc
        if expect_empty or status == 204:
            return {}
        if status < 200 or status >= 300:
            raise InventoryBackendClientError(
                "BACKEND_HTTP_ERROR",
                f"unexpected HTTP status {status}",
                http_status=status,
            )
        if not raw_bytes:
            return {}
        parsed = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise InventoryBackendClientError("BACKEND_INVALID_JSON", "expected JSON object")
        return parsed


def _http_error(exc: urllib.error.HTTPError) -> InventoryBackendClientError:
    body = exc.read() if exc.fp is not None else b""
    code = "BACKEND_HTTP_ERROR"
    message = f"HTTP {exc.code}"
    if exc.code in {401, 403}:
        code = "BACKEND_AUTH_FORBIDDEN"
    try:
        payload = json.loads(body.decode("utf-8"))
        if isinstance(payload, dict):
            detail = payload.get("detail")
            if isinstance(detail, str) and detail.strip():
                message = detail.strip()
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    return InventoryBackendClientError(code, message, http_status=exc.code)