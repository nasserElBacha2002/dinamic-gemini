(function () {
  const $ = (id) => document.getElementById(id);
  const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString("es-AR"));
  const esc = (v) =>
    String(v).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
    );
  const cls = (s) =>
    s === "Reconocida" || s === "Completa"
      ? "green"
      : s === "Fallida"
        ? "red"
        : s === "Pendiente"
          ? "blue"
          : "amber";

  let view = "home";
  let rawPage = 0;
  let galleryPage = 0;
  let lastHome = null;
  let lastState = null;
  let lastSync = null;
  let elapsedBase = null;
  let currentClient = "";
  let currentInventory = "";
  let historySessionId = null;
  let aisleDirty = false;
  let pollInFlight = null;
  let finishInFlight = false;
  const PANEL_TOKEN_KEY = "dinamic_panel_token";
  const imageObjectUrls = new Map();
  const IMAGE_CACHE_MAX = 24;
  let imageRequestSeq = 0;
  let authBlockedUntil = 0;
  let catalogSyncReqSeq = 0;
  let homePollSeq = 0;
  let startInFlight = false;
  let finishDialogOpen = false;

  function bumpHomePollSeq() {
    homePollSeq += 1;
  }

  function initTouchAndViewport() {
    const touch =
      window.matchMedia("(hover: none) and (pointer: coarse)").matches ||
      navigator.maxTouchPoints > 0;
    document.documentElement.classList.toggle("touch", touch);
    const applyOrientation = () => {
      const landscape = window.matchMedia("(orientation: landscape)").matches;
      document.documentElement.classList.toggle("orientation-landscape", landscape);
      document.documentElement.classList.toggle("orientation-portrait", !landscape);
    };
    applyOrientation();
    window.addEventListener("orientationchange", () => {
      window.setTimeout(applyOrientation, 120);
    });
    window.addEventListener(
      "resize",
      () => {
        window.requestAnimationFrame(applyOrientation);
      },
      { passive: true }
    );
  }

  function bindCriticalClick(el, handler, options) {
    if (!el) return;
    options = options || {};
    const cooldownMs = options.cooldownMs == null ? 700 : options.cooldownMs;
    let busy = false;
    el.addEventListener("click", (ev) => {
      if (busy) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        return;
      }
      busy = true;
      el.setAttribute("aria-busy", "true");
      Promise.resolve()
        .then(() => handler(ev))
        .catch((err) => {
          if (err != null) toast(String(err.message || err));
        })
        .finally(() => {
          window.setTimeout(() => {
            busy = false;
            el.removeAttribute("aria-busy");
            if (lastState) applyCaptureControls(lastState);
          }, cooldownMs);
        });
    });
  }

  function panelAuthHeaders() {
    const token = sessionStorage.getItem(PANEL_TOKEN_KEY) || "";
    const headers = {};
    if (token) headers["X-Dinamic-Panel-Token"] = token;
    return headers;
  }

  function ensurePanelTokenField() {
    const field = $("panel-token");
    if (!field) return;
    const saved = sessionStorage.getItem(PANEL_TOKEN_KEY) || "";
    if (!field.value && saved) field.value = saved;
  }

  function savePanelToken() {
    const value = ($("panel-token")?.value || "").trim();
    if (value) sessionStorage.setItem(PANEL_TOKEN_KEY, value);
    else sessionStorage.removeItem(PANEL_TOKEN_KEY);
    toast(value ? "Token guardado" : "Token borrado");
    authBlockedUntil = 0;
  }

  async function authFetch(path, options) {
    options = options || {};
    const headers = { ...panelAuthHeaders(), ...(options.headers || {}) };
    return fetch(path, { ...options, headers });
  }

  function pruneImageCache() {
    while (imageObjectUrls.size > IMAGE_CACHE_MAX) {
      const first = imageObjectUrls.keys().next().value;
      URL.revokeObjectURL(imageObjectUrls.get(first));
      imageObjectUrls.delete(first);
    }
  }

  function clearImageCache() {
    imageObjectUrls.forEach((url) => URL.revokeObjectURL(url));
    imageObjectUrls.clear();
  }

  async function setAuthenticatedImage(imgEl, url, cacheKey, requestId) {
    if (!imgEl || !url) {
      if (imgEl) {
        imgEl.hidden = true;
        imgEl.removeAttribute("src");
      }
      return;
    }
    const key = cacheKey || url;
    const expected = requestId == null ? null : requestId;
    if (imageObjectUrls.has(key)) {
      if (expected != null && imgEl.dataset.imageReq !== String(expected)) return;
      imgEl.hidden = false;
      imgEl.src = imageObjectUrls.get(key);
      return;
    }
    try {
      const response = await authFetch(url);
      if (expected != null && imgEl.dataset.imageReq !== String(expected)) return;
      if (response.status === 401) {
        toast("Token del panel requerido o inválido");
        authBlockedUntil = Date.now() + 8000;
        return;
      }
      if (!response.ok) return;
      const blob = await response.blob();
      if (expected != null && imgEl.dataset.imageReq !== String(expected)) return;
      const objectUrl = URL.createObjectURL(blob);
      imageObjectUrls.set(key, objectUrl);
      pruneImageCache();
      imgEl.hidden = false;
      imgEl.src = objectUrl;
    } catch (_) {
      /* connection errors handled elsewhere */
    }
  }

  async function downloadAuthenticated(path, filename) {
    const response = await authFetch(path);
    if (response.status === 401) {
      toast("Token del panel requerido");
      throw new Error("panel_unauthorized");
    }
    if (!response.ok) throw new Error("download_failed");
    const blob = await response.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = filename || "";
    link.rel = "noopener";
    link.click();
  }

  function toast(t) {
    $("toast").textContent = t;
    $("toast").classList.add("show");
    setTimeout(() => $("toast").classList.remove("show"), 2800);
  }

  function badge(t) {
    return `<span class="pill compact ${cls(t)}">${esc(t)}</span>`;
  }

  async function json(path, options) {
    options = options || {};
    const headers = { ...panelAuthHeaders(), ...(options.headers || {}) };
    const response = await fetch(path, { ...options, headers });
    let data = {};
    try {
      data = await response.json();
    } catch (_) {
      data = {};
    }
    if (response.status === 401) {
      authBlockedUntil = Date.now() + 8000;
      throw new Error("panel_unauthorized");
    }
    if (!response.ok) throw new Error(data.message || data.error || "request_failed");
    return data;
  }

  function sessionElapsed(ctx) {
    if (!ctx || !ctx.started_at) return "00:00:00";
    const t0 = Date.parse(ctx.started_at);
    if (Number.isNaN(t0)) return "00:00:00";
    const end = ctx.session_state === "ACTIVE" ? Date.now() : Date.parse(ctx.finished_at || "");
    const t1 = ctx.session_state === "ACTIVE" || Number.isNaN(end) ? Date.now() : end;
    const s = Math.max(0, Math.floor((t1 - t0) / 1000));
    return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
      .map((x) => String(x).padStart(2, "0"))
      .join(":");
  }

  function nav(name) {
    if (name === "home") historySessionId = null;
    if (name === "home" || name === "settings") clearImageCache();
    view = name;
    document.querySelectorAll(".page").forEach((p) =>
      p.classList.toggle("active", p.id === name)
    );
    document.querySelectorAll(".nav button").forEach((b) =>
      b.classList.toggle("active", b.dataset.nav === name)
    );
    window.scrollTo(0, 0);
    refreshView();
  }

  function updateHeader() {
    const localOk = lastSync && Date.now() - lastSync < 15000;
    const setPill = (id, ok, on, off) => {
      const el = $(id);
      el.className = "pill " + (ok ? "green" : "amber");
      el.innerHTML = `<i class="dot"></i> ${ok ? on : off}`;
    };
    setPill("local-status", localOk, "Placa conectada", "Datos desactualizados");
    const conn = lastHome?.connectivity || {};
    const backendReach =
      conn.catalog_backend_api_reachable ?? conn.backend_reachable;
    const backendOk = backendReach === true;
    const checkedAt = conn.backend_checked_at || conn.catalog_backend_api_checked_at;
    const backendLabel =
      backendReach === true
        ? "Dinamic Gemini OK"
        : backendReach === false
          ? "Backend no disponible"
          : conn.backend_configured
            ? "Comprobando backend…"
            : "Sin backend configurado";
    setPill("net-status", backendOk || !conn.backend_configured, backendLabel, backendLabel);
    const summary = conn.scanner_summary || {};
    const sev = summary.severity || "amber";
    const scannerEl = $("scanner-status");
    scannerEl.className = "pill " + sev;
    scannerEl.innerHTML = `<i class="dot"></i> ${esc(summary.label || conn.scanner || "Escáner")}`;
    const cam = conn.camera_state;
    const camOk = cam && cam !== "disabled" && cam !== "unavailable";
    setPill("cam-status", camOk, "Cámara OK", esc(cam || "Cámara"));
    if (lastSync) {
      $("last-sync").textContent =
        "Actualizado " +
        new Date(lastSync).toLocaleTimeString("es-AR", { hour12: false });
    }
    const probeEl = $("backend-probe-at");
    if (probeEl) {
      probeEl.textContent = checkedAt
        ? "Última comprobación " +
          new Date(checkedAt).toLocaleString("es-AR", { hour12: false })
        : "Sin comprobación de backend";
    }
  }

  function formatCatalogSyncLine(cfg) {
    if (!cfg || !cfg.catalog_sync_configured) {
      return { status: "Sin sincronización remota configurada", detail: "—", tone: "muted" };
    }
    if (cfg.catalog_sync_in_flight) {
      return {
        status: "Sincronización en curso…",
        detail: "Reconciliando catálogo con Dinamic Gemini",
        tone: "blue",
      };
    }
    if (cfg.catalog_sync_in_backoff) {
      return {
        status: "Reintento automático pendiente",
        detail: "Backoff tras errores de sincronización",
        tone: "amber",
      };
    }
    if (cfg.catalog_backend_api_reachable === false) {
      return {
        status: "Backend no disponible",
        detail: cfg.catalog_last_error_message
          ? String(cfg.catalog_last_error_message)
          : "Sin respuesta autenticada del API",
        tone: "amber",
      };
    }
    if (
      cfg.catalog_last_outcome === "deferred" ||
      cfg.catalog_last_error_code === "INVENTORY_CATALOG_RECOGNITION_SNAPSHOT_PENDING"
    ) {
      return {
        status: "Sincronización de catálogo pendiente",
        detail: String(
          cfg.catalog_last_error_message ||
            "Esperando snapshot de reconocimiento inicial"
        ),
        tone: "blue",
      };
    }
    if (cfg.catalog_last_outcome === "partial") {
      const when = cfg.catalog_last_attempt_at
        ? new Date(cfg.catalog_last_attempt_at).toLocaleString("es-AR", { hour12: false })
        : "—";
      return {
        status: `Sincronización parcial (${when})`,
        detail: String(cfg.catalog_last_error_message || "Algunos clientes no se reconciliaron"),
        tone: "amber",
      };
    }
    if (cfg.catalog_last_error_code) {
      return {
        status: "Error en la última sincronización",
        detail: String(cfg.catalog_last_error_message || cfg.catalog_last_error_code),
        tone: "red",
      };
    }
    if (cfg.catalog_last_success_at) {
      const when = new Date(cfg.catalog_last_success_at).toLocaleString("es-AR", {
        hour12: false,
      });
      const pending = cfg.catalog_provisional_pending_count ?? 0;
      return {
        status: `Catálogo actualizado (${when})`,
        detail:
          pending > 0
            ? `${pending} inventario(s) local(es) provisional(es) pendiente(s)`
            : "Alineado con el servidor",
        tone: "green",
      };
    }
    return {
      status: "Sincronización pendiente",
      detail: "Todavía no hubo una sincronización exitosa completa",
      tone: "muted",
    };
  }

  function updateCatalogSyncPanel(cfg) {
    if (!$("catalog-sync-status")) return;
    const lines = formatCatalogSyncLine(cfg);
    $("catalog-sync-status").textContent = lines.status;
    if ($("catalog-sync-detail")) $("catalog-sync-detail").textContent = lines.detail;
    const btn = $("catalog-sync-now");
    if (btn) {
      btn.disabled = Boolean(
        cfg && (cfg.catalog_sync_in_flight || cfg.catalog_sync_in_backoff)
      );
    }
  }

  function applyHome(data) {
    lastHome = data;
    updateCatalogSyncPanel(data.connectivity || {});
    const c = data.counters || {};
    $("total").textContent = fmt(c.raw_physical_total);
    $("recognized").textContent = fmt(c.recognized);
    $("rejected").textContent = fmt(c.rejected);
    $("unclassified").textContent = fmt(c.pending_classification);
    $("complete").textContent = fmt(c.photos_complete);
    $("pending").textContent = fmt(c.photos_pending);
    $("failed").textContent = fmt(c.photos_failed);
    const ctx = data.context || {};
    $("ctx-client").textContent = esc(ctx.client || "—");
    $("ctx-inventory").textContent = esc(ctx.inventory || "—");
    $("ctx-aisle").textContent = esc(ctx.aisle || "—");
    $("elapsed").textContent = sessionElapsed(ctx);
    const state = ctx.session_state || "IDLE";
    const halted = (data.alerts || []).some((a) => a.level === "critical");
    const cap = $("capture-state");
    cap.className = "pill " + (halted ? "red" : state === "ACTIVE" ? "green" : "blue");
    cap.innerHTML =
      "<i class=\"dot\"></i> " +
      (halted
        ? "ADQUISICIÓN DETENIDA"
        : state === "ACTIVE"
          ? "CAPTURANDO"
          : state === "FINISHED"
            ? "FINALIZADA"
            : esc(state));
    const alertBox = $("main-alert");
    const alerts = data.alerts || [];
    const crit = alerts.find((a) => a.level === "critical");
    const warn = alerts.find((a) => a.level === "warning");
    const banner = crit || warn;
    alertBox.hidden = !banner;
    alertBox.textContent = banner ? banner.message : "";
    if (banner && crit) alertBox.className = "notice danger";
    else if (banner) alertBox.className = "notice";
    $("feed").innerHTML =
      (data.recent_events || [])
        .map(
          (e) =>
            `<div class="feed-row" data-event="${esc(e.event_id)}" tabindex="0">` +
            `<span class="muted">#${e.sequence}</span><div><div class="code">${esc(e.code)}</div>` +
            `<div class="muted">${esc(e.received_at || "")}</div></div>${badge(e.classification)}</div>`
        )
        .join("") || '<p class="muted">Todavía no hay lecturas.</p>';
    const lp = data.latest_photo;
    const img = $("latest-photo");
    if (lp && lp.image_url) {
      img.alt = "Fotografía evento " + (lp.event_id || "");
      const cacheKey = (lp.capture_photo_id || lp.event_id || "") + "|" + (lp.captured_at || "");
      imageRequestSeq += 1;
      img.dataset.imageReq = String(imageRequestSeq);
      setAuthenticatedImage(img, lp.image_url, cacheKey, imageRequestSeq);
      $("photo-tag").textContent = "Evento · " + esc(lp.event_id || "");
      $("photo-code").textContent = esc(lp.code || "—");
      $("photo-time").textContent =
        esc(lp.captured_at || "—") +
        (lp.latency_ms != null ? " · " + Math.round(lp.latency_ms) + " ms" : "");
      const pst = lp.photo_state || "Completa";
      $("photo-status").className = "pill " + cls(pst);
      $("photo-status").textContent =
        pst === "Asociación dudosa" ? "⚠ Asociación dudosa" : "✓ Capturada";
      $("zoom").disabled = false;
    } else {
      img.hidden = true;
      img.removeAttribute("src");
      $("photo-tag").textContent = "Sin evidencia capturada";
      $("photo-code").textContent = "—";
      $("photo-time").textContent = "—";
      $("photo-status").className = "pill amber";
      $("photo-status").textContent = "Sin fotografías";
      $("zoom").disabled = true;
    }
    const pw = $("photo-alert");
    pw.hidden = !data.photo_warning;
    pw.textContent = data.photo_warning || "";
    if (data.photo_warning) pw.className = "notice";
  }

  function applyCaptureControls(state) {
    lastState = state;
    const capture = state.capture || {};
    const active = capture.state === "ACTIVE";
    const pending = active || capture.state === "EXPORT_FAILED";
    const operationLocked = startInFlight || finishInFlight || finishDialogOpen;
    $("aisle").disabled = pending || operationLocked;
    $("capture-start").disabled = pending || state.scanning || operationLocked;
    const finishAllowed =
      active ||
      capture.state === "EXPORT_FAILED" ||
      (capture.state === "FINISHED" && capture.physical_count && !capture.package_filename);
    $("capture-finish").disabled = operationLocked || !finishAllowed;
    $("capture-download").disabled = !capture.package_filename;
    $("capture-export-retry").hidden = capture.state !== "EXPORT_FAILED";
    $("capture-upload-retry").hidden = true;
    $("operation-title").textContent = active
      ? "Sesión activa"
      : capture.state === "FINISHED"
        ? "Sesión finalizada"
        : "Sin captura";
    $("config-state").textContent = active
      ? "Congelado durante captura"
      : "Editable para nueva sesión";
    $("config-state").className = "pill " + (active ? "amber" : "green");
    const lock = active || state.scanning || operationLocked;
    $("client").disabled = lock;
    $("inventory").disabled = lock || !$("client").value;
    $("supplier").disabled = lock || !$("client").value;
    $("create-inventory").disabled = lock || !$("client").value;
    if (!aisleDirty) $("aisle").value = capture.aisle_code || $("aisle").value;
    const uploadState = capture.upload_state || capture.package_upload_state;
    $("capture-upload-retry").hidden = !(
      capture.state === "FINISHED" && uploadState && String(uploadState).includes("FAIL")
    );
  }

  async function pollCore() {
    if (Date.now() < authBlockedUntil) return;
    if (pollInFlight) return pollInFlight;
    const controller = new AbortController();
    const reqSeq = ++homePollSeq;
    pollInFlight = (async () => {
    try {
      const [home, state] = await Promise.all([
        json("/api/panel/home", { cache: "no-store", signal: controller.signal }),
        json("/api/state", { cache: "no-store", signal: controller.signal }),
      ]);
      if (reqSeq !== homePollSeq) return;
      lastSync = Date.now();
      applyHome(home);
      applyCaptureControls(state);
      updateHeader();
      if (view === "home") {
        /* counters already updated */
      }
    } catch (err) {
      if (String(err && err.message) === "panel_unauthorized") {
        $("last-sync").textContent = "Token del panel inválido o ausente";
      } else {
        $("last-sync").textContent = "Sin conexión con la placa";
      }
      setPillDisconnected();
    } finally {
      pollInFlight = null;
    }
    })();
    return pollInFlight;
  }

  function setPillDisconnected() {
    ["local-status", "scanner-status"].forEach((id) => {
      const el = $(id);
      el.className = "pill red";
      el.innerHTML = '<i class="dot"></i> Desconectado';
    });
  }

  async function rawView() {
    const limit = 18;
    const offset = rawPage * limit;
    const q = $("search").value.trim();
    const cf = $("classfilter").value;
    const pf = $("photofilter").value;
    const params = new URLSearchParams({
      offset: String(offset),
      limit: String(limit),
      q,
      classification: cf,
      photo: pf,
    });
    if (historySessionId) params.set("session_id", historySessionId);
    const data = await json("/api/panel/raw-events?" + params);
    const pages = Math.max(1, Math.ceil((data.total || 0) / limit));
    rawPage = Math.min(rawPage, pages - 1);
    $("raw-count").textContent =
      fmt(data.total) + " de " + fmt(data.total_raw) + " eventos";
    $("raw-body").innerHTML =
      (data.items || [])
        .map(
          (e) =>
            `<tr data-event="${esc(e.event_id)}" tabindex="0"><td>#${e.sequence}</td>` +
            `<td>${esc(e.received_at || "")}</td><td class="code">${esc(e.payload_text || e.payload_bytes_b64 || "")}</td>` +
            `<td>${badge(e.classification)}</td><td>${esc(e.position || "—")}</td><td>${badge(e.photo_state)}</td></tr>`
        )
        .join("") || "<tr><td colspan=\"6\">Sin resultados.</td></tr>";
    $("raw-page").textContent = "Página " + (rawPage + 1) + " de " + pages;
    $("raw-prev").disabled = rawPage === 0;
    $("raw-next").disabled = rawPage >= pages - 1;
  }

  async function galleryView() {
    const limit = 9;
    const offset = galleryPage * limit;
    const params = new URLSearchParams({
      offset: String(offset),
      limit: String(limit),
      photo: $("gallery-filter").value,
    });
    if (historySessionId) params.set("session_id", historySessionId);
    const data = await json("/api/panel/photos?" + params);
    const pages = Math.max(1, Math.ceil((data.total || 0) / limit));
    galleryPage = Math.min(galleryPage, pages - 1);
    $("gallery-count").textContent = fmt(data.total) + " eventos con estado fotográfico";
    $("gallery").innerHTML =
      (data.items || [])
        .map((e) => {
          const inner =
            e.image_url
              ? `<img loading="lazy" data-auth-src="${esc(e.image_url)}" data-auth-key="${esc(
                  (e.capture_photo_id || e.event_id || "") + "|" + (e.captured_at || "")
                )}" alt="Foto #${e.sequence}">`
              : `<div class="missing">Foto ${esc(e.photo_state).toLowerCase()}</div>`;
          return (
            `<button type="button" class="panel tile" data-event="${esc(e.event_id || "")}">` +
            inner +
            `<div class="tilemeta"><b>#${e.sequence}</b>${badge(e.photo_state)}</div>` +
            `<div class="code">${esc(e.code)}</div><div class="muted">${esc(e.captured_at || "")}</div></button>`
          );
        })
        .join("") || '<p class="muted">No hay fotografías en este estado.</p>';
    $("gallery")
      .querySelectorAll("img[data-auth-src]")
      .forEach((node) =>
        setAuthenticatedImage(node, node.getAttribute("data-auth-src"), node.getAttribute("data-auth-key"))
      );
    $("gallery-page").textContent = "Página " + (galleryPage + 1) + " de " + pages;
    $("gallery-prev").disabled = galleryPage === 0;
    $("gallery-next").disabled = galleryPage >= pages - 1;
  }

  async function historyView() {
    const data = await json("/api/panel/sessions");
    const items = data.items || [];
    $("history-count").textContent = items.length + " sesiones";
    $("session-list").innerHTML = items
      .map((s) => {
        const st = s.upload_state || s.state;
        const pill =
          String(st).includes("FAIL") || s.state === "EXPORT_FAILED"
            ? "red"
            : s.state === "FINISHED"
              ? "green"
              : "amber";
        return (
          `<div class="session-row"><div><h3>${esc(s.inventory_id || "—")} · ${esc(s.aisle_code || "—")}</h3>` +
          `<div class="tagline"><span class="muted">${esc(s.started_at || "")}</span>` +
          `<span class="muted">${fmt(s.physical_count)} lecturas RAW</span>` +
          `<span class="pill ${pill}">${esc(st)}</span></div></div>` +
          `<button type="button" class="small" data-session="${esc(s.capture_session_id)}">Ver sesión →</button></div>`
        );
      })
      .join("");
  }

  async function diagnosticsView() {
    const data = await json("/api/panel/diagnostics");
    const m = data.metrics || {};
    const fmtBytes = (b) =>
      b == null ? "—" : (b / (1024 * 1024 * 1024)).toFixed(2) + " GB";
    const memPct =
      m.memory_total_bytes && m.memory_used_bytes
        ? Math.round((m.memory_used_bytes / m.memory_total_bytes) * 100)
        : null;
    const diskPct =
      m.storage_total_bytes && m.storage_used_bytes
        ? Math.round((m.storage_used_bytes / m.storage_total_bytes) * 100)
        : null;
    const blocks = [
      ["Carga CPU (1m)", m.cpu_load_percent != null ? String(m.cpu_load_percent) : "—", "Promedio móvil 1 min", null],
      [
        "Memoria",
        fmtBytes(m.memory_used_bytes) + " / " + fmtBytes(m.memory_total_bytes),
        "Utilización",
        memPct,
      ],
      ["Temperatura", m.temperature_celsius != null ? m.temperature_celsius + " °C" : "—", "SoC", null],
      [
        "Almacenamiento",
        fmtBytes(m.storage_free_bytes) + " libres",
        "Espacio disponible",
        diskPct != null ? 100 - diskPct : null,
      ],
      ["Uptime", m.uptime_seconds != null ? Math.round(m.uptime_seconds / 60) + " min" : "—", "Sistema", null],
    ];
    $("diag-metrics").innerHTML = blocks
      .map(
        (x) =>
          `<div class="panel diag"><div class="label">${x[0]}</div><strong>${esc(x[1])}</strong>` +
          `<div class="muted">${esc(x[2])}</div>` +
          (x[3] == null ? "" : `<div class="meter"><span style="width:${Math.min(100, x[3])}%"></span></div>`) +
          `</div>`
      )
      .join("");
    const comp = data.components || {};
    $("components").innerHTML = [
      [
        "Escáner GM65-S",
        comp.scanner_state === "connected" && !comp.acquisition_halted,
      ],
      ["Cámara", comp.camera_available === true],
      ["Persistencia RAW", !comp.raw_persistence_fatal],
      ["Captura", comp.capture_state === "ACTIVE" || comp.capture_state === "FINISHED"],
    ]
      .map(
        (x) =>
          `<div class="list-item"><b>${esc(x[0])}</b><span class="pill ${x[1] ? "green" : "amber"}">` +
          `<i class="dot"></i>${x[1] ? "Operativo" : "No disponible"}</span></div>`
      )
      .join("");
    const warn = $("diag-warning");
    if (comp.raw_persistence_fatal) {
      warn.hidden = false;
      warn.textContent =
        "Adquisición RAW detenida por condición crítica. Los eventos ya persistidos se conservan.";
    } else warn.hidden = true;
    $("logs").textContent = (data.recent_errors || []).join("\n") || "Sin errores recientes.";
  }

  async function loadClients(selected) {
    const data = await json("/api/config/clients");
    $("client").replaceChildren(
      new Option("Seleccionar cliente…", ""),
      ...data.items.map((item) => new Option(item.name, item.client_id))
    );
    if (selected) $("client").value = selected;
  }

  async function loadInventories(clientId, selected) {
    $("inventory").replaceChildren(new Option("Seleccionar inventario…", ""));
    $("inventory").disabled = !clientId;
    if (!clientId) return;
    const data = await json("/api/inventories?client_id=" + encodeURIComponent(clientId));
    data.items.forEach((item) =>
      $("inventory").append(new Option(item.name || item.id, item.id))
    );
    if (selected) $("inventory").value = selected;
    currentInventory = $("inventory").value;
  }

  async function loadSuppliers(clientId, selected) {
    $("supplier").replaceChildren(new Option("Sin validación (escanear todo)", ""));
    $("supplier").disabled = !clientId;
    if (!clientId) return;
    const data = await json(
      "/api/config/clients/" + encodeURIComponent(clientId) + "/suppliers"
    );
    data.items.forEach((item) =>
      $("supplier").append(new Option(item.name, item.client_supplier_id))
    );
    if (selected) $("supplier").value = selected;
  }

  async function applySelection(clientId, supplierId) {
    const data = await json("/api/selection", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client_id: clientId, supplier_id: supplierId || null }),
    });
    currentClient = data.client_id;
    $("selection-summary").textContent = `Cliente: ${data.client_id} · Proveedor: ${
      data.supplier_id || "sin validación"
    }`;
  }

  async function settingsView() {
    const cfg = await json("/api/config");
    updateCatalogSyncPanel(cfg);
  }

  function refreshView() {
    if (view === "raw") rawView().catch((e) => toast(e.message));
    if (view === "photos") galleryView().catch((e) => toast(e.message));
    if (view === "history") historyView().catch((e) => toast(e.message));
    if (view === "diagnostics") diagnosticsView().catch((e) => toast(e.message));
    if (view === "settings") settingsView().catch((e) => toast(e.message));
  }

  async function showEventDetail(eventId) {
    if (!eventId) return;
    const params = historySessionId
      ? "?session_id=" + encodeURIComponent(historySessionId)
      : "";
    const sid =
      historySessionId ||
      lastHome?.capture_session_id ||
      lastState?.capture?.capture_session_id ||
      "";
    const e = await json("/api/panel/raw-events/" + encodeURIComponent(eventId) + params);
    const photoUrl =
      e.photo && e.photo.file_name
        ? `/api/media/photos/${encodeURIComponent(sid)}/${encodeURIComponent(e.photo.file_name)}`
        : "";
    $("dialog-title").textContent = "Evento RAW #" + e.sequence;
    $("dialog-content").innerHTML =
      (photoUrl ? `<img id="dialog-photo" alt="Foto">` : `<div class="notice">Fotografía no disponible</div>`) +
      `<div class="details">` +
      [
        ["Código", e.payload_text || e.payload_bytes_b64],
        ["Hora", e.received_at],
        ["Clasificación", e.classification],
        ["Posición", e.position],
        ["Bytes", e.payload_byte_length],
        ["Evento", e.event_id],
      ]
        .map(
          (x) =>
            `<div><div class="label">${x[0]}</div><b>${esc(x[1] ?? "—")}</b></div>`
        )
        .join("") +
      "</div>";
    if (photoUrl) setAuthenticatedImage($("dialog-photo"), photoUrl, photoUrl);
    if (!$("dialog").open) $("dialog").showModal();
  }

  document.addEventListener("click", (ev) => {
    const navBtn = ev.target.closest("[data-nav]");
    if (navBtn) nav(navBtn.dataset.nav);
    const row = ev.target.closest("[data-event]");
    if (row && row.dataset.event) showEventDetail(row.dataset.event).catch((e) => toast(e.message));
    const sess = ev.target.closest("[data-session]");
    if (sess) {
      historySessionId = sess.dataset.session;
      toast("Sesión histórica seleccionada");
      nav("raw");
    }
  });

  $("close-dialog").onclick = () => $("dialog").close();
  $("zoom").onclick = () => {
    const lp = lastHome?.latest_photo;
    if (lp?.event_id) showEventDetail(lp.event_id).catch((e) => toast(e.message));
  };

  ["search", "classfilter", "photofilter"].forEach((id) =>
    $(id).addEventListener(id === "search" ? "input" : "change", () => {
      rawPage = 0;
      rawView().catch(() => {});
    })
  );
  $("raw-prev").onclick = () => {
    rawPage--;
    rawView().catch(() => {});
  };
  $("raw-next").onclick = () => {
    rawPage++;
    rawView().catch(() => {});
  };
  if ($("raw-export"))
    $("raw-export").onclick = async () => {
      const sid =
        historySessionId ||
        lastHome?.capture_session_id ||
        lastState?.capture?.capture_session_id ||
        "";
      if (!sid) return toast("Sin sesión seleccionada");
      const q = "?session_id=" + encodeURIComponent(sid);
      try {
        await downloadAuthenticated("/api/panel/raw-export" + q, "raw-" + sid + ".jsonl");
      } catch (e) {
        toast(String(e.message || e));
      }
    };
  $("gallery-filter").onchange = () => {
    galleryPage = 0;
    galleryView().catch(() => {});
  };
  $("gallery-prev").onclick = () => {
    galleryPage--;
    galleryView().catch(() => {});
  };
  $("gallery-next").onclick = () => {
    galleryPage++;
    galleryView().catch(() => {});
  };
  $("refresh-diag").onclick = () => diagnosticsView().catch((e) => toast(e.message));

  $("aisle").addEventListener("input", () => {
    aisleDirty = true;
  });
  const savedTheme = localStorage.getItem("dinamic_panel_theme");
  if (savedTheme) {
    $("theme").value = savedTheme;
    document.body.classList.toggle("dark", savedTheme === "dark");
  }
  $("theme").onchange = () => {
    const dark = $("theme").value === "dark";
    document.body.classList.toggle("dark", dark);
    localStorage.setItem("dinamic_panel_theme", $("theme").value);
  };

  $("client").onchange = async () => {
    currentInventory = "";
    await loadSuppliers($("client").value, "");
    await loadInventories($("client").value, "");
    await applySelection($("client").value, null);
  };
  $("supplier").onchange = () => applySelection(currentClient, $("supplier").value);
  $("inventory").onchange = async () => {
    if (!$("inventory").value) return;
    await json("/api/inventory-context", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ inventory_id: $("inventory").value }),
    });
    currentInventory = $("inventory").value;
  };

  $("create-inventory").onclick = async () => {
    const name = $("new-inventory").value.trim();
    if (!$("client").value || !name) return toast("Cliente y nombre requeridos");
    const data = await json("/api/inventories/local", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client_id: $("client").value, name }),
    });
    await loadInventories($("client").value, data.inventory_id);
    $("new-inventory").value = "";
    toast("Inventario local creado");
  };

  if ($("catalog-sync-now"))
    $("catalog-sync-now").onclick = async () => {
      const req = ++catalogSyncReqSeq;
      $("catalog-sync-now").disabled = true;
      try {
        const data = await json("/api/catalog/sync", { method: "POST" });
        if (req !== catalogSyncReqSeq) return;
        updateCatalogSyncPanel(data);
        if (data.catalog_sync_ok === false && data.catalog_sync_error) {
          toast("Sync fallida: " + data.catalog_sync_error);
        } else if (data.catalog_sync_partial) {
          toast("Sync parcial: revisá el detalle");
        } else if (data.catalog_sync_skipped) {
          toast("Sync omitida (" + (data.catalog_sync_skip_reason || "—") + ")");
        } else {
          toast("Catálogo actualizado");
          if ($("client").value) await loadInventories($("client").value, currentInventory);
        }
      } catch (e) {
        toast(String(e.message || e));
      } finally {
        if (req === catalogSyncReqSeq && $("catalog-sync-now")) {
          $("catalog-sync-now").disabled = false;
        }
      }
    };

  $("import-config").onclick = async () => {
    const file = $("offline-file").files[0];
    if (!file) return toast("Seleccioná un archivo JSON");
    const form = new FormData();
    form.append("file", file, file.name);
    try {
      const response = await authFetch("/api/config/import", { method: "POST", body: form });
      const data = await response.json();
      if (response.status === 401) throw new Error("panel_unauthorized");
      if (!response.ok) throw new Error(data.message || data.error);
      $("offline-status").textContent = "Importación completada";
      await loadClients(currentClient);
      toast("Configuración importada");
    } catch (e) {
      toast(String(e.message || e));
    }
  };

  if ($("panel-token-save")) $("panel-token-save").onclick = () => savePanelToken();
  if ($("panel-token-clear"))
    $("panel-token-clear").onclick = () => {
      sessionStorage.removeItem(PANEL_TOKEN_KEY);
      if ($("panel-token")) $("panel-token").value = "";
      toast("Token borrado");
    };
  ensurePanelTokenField();

  bindCriticalClick($("capture-start"), async () => {
    if (startInFlight || $("capture-start").disabled) return;
    const aisle = $("aisle").value.trim();
    if (!aisle) return toast("Ingresá el pasillo");
    startInFlight = true;
    bumpHomePollSeq();
    $("capture-start").disabled = true;
    try {
      await json("/api/capture/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          aisle_code: aisle,
          inventory_id: $("inventory").value || null,
        }),
      });
      historySessionId = null;
      toast("Captura iniciada");
      await pollCore();
    } catch (e) {
      toast(String(e.message || e));
    } finally {
      startInFlight = false;
      try {
        await pollCore();
      } catch (_err) {
        /* last-sync pill shows connectivity errors */
      }
    }
  });

  bindCriticalClick($("capture-finish"), () => {
    if (finishDialogOpen || $("capture-finish").disabled) return;
    finishDialogOpen = true;
    $("dialog-title").textContent = "Finalizar captura";
    $("dialog-content").innerHTML =
      "<p>Se cerrará la sesión actual. Las lecturas RAW ya persistidas no se pierden.</p>" +
      '<div class="actions"><button type="button" id="cancel-finish">Cancelar</button>' +
      '<button type="button" id="confirm-finish" class="danger">Finalizar y exportar</button></div>';
    $("dialog").showModal();
    $("cancel-finish").onclick = () => {
      $("dialog").close();
      finishDialogOpen = false;
    };
    $("confirm-finish").onclick = async () => {
      if (finishInFlight) return;
      $("dialog").close();
      finishInFlight = true;
      bumpHomePollSeq();
      $("capture-finish").disabled = true;
      try {
        const data = await json("/api/capture/finish", { method: "POST" });
        const st = data.state || data.capture?.state;
        if (st === "EXPORT_FAILED") toast("Finalizada con error de exportación");
        else toast("Sesión finalizada");
        await pollCore();
      } catch (e) {
        toast(String(e.message || e));
      } finally {
        finishInFlight = false;
        finishDialogOpen = false;
        try {
          await pollCore();
        } catch (_err) {
          /* last-sync pill shows connectivity errors */
        }
      }
    };
    $("dialog").addEventListener(
      "close",
      () => {
        finishDialogOpen = false;
      },
      { once: true }
    );
  });

  bindCriticalClick($("capture-download"), async () => {
    try {
      await downloadAuthenticated("/api/capture/download", "capture-package.zip");
    } catch (e) {
      toast(String(e.message || e));
    }
  });
  bindCriticalClick(
    $("capture-export-retry"),
    async () => {
      await json("/api/capture/export", { method: "POST" });
      toast("Exportación reintentada");
      await pollCore();
    },
    { errorMessage: "No se pudo reintentar la exportación" }
  );
  bindCriticalClick(
    $("capture-upload-retry"),
    async () => {
      await json("/api/capture/upload", { method: "POST" });
      toast("Envío reintentado");
      await pollCore();
    },
    { errorMessage: "No se pudo reintentar el envío" }
  );

  initTouchAndViewport();

  loadClients()
    .then(() => pollCore())
    .catch(() => pollCore());
  setInterval(() => {
    pollCore();
    if (view === "home" && lastHome?.context) {
      $("elapsed").textContent = sessionElapsed(lastHome.context);
    }
  }, 3000);
  setInterval(() => {
    if (view !== "home") refreshView();
  }, 5000);
})();