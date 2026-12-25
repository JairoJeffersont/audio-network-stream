/* Painel administrativo do Audio Network Stream.
 * Sem dependências externas. Comunicação: REST (/api/*) + WebSocket (/ws/admin).
 */
(function () {
  "use strict";

  // ------------------------------------------------------------------ helpers
  function $(selector, root) {
    return (root || document).querySelector(selector);
  }
  function $$(selector, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(selector));
  }
  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }
  function pad2(n) {
    return n < 10 ? "0" + n : String(n);
  }
  function formatDuration(totalSeconds) {
    var s = Math.max(0, Math.floor(totalSeconds));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    var sec = s % 60;
    return h > 0 ? h + ":" + pad2(m) + ":" + pad2(sec) : pad2(m) + ":" + pad2(sec);
  }
  function formatRelativeTime(epochSeconds) {
    if (!epochSeconds) return "";
    var diff = Math.max(0, Date.now() / 1000 - epochSeconds);
    if (diff < 5) return "agora";
    if (diff < 60) return "há " + Math.floor(diff) + " s";
    if (diff < 3600) return "há " + Math.floor(diff / 60) + " min";
    if (diff < 86400) return "há " + Math.floor(diff / 3600) + " h";
    return "há " + Math.floor(diff / 86400) + " d";
  }
  function fmtDb(value) {
    if (value === null || value === undefined || !isFinite(value) || value <= -89.5) return "-∞";
    return (Math.round(value * 10) / 10).toFixed(1);
  }
  function fmtMs(value) {
    if (value === null || value === undefined || !isFinite(value)) return "—";
    if (value >= 100) return Math.round(value) + " ms";
    return (Math.round(value * 10) / 10).toFixed(1) + " ms";
  }
  function fmtKbps(value) {
    if (value === null || value === undefined || !isFinite(value)) return "—";
    return (Math.round(value * 10) / 10).toFixed(1) + " kbps";
  }
  function fmtPercent(value) {
    if (value === null || value === undefined || !isFinite(value)) return "—";
    return (Math.round(value * 10) / 10).toFixed(1).replace(".", ",") + "%";
  }
  function initialsOf(name) {
    var parts = String(name || "").trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return "?";
    var first = parts[0].charAt(0);
    var second = parts.length > 1 ? parts[parts.length - 1].charAt(0) : "";
    return (first + second).toUpperCase();
  }

  var ICON_SPEAKER =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.5h3l5-4v13l-5-4H4a1 1 0 0 1-1-1v-3a1 1 0 0 1 1-1Z"/><path d="M16 8.5a5 5 0 0 1 0 7"/><path d="M18.8 6a8.5 8.5 0 0 1 0 12"/></svg>';
  var ICON_MIC =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2.5" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0"/><path d="M12 18v3.5M8.5 21.5h7"/></svg>';

  // ------------------------------------------------------------------ estado
  var state = {
    ws: null,
    wsRetry: 0,
    wsTimer: null,
    snapshotLoaded: false,
    app: null,
    stream: null,
    clients: [],
    devices: [],
    deviceErrors: {},
    network: null,
    settings: null,
    quality: null,
    fixedProfiles: {},
    logFile: "",
    vu: {
      rms_db: [-90, -90],
      peak_db: [-90, -90],
      channels: 2,
      clipped: false,
      silent: true,
      active: false,
    },
    vuAnim: {
      cur: [0, 0],
      peak: [0, 0],
      holdUntil: [0, 0],
    },
    clientsById: new Map(),
    qualityDirty: false,
    securityDirty: false,
    serverDirty: false,
    busyStart: false,
    busyDevices: false,
    busyDeviceId: null,
    busyQuality: false,
    busySecurity: false,
    busyServer: false,
    busyRefresh: false,
    restarting: false,
    restartPendingPort: null,
    restartPollTimer: null,
    restartPollAttempts: 0,
    lastQrUrl: null,
    interfaceOptionsKey: "",
    copyResetTimer: null,
    customDraft: null,
  };

  // ------------------------------------------------------------------ utilidades UI
  function toast(message, kind, duration) {
    var stack = $("#toast-stack");
    if (!stack) return;
    kind = kind || "info";
    var icons = {
      ok: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5 9.5 17 19 7.5"/></svg>',
      err: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 8v4.5M12 16h.01"/></svg>',
      info: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg>',
    };
    var el = document.createElement("div");
    el.className = "toast toast-" + kind;
    var icon = document.createElement("span");
    icon.className = "toast-icon";
    icon.innerHTML = icons[kind] || icons.info;
    var text = document.createElement("span");
    text.textContent = message;
    el.appendChild(icon);
    el.appendChild(text);
    stack.appendChild(el);
    while (stack.children.length > 4) {
      stack.removeChild(stack.firstElementChild);
    }
    var timeout = duration || (kind === "err" ? 6000 : 4200);
    window.setTimeout(function () {
      el.classList.add("toast-out");
      window.setTimeout(function () {
        if (el.parentNode) el.parentNode.removeChild(el);
      }, 230);
    }, timeout);
  }

  async function api(method, path, body) {
    var options = { method: method, cache: "no-store", headers: {} };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    var response;
    try {
      response = await fetch(path, options);
    } catch (err) {
      throw new Error("Não foi possível falar com o servidor local.");
    }
    var text = await response.text();
    var data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (err) {
        data = null;
      }
    }
    if (!response.ok) {
      var detail = "Erro " + response.status;
      if (data && typeof data.detail === "string") {
        detail = data.detail;
      } else if (data && Array.isArray(data.detail)) {
        detail = data.detail
          .map(function (item) {
            return item && item.msg ? item.msg : JSON.stringify(item);
          })
          .join("; ");
      }
      throw new Error(detail);
    }
    return data;
  }

  // ------------------------------------------------------------------ WebSocket
  function setConn(kind, text) {
    var pill = $("#conn-pill");
    var label = $("#conn-text");
    if (!pill || !label) return;
    label.textContent = text;
    pill.classList.remove("badge-ok", "badge-warn", "badge-neutral");
    if (kind === "ok") pill.classList.add("badge-ok");
    else if (kind === "warn") pill.classList.add("badge-warn");
    else pill.classList.add("badge-neutral");
  }

  function connectAdminWs() {
    if (state.ws && (state.ws.readyState === WebSocket.CONNECTING || state.ws.readyState === WebSocket.OPEN)) {
      return;
    }
    window.clearTimeout(state.wsTimer);
    setConn("neutral", "Conectando…");
    var proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    var ws;
    try {
      ws = new WebSocket(proto + "//" + window.location.host + "/ws/admin");
    } catch (err) {
      scheduleWsReconnect();
      return;
    }
    state.ws = ws;
    ws.onopen = function () {
      if (state.ws !== ws) return;
      state.wsRetry = 0;
      setConn("ok", "Tempo real ativo");
      if (state.restartPendingPort) {
        // Se conseguimos conectar na porta antiga, o servidor foi restaurado nela.
        clearRestartPending("O servidor voltou a responder na porta anterior.");
      } else if (state.restarting) {
        state.restarting = false;
        hideRestartBanner();
      }
    };
    ws.onmessage = function (event) {
      if (state.ws !== ws) return;
      var message;
      try {
        message = JSON.parse(event.data);
      } catch (err) {
        return;
      }
      handleMessage(message);
    };
    ws.onclose = function () {
      if (state.ws !== ws) return;
      state.ws = null;
      onAdminWsClosed();
    };
    ws.onerror = function () {
      try {
        ws.close();
      } catch (err) {
        /* ignora */
      }
    };
  }

  function scheduleWsReconnect(delay) {
    window.clearTimeout(state.wsTimer);
    var wait = delay !== undefined ? delay : Math.min(8000, 800 * Math.pow(2, state.wsRetry));
    state.wsRetry = Math.min(state.wsRetry + 1, 5);
    state.wsTimer = window.setTimeout(connectAdminWs, wait);
  }

  function onAdminWsClosed() {
    if (state.restartPendingPort) {
      setConn("warn", "Servidor reiniciando…");
      return;
    }
    if (state.restarting) {
      setConn("warn", "Reiniciando servidor…");
      scheduleWsReconnect(700);
      return;
    }
    setConn("warn", "Reconectando…");
    scheduleWsReconnect();
  }

  function handleMessage(message) {
    if (!message || typeof message !== "object") return;
    switch (message.type) {
      case "snapshot":
        applySnapshot(message);
        break;
      case "status":
        state.stream = message.stream;
        renderStream();
        renderDevices();
        renderClientsHeader();
        break;
      case "clients":
        state.clients = message.clients || [];
        renderClients();
        renderStream();
        break;
      case "devices":
        state.devices = message.devices || [];
        state.deviceErrors = message.errors || {};
        renderDevices();
        break;
      case "network":
        state.network = message.network;
        renderAccess();
        break;
      case "settings":
        state.settings = message.settings;
        onSettingsChanged(false);
        break;
      case "vu":
        updateVuTarget(message);
        break;
      case "error":
        toast(message.message || "Erro no servidor.", "err");
        break;
      default:
        break;
    }
  }

  function applySnapshot(snapshot) {
    state.app = snapshot.app || {};
    state.stream = snapshot.stream || null;
    state.clients = snapshot.clients || [];
    state.devices = snapshot.devices || [];
    state.deviceErrors = snapshot.device_errors || {};
    state.network = snapshot.network || null;
    state.settings = snapshot.settings || null;
    state.quality = snapshot.quality || null;
    state.fixedProfiles = snapshot.fixed_profiles || {};
    state.logFile = snapshot.log_file || "";
    state.snapshotLoaded = true;
    if (snapshot.vu) updateVuTarget(snapshot.vu);
    state.qualityDirty = false;
    state.securityDirty = false;
    state.serverDirty = false;
    if (!state.restartPendingPort && !state.restarting) hideRestartBanner();
    onSettingsChanged(true);
    renderAll();
  }

  function onSettingsChanged(force) {
    syncSettingsForms(force);
    renderStaticSettings();
    renderAccess();
    renderStream();
    renderDevices();
    renderClientsHeader();
    renderQuality(force);
  }

  function renderAll() {
    renderStaticSettings();
    renderStream();
    renderAccess();
    renderDevices();
    renderClients();
    renderQuality(false);
  }

  // ------------------------------------------------------------------ estático
  function renderStaticSettings() {
    var s = state.settings;
    if (!s) return;
    if (state.app) {
      $("#top-version").textContent = "v" + (state.app.version || "—");
      $("#about-version").textContent = state.app.version || "—";
      $("#about-platform").textContent = state.app.platform || "—";
    }
    $("#about-log").textContent = state.logFile || "—";
    var port = (state.network && state.network.port) || (s.server && s.server.port) || 8765;
    $("#nav-port").textContent = port;
    $("#hero-title").textContent = s.station_name || "Audio Network Stream";

    var security = s.security || {};
    var hasPassword = !!security.password_enabled;
    var badge = $("#password-badge");
    badge.textContent = hasPassword ? "Senha ativa" : "Sem senha";
    badge.className = "badge " + (hasPassword ? "badge-ok" : "badge-neutral");
    $("#password-row-title").textContent = hasPassword ? "Senha de acesso ativa" : "Senha de acesso";
    $("#password-row-hint").textContent = hasPassword
      ? "Os ouvintes precisam digitar a senha uma vez por sessão. Você pode alterá-la ou removê-la."
      : "Quando definida, cada ouvinte digita a senha uma vez por sessão antes de ouvir.";
    $("#btn-toggle-password-form").textContent = hasPassword ? "Alterar senha" : "Definir senha";
    $("#password-remove-row").hidden = !hasPassword;
  }

  // ------------------------------------------------------------------ formulários
  function setIfNotDirty(input, value, dirty, force) {
    if (!input) return;
    if (force || !dirty) {
      if (input.type === "checkbox") input.checked = !!value;
      else input.value = value === null || value === undefined ? "" : value;
    }
  }

  function syncSettingsForms(force) {
    var s = state.settings;
    if (!s) return;
    var security = s.security || {};
    setIfNotDirty($("#input-max-clients"), security.max_clients, state.securityDirty, force);
    setIfNotDirty($("#input-ttl"), security.session_ttl_hours, state.securityDirty, force);
    setIfNotDirty($("#input-attempts"), security.auth_attempts_per_minute, state.securityDirty, force);

    var server = s.server || {};
    var audio = s.audio || {};
    setIfNotDirty($("#input-station"), s.station_name, state.serverDirty, force);
    setIfNotDirty($("#input-port"), server.port, state.serverDirty, force);
    setIfNotDirty($("#input-open-browser"), server.open_browser, state.serverDirty, force);
    setIfNotDirty($("#input-resume"), audio.resume_stream_on_start, state.serverDirty, force);
    setIfNotDirty($("#input-vu-preview"), audio.vu_preview_when_idle, state.serverDirty, force);
  }

  // ------------------------------------------------------------------ transmissão
  function renderStream() {
    var stream = state.stream;
    var s = state.settings;
    var badge = $("#stream-state-badge");
    var badgeText = $("#stream-state-text");
    var dot = badge ? badge.querySelector(".dot") : null;
    if (!badge || !badgeText || !dot) return;

    var variant = "badge-neutral";
    var label = "Verificando…";
    var subtitle = "Conectando ao servidor local…";
    var stateName = stream ? stream.state : "";
    if (stream) {
      if (stateName === "live") {
        variant = "badge-live";
        label = "No ar";
        subtitle =
          "Transmitindo em " +
          stream.quality.label +
          " (" +
          stream.quality.bitrate_kbps +
          " kbps, " +
          (stream.quality.channels === 1 ? "mono" : "estéreo") +
          ", " +
          stream.quality.ptime_ms +
          " ms) para " +
          stream.clients +
          (stream.clients === 1 ? " ouvinte." : " ouvintes.");
      } else if (stateName === "reconnecting") {
        variant = "badge-warn";
        label = "Reconectando fonte…";
        subtitle = "A fonte de áudio foi interrompida. Tentando reabrir automaticamente — os ouvintes aguardam.";
      } else if (stateName === "capture_error") {
        variant = "badge-bad";
        label = "Erro na fonte de áudio";
        subtitle = "Não foi possível abrir a fonte de áudio selecionada. Escolha outra fonte ou verifique o sistema de som.";
      } else {
        variant = "badge-neutral";
        label = "Transmissão parada";
        subtitle = "A transmissão está parada. Ninguém recebe áudio agora; ouvintes conectados aguardam o início.";
      }
    }
    badge.className = "badge " + variant;
    badgeText.textContent = label;
    dot.classList.toggle("dot-pulse", stateName === "live" || stateName === "reconnecting");
    $("#hero-subtitle").textContent = subtitle;

    var alertBox = $("#stream-alert");
    var alertText = $("#stream-alert-text");
    var errorMessage = stream && stream.error ? stream.error : "";
    if (stream && errorMessage && (stateName === "capture_error" || stateName === "reconnecting" || stateName === "stopped")) {
      alertBox.hidden = false;
      alertBox.classList.toggle("alert-bad", stateName === "capture_error");
      alertBox.classList.toggle("alert-warn", stateName !== "capture_error");
      alertText.textContent =
        stateName === "stopped" ? "Aviso da fonte de áudio: " + errorMessage : "Detalhe: " + errorMessage;
    } else {
      alertBox.hidden = true;
    }

    var streaming = !!(stream && stream.streaming);
    var btnStart = $("#btn-start");
    var btnStop = $("#btn-stop");
    var spinner = $("#stream-spinner");
    btnStart.hidden = streaming;
    btnStop.hidden = !streaming;
    btnStart.disabled = !state.snapshotLoaded || state.busyStart;
    btnStop.disabled = !state.snapshotLoaded || state.busyStart;
    spinner.hidden = !state.busyStart;

    var deviceName = stream && stream.device ? stream.device.name : null;
    $("#fact-device").textContent = deviceName || "Nenhuma fonte selecionada";
    if (stream && stream.quality) {
      $("#fact-quality").textContent =
        stream.quality.label +
        " · " +
        stream.quality.bitrate_kbps +
        " kbps " +
        (stream.quality.channels === 1 ? "mono" : "estéreo");
    } else {
      $("#fact-quality").textContent = "—";
    }
    var clientCount = state.clients.length;
    if (stream && typeof stream.clients === "number" && !state.clients.length) clientCount = stream.clients;
    $("#fact-clients").textContent = String(clientCount);

    // Timer "no ar há"
    var timer = $("#onair-timer");
    if (streaming && stream && stream.started_at) {
      timer.hidden = false;
      updateOnAirTimer();
    } else {
      timer.hidden = true;
    }
  }

  function updateOnAirTimer() {
    var stream = state.stream;
    var el = $("#onair-elapsed");
    if (!el || !stream || !stream.started_at || !stream.streaming) return;
    var elapsed = Date.now() / 1000 - stream.started_at;
    el.textContent = formatDuration(elapsed);
  }

  async function startStream() {
    if (state.busyStart) return;
    state.busyStart = true;
    renderStream();
    try {
      var result = await api("POST", "/api/stream/start", {});
      if (result && result.stream) state.stream = result.stream;
      if (result && result.ok) {
        toast("Transmissão iniciada.", "ok");
      } else {
        toast((result && result.error) || "Não foi possível iniciar a transmissão.", "err", 7000);
      }
    } catch (err) {
      toast(err.message, "err", 7000);
    } finally {
      state.busyStart = false;
      renderStream();
      renderDevices();
    }
  }

  async function stopStream() {
    if (state.busyStart) return;
    state.busyStart = true;
    renderStream();
    try {
      var result = await api("POST", "/api/stream/stop", {});
      if (result && result.stream) state.stream = result.stream;
      toast("Transmissão interrompida. Os ouvintes aguardam o próximo início.", "info");
    } catch (err) {
      toast(err.message, "err", 7000);
    } finally {
      state.busyStart = false;
      renderStream();
      renderDevices();
    }
  }

  // ------------------------------------------------------------------ acesso / QR
  function kindLabel(kind) {
    if (kind === "wifi") return "Wi-Fi";
    if (kind === "ethernet") return "Ethernet";
    if (kind === "virtual") return "virtual";
    return "outra";
  }

  function renderAccess() {
    var net = state.network;
    var s = state.settings;
    var port = (net && net.port) || (s && s.server && s.server.port) || 8765;
    var url = net && net.url ? net.url : null;

    $("#nav-port").textContent = port;
    $("#access-port").textContent = port;
    $("#access-admin-url").textContent = "http://localhost:" + port + "/admin";
    $("#access-local-url").textContent = "http://localhost:" + port + "/client";
    $("#access-url").textContent = url || "Sem endereço de rede disponível";

    var copyBtn = $("#btn-copy-url");
    copyBtn.disabled = !url;

    var qrFrame = $("#qr-frame");
    var qrImg = $("#qr-image");
    var qrEmpty = $("#qr-empty");
    if (url) {
      qrFrame.hidden = false;
      qrEmpty.hidden = true;
      if (state.lastQrUrl !== url) {
        state.lastQrUrl = url;
        qrImg.src = "/api/qr.svg?u=" + encodeURIComponent(url) + "&t=" + Date.now();
      }
    } else {
      qrFrame.hidden = true;
      qrEmpty.hidden = false;
      state.lastQrUrl = null;
      qrImg.removeAttribute("src");
    }

    var select = $("#select-interface");
    var interfaces = (net && net.interfaces) || [];
    var current = (s && s.network && s.network.interface) || "";
    var options = [{ value: "", label: "Automático (recomendado)" }];
    interfaces.forEach(function (item) {
      options.push({
        value: item.name,
        label: item.name + " — " + item.ip + (item.is_recommended ? " · recomendada" : ""),
      });
    });
    if (current && !interfaces.some(function (item) { return item.name === current; })) {
      options.push({ value: current, label: current + " — indisponível" });
    }
    var key = options.map(function (o) { return o.value + "|" + o.label; }).join("||");
    if (state.interfaceOptionsKey !== key) {
      state.interfaceOptionsKey = key;
      var focused = document.activeElement === select;
      select.replaceChildren();
      options.forEach(function (opt) {
        var el = document.createElement("option");
        el.value = opt.value;
        el.textContent = opt.label;
        select.appendChild(el);
      });
      select.value = current;
      if (focused) select.blur();
    } else if (document.activeElement !== select) {
      select.value = current;
    }

    var hint = $("#interface-hint");
    if (net && net.selected) {
      hint.textContent = net.manual
        ? "Seleção manual: " + net.selected.name + " (" + net.selected.ip + ")."
        : "Selecionada automaticamente: " + net.selected.name + " (" + net.selected.ip + ") — " + kindLabel(net.selected.kind) + ".";
    } else {
      hint.textContent = "Nenhuma interface de rede ativa com endereço IPv4 foi encontrada.";
    }
  }

  async function changeInterface() {
    var select = $("#select-interface");
    var value = select.value;
    select.disabled = true;
    try {
      var result = await api("PUT", "/api/settings/network", { interface: value });
      if (result && result.settings) state.settings = result.settings;
      if (result && result.network) state.network = result.network;
      state.interfaceOptionsKey = "";
      renderAccess();
      toast("Interface de rede atualizada.", "ok");
    } catch (err) {
      toast(err.message, "err", 6000);
      state.interfaceOptionsKey = "";
      renderAccess();
    } finally {
      select.disabled = false;
    }
  }

  async function copyUrl() {
    var url = $("#access-url").textContent;
    if (!url || url.indexOf("http") !== 0) return;
    var copied = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(url);
        copied = true;
      }
    } catch (err) {
      copied = false;
    }
    if (!copied) {
      try {
        var area = document.createElement("textarea");
        area.value = url;
        area.setAttribute("readonly", "readonly");
        area.className = "visually-hidden";
        document.body.appendChild(area);
        area.select();
        copied = document.execCommand("copy");
        document.body.removeChild(area);
      } catch (err) {
        copied = false;
      }
    }
    if (copied) {
      var label = $("#btn-copy-label");
      label.textContent = "Copiado!";
      window.clearTimeout(state.copyResetTimer);
      state.copyResetTimer = window.setTimeout(function () {
        label.textContent = "Copiar endereço";
      }, 1800);
      toast("Endereço copiado para a área de transferência.", "ok");
    } else {
      toast("Não foi possível copiar automaticamente. Selecione o endereço manualmente.", "err");
    }
  }

  // ------------------------------------------------------------------ fontes
  function backendLabel(backend) {
    if (backend === "pulse") return "PulseAudio/PipeWire";
    if (backend === "portaudio") return "PortAudio";
    if (backend === "wasapi-loopback") return "WASAPI Loopback";
    return backend || "áudio";
  }

  function buildDeviceCard(device, selectedId) {
    var template = $("#device-template");
    var card = template.content.firstElementChild.cloneNode(true);
    card.dataset.deviceId = device.id;
    var selected = device.id === selectedId;
    card.classList.toggle("is-selected", selected);
    card.setAttribute("aria-pressed", selected ? "true" : "false");
    card.disabled = state.busyDevices || !!state.busyDeviceId;
    var icon = card.querySelector('[data-field="icon"]');
    icon.innerHTML = device.kind === "loopback" ? ICON_SPEAKER : ICON_MIC;
    card.querySelector('[data-field="name"]').textContent = device.name;
    var meta = backendLabel(device.backend);
    if (device.description) meta += " · " + device.description;
    var metaEl = card.querySelector('[data-field="meta"]');
    metaEl.textContent = meta;
    metaEl.title = meta;
    var badges = card.querySelector('[data-field="badges"]');
    if (device.is_default) {
      var def = document.createElement("span");
      def.className = "badge badge-info";
      def.textContent = "Padrão";
      badges.appendChild(def);
    }
    if (selected) {
      var sel = document.createElement("span");
      sel.className = "badge badge-accent";
      sel.textContent = state.busyDeviceId === device.id ? "Trocando…" : "Selecionada";
      badges.appendChild(sel);
    }
    return card;
  }

  function renderDevices() {
    var devices = state.devices || [];
    var selectedId = state.stream && state.stream.device ? state.stream.device.id : "";
    var loopback = [];
    var inputs = [];
    devices.forEach(function (device) {
      if (device.kind === "loopback") loopback.push(device);
      else inputs.push(device);
    });

    var loopList = $("#devices-loopback");
    var inputList = $("#devices-input");
    loopList.replaceChildren.apply(loopList, loopback.map(function (d) { return buildDeviceCard(d, selectedId); }));
    inputList.replaceChildren.apply(inputList, inputs.map(function (d) { return buildDeviceCard(d, selectedId); }));
    $("#group-loopback").hidden = loopback.length === 0;
    $("#group-input").hidden = inputs.length === 0;
    $("#devices-empty").hidden = devices.length > 0;

    var errorsBox = $("#devices-errors");
    var entries = Object.keys(state.deviceErrors || {}).map(function (key) {
      return backendLabel(key) + ": " + state.deviceErrors[key];
    });
    if (entries.length) {
      errorsBox.hidden = false;
      errorsBox.textContent = "Falha ao listar algumas fontes — " + entries.join(" · ");
    } else {
      errorsBox.hidden = true;
    }
  }

  async function selectDevice(deviceId) {
    if (!deviceId || state.busyDeviceId) return;
    var selectedId = state.stream && state.stream.device ? state.stream.device.id : "";
    if (deviceId === selectedId) return;
    state.busyDeviceId = deviceId;
    renderDevices();
    try {
      var result = await api("PUT", "/api/settings/audio", { device_id: deviceId });
      if (result && result.settings) state.settings = result.settings;
      if (result && result.stream) state.stream = result.stream;
      var device = state.devices.filter(function (d) { return d.id === deviceId; })[0];
      var name = device ? device.name : "selecionada";
      if (result && result.ok === false) {
        toast("Não foi possível abrir '" + name + "': " + (result.error || "erro desconhecido"), "err", 7000);
      } else {
        toast("Fonte de áudio alterada para '" + name + "'.", "ok");
      }
    } catch (err) {
      toast(err.message, "err", 7000);
    } finally {
      state.busyDeviceId = null;
      renderDevices();
      renderStream();
    }
  }

  async function refreshDevices() {
    if (state.busyRefresh) return;
    state.busyRefresh = true;
    var btn = $("#btn-refresh-devices");
    btn.disabled = true;
    try {
      var result = await api("POST", "/api/devices/refresh", {});
      if (result) {
        if (Array.isArray(result.devices)) state.devices = result.devices;
        state.deviceErrors = result.errors || {};
      }
      renderDevices();
      toast("Lista de fontes atualizada.", "ok");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      state.busyRefresh = false;
      btn.disabled = false;
    }
  }

  // ------------------------------------------------------------------ clientes
  var CLIENT_STATES = {
    negotiating: { text: "Negociando", cls: "badge-info" },
    connected: { text: "Conectado", cls: "badge-ok" },
    disconnected: { text: "Instável", cls: "badge-warn" },
    failed: { text: "Falhou", cls: "badge-bad" },
    closed: { text: "Encerrado", cls: "badge-neutral" },
  };
  var QUALITY_BADGES = {
    excellent: { text: "Excelente", cls: "badge-ok" },
    good: { text: "Boa", cls: "badge-ok" },
    fair: { text: "Regular", cls: "badge-warn" },
    poor: { text: "Ruim", cls: "badge-bad" },
    unknown: { text: "—", cls: "badge-neutral" },
  };
  var DEVICE_TYPES = { desktop: "Computador", mobile: "Celular", tablet: "Tablet" };

  function renderClientsHeader() {
    var count = (state.clients || []).length;
    $("#clients-count").textContent = count;
    var navBadge = $("#nav-clients-count");
    navBadge.textContent = count;
    navBadge.hidden = count === 0;
    var maxClients = state.settings && state.settings.security ? state.settings.security.max_clients : null;
    $("#clients-limit-badge").textContent = maxClients ? "Limite: " + maxClients : "Limite: —";
  }

  function buildClientRow(client) {
    var template = $("#client-row-template");
    var row = template.content.firstElementChild.cloneNode(true);
    row.dataset.clientId = client.id;
    row._els = {};
    $$("[data-field]", row).forEach(function (el) {
      row._els[el.dataset.field] = el;
    });
    return row;
  }

  function updateClientRow(row, client) {
    var els = row._els;
    var metrics = client.metrics || {};
    els.avatar.textContent = initialsOf(client.name);
    els.name.textContent = client.name || "Dispositivo";
    var since = client.connected_at || client.created_at;
    els.meta.textContent = (client.ip || "?") + (since ? " · " + formatRelativeTime(since) : "");

    els.browser.textContent = client.browser || "Navegador";
    els.device_type.textContent =
      (DEVICE_TYPES[client.device_type] || "Dispositivo") + (client.os ? " · " + client.os : "");

    var st = CLIENT_STATES[client.state] || { text: client.state || "—", cls: "badge-neutral" };
    els.state.className = "badge " + st.cls;
    els.state_text.textContent = st.text;
    var dot = els.state.querySelector(".dot");
    if (dot) dot.classList.toggle("dot-pulse", client.state === "connected" && !!client.playing);
    if (client.state === "connected") els.playing.textContent = client.playing ? "Reproduzindo" : "Pausado";
    else if (client.state === "negotiating") els.playing.textContent = "Estabelecendo áudio…";
    else els.playing.textContent = "";

    els.rtt.textContent = fmtMs(metrics.rtt_ms);
    els.bitrate.textContent = fmtKbps(metrics.bitrate_kbps);
    els.loss.textContent = fmtPercent(metrics.loss_percent);
    els.jitter.textContent = fmtMs(metrics.jitter_ms);
    var q = QUALITY_BADGES[metrics.quality] || QUALITY_BADGES.unknown;
    els.quality.textContent = q.text;
    els.quality.className = "badge " + q.cls;

    row.title =
      "Sessão " +
      client.id +
      " · " +
      (client.stream_quality && client.stream_quality.label ? client.stream_quality.label : "—");
  }

  function renderClients() {
    var clients = state.clients || [];
    renderClientsHeader();
    var wrap = $("#clients-table-wrap");
    var empty = $("#clients-empty");
    var tbody = $("#clients-body");
    wrap.hidden = clients.length === 0;
    empty.hidden = clients.length > 0;
    var seen = new Set();
    clients.forEach(function (client) {
      seen.add(client.id);
      var row = state.clientsById.get(client.id);
      if (!row) {
        row = buildClientRow(client);
        state.clientsById.set(client.id, row);
        tbody.appendChild(row);
      }
      updateClientRow(row, client);
    });
    Array.from(state.clientsById.keys()).forEach(function (id) {
      if (!seen.has(id)) {
        var oldRow = state.clientsById.get(id);
        if (oldRow && oldRow.parentNode) oldRow.parentNode.removeChild(oldRow);
        state.clientsById.delete(id);
      }
    });
    // Botões de desconectar refletem o estado de carregamento
    $$('button[data-action="disconnect"]', tbody).forEach(function (btn) {
      if (btn.dataset.busy === "1") btn.disabled = true;
    });
  }

  async function disconnectClient(clientId, button) {
    if (!clientId || (button && button.dataset.busy === "1")) return;
    if (button) {
      button.dataset.busy = "1";
      button.disabled = true;
      button.textContent = "Desconectando…";
    }
    try {
      await api("POST", "/api/clients/" + encodeURIComponent(clientId) + "/disconnect", {});
      toast("Ouvinte desconectado.", "ok");
    } catch (err) {
      toast(err.message, "err");
      if (button) {
        delete button.dataset.busy;
        button.disabled = false;
        button.textContent = "Desconectar";
      }
    }
  }

  // ------------------------------------------------------------------ qualidade
  var profileCards = [];

  function setCustomInputs(custom) {
    custom = custom || {};
    var bitrate = clamp(parseInt(custom.bitrate_kbps, 10) || 96, 16, 256);
    $("#custom-bitrate-range").value = String(bitrate);
    $("#custom-bitrate").value = String(bitrate);
    $("#custom-channels").value = String(custom.channels === 1 ? 1 : 2);
    var ptime = [10, 20, 40].indexOf(parseInt(custom.ptime_ms, 10)) >= 0 ? parseInt(custom.ptime_ms, 10) : 20;
    $("#custom-ptime").value = String(ptime);
    $("#custom-fec").checked = custom.fec !== false;
    var buffer = clamp(parseInt(custom.playback_buffer_ms, 10) || 0, 0, 500);
    $("#custom-buffer").value = String(buffer);
    $("#custom-buffer-out").textContent = buffer + " ms";
  }

  function readCustomInputs() {
    var bitrate = clamp(parseInt($("#custom-bitrate").value, 10) || 64, 16, 256);
    var channels = parseInt($("#custom-channels").value, 10) === 1 ? 1 : 2;
    var ptime = parseInt($("#custom-ptime").value, 10);
    if ([10, 20, 40].indexOf(ptime) < 0) ptime = 20;
    var buffer = clamp(parseInt($("#custom-buffer").value, 10) || 0, 0, 500);
    return {
      bitrate_kbps: bitrate,
      channels: channels,
      ptime_ms: ptime,
      fec: $("#custom-fec").checked,
      playback_buffer_ms: buffer,
    };
  }

  function updateCustomEstimate() {
    var custom = readCustomInputs();
    var kbps = Math.round(custom.bitrate_kbps * 1.08 + 4);
    $("#custom-estimate").textContent = "~" + kbps + " kbps";
    $("#custom-buffer-out").textContent = custom.playback_buffer_ms + " ms";
  }

  function setDirtyFlag(dirty) {
    state.qualityDirty = !!dirty;
    $("#quality-dirty").hidden = !dirty;
  }

  function selectedProfile() {
    var checked = $('#profile-grid input[name="quality-profile"]:checked');
    return checked ? checked.value : "balanced";
  }

  function updateCustomPanelVisibility() {
    $("#custom-panel").hidden = selectedProfile() !== "custom";
  }

  function markQualityDirty(selectCustom) {
    if (selectCustom) {
      $$('#profile-grid input[name="quality-profile"]').forEach(function (input) {
        input.checked = input.value === "custom";
      });
      $$("#profile-grid .profile-card").forEach(function (card) {
        card.classList.toggle("is-selected", card.dataset.profile === "custom");
      });
    } else {
      var current = selectedProfile();
      $$("#profile-grid .profile-card").forEach(function (card) {
        card.classList.toggle("is-selected", card.dataset.profile === current);
      });
    }
    updateCustomPanelVisibility();
    updateCustomEstimate();
    setDirtyFlag(true);
  }

  function renderQuality(force) {
    if (!state.settings) return;
    var q = state.settings.quality || {};
    if (force || !state.qualityDirty) {
      var profile = q.profile || "balanced";
      $$('#profile-grid input[name="quality-profile"]').forEach(function (input) {
        input.checked = input.value === profile;
      });
      $$("#profile-grid .profile-card").forEach(function (card) {
        card.classList.toggle("is-selected", card.dataset.profile === profile);
      });
      setCustomInputs(q.custom || {});
      setDirtyFlag(false);
      updateCustomPanelVisibility();
    }
    updateCustomEstimate();
    var current = state.quality;
    $("#quality-current").textContent = current
      ? current.label + " · " + current.bitrate_kbps + " kbps " + (current.channels === 1 ? "mono" : "estéreo") + " · " + current.ptime_ms + " ms"
      : "—";
  }

  async function applyQuality() {
    if (state.busyQuality) return;
    var profile = selectedProfile();
    var custom = readCustomInputs();
    if (profile === "custom") {
      if (custom.bitrate_kbps < 16 || custom.bitrate_kbps > 256) {
        toast("O bitrate deve estar entre 16 e 256 kbps.", "err");
        return;
      }
      if (custom.playback_buffer_ms < 0 || custom.playback_buffer_ms > 500) {
        toast("O buffer de reprodução deve estar entre 0 e 500 ms.", "err");
        return;
      }
    }
    state.busyQuality = true;
    var btn = $("#btn-apply-quality");
    btn.disabled = true;
    try {
      var result = await api("PUT", "/api/settings/quality", { profile: profile, custom: custom });
      if (result) {
        if (result.settings) state.settings = result.settings;
        if (result.quality) state.quality = result.quality;
        if (result.stream) state.stream = result.stream;
      }
      setDirtyFlag(false);
      if (result && result.ok === false) {
        toast("Qualidade salva, mas a fonte de áudio falhou: " + (result.error || "erro desconhecido"), "err", 7000);
      } else {
        var message = "Qualidade aplicada: " + (result && result.quality ? result.quality.label : profile) + ".";
        if (result && result.closed_sessions) {
          message += " " + result.closed_sessions + " ouvinte(s) vão reconectar automaticamente.";
        }
        toast(message, "ok", 5000);
      }
      renderQuality(true);
      renderStream();
    } catch (err) {
      toast(err.message, "err", 7000);
    } finally {
      state.busyQuality = false;
      btn.disabled = false;
    }
  }

  // ------------------------------------------------------------------ segurança
  function showPasswordForm(show) {
    var form = $("#password-form");
    form.hidden = !show;
    $("#security-error").textContent = "";
    if (show) {
      $("#input-password").value = "";
      $("#input-password-confirm").value = "";
      $("#input-password").focus();
    }
  }

  async function saveSecurity(event) {
    if (event) event.preventDefault();
    if (state.busySecurity) return;
    var errorEl = $("#security-error");
    errorEl.textContent = "";
    var payload = {};
    var passwordFormVisible = !$("#password-form").hidden;
    if (passwordFormVisible) {
      var password = $("#input-password").value;
      var confirm = $("#input-password-confirm").value;
      if (password.length < 4) {
        errorEl.textContent = "A senha deve ter pelo menos 4 caracteres.";
        return;
      }
      if (password !== confirm) {
        errorEl.textContent = "A confirmação da senha não confere.";
        return;
      }
      payload.new_password = password;
    }
    payload.max_clients = parseInt($("#input-max-clients").value, 10);
    payload.session_ttl_hours = parseInt($("#input-ttl").value, 10);
    payload.auth_attempts_per_minute = parseInt($("#input-attempts").value, 10);
    if (!(payload.max_clients >= 1 && payload.max_clients <= 64)) {
      errorEl.textContent = "O máximo de ouvintes deve estar entre 1 e 64.";
      return;
    }
    if (!(payload.session_ttl_hours >= 1 && payload.session_ttl_hours <= 168)) {
      errorEl.textContent = "A validade da sessão deve estar entre 1 e 168 horas.";
      return;
    }
    if (!(payload.auth_attempts_per_minute >= 1 && payload.auth_attempts_per_minute <= 60)) {
      errorEl.textContent = "As tentativas de senha devem estar entre 1 e 60 por minuto.";
      return;
    }
    state.busySecurity = true;
    var btn = $("#btn-save-security");
    btn.disabled = true;
    try {
      var result = await api("PUT", "/api/settings/security", payload);
      if (result && result.settings) state.settings = result.settings;
      state.securityDirty = false;
      showPasswordForm(false);
      syncSettingsForms(true);
      renderStaticSettings();
      renderClientsHeader();
      renderQuality(false);
      if (payload.new_password) {
        toast("Senha de acesso atualizada. Ouvintes conectados foram desconectados para autenticar novamente.", "ok", 6000);
      } else {
        toast("Configurações de segurança salvas.", "ok");
      }
    } catch (err) {
      errorEl.textContent = err.message;
      toast(err.message, "err", 6000);
    } finally {
      state.busySecurity = false;
      btn.disabled = false;
    }
  }

  async function removePassword() {
    if (state.busySecurity) return;
    state.busySecurity = true;
    try {
      var result = await api("PUT", "/api/settings/security", { remove_password: true });
      if (result && result.settings) state.settings = result.settings;
      state.securityDirty = false;
      showPasswordForm(false);
      syncSettingsForms(true);
      renderStaticSettings();
      toast("Senha removida. O acesso dos ouvintes está livre novamente.", "ok");
    } catch (err) {
      toast(err.message, "err", 6000);
    } finally {
      state.busySecurity = false;
    }
  }

  // ------------------------------------------------------------------ servidor
  function showRestartBanner(text, linkUrl, linkVisible) {
    $("#restart-banner").hidden = false;
    $("#restart-banner-text").textContent = text;
    var link = $("#restart-banner-link");
    if (linkUrl) {
      link.href = linkUrl;
      link.hidden = !linkVisible;
    } else {
      link.hidden = true;
    }
  }

  function hideRestartBanner() {
    $("#restart-banner").hidden = true;
    $("#restart-banner-link").hidden = true;
  }

  function clearRestartPending(message) {
    window.clearInterval(state.restartPollTimer);
    state.restartPollTimer = null;
    state.restartPendingPort = null;
    state.restarting = false;
    hideRestartBanner();
    if (message) toast(message, "info", 5000);
  }

  function startPortChangeWatch(newPort) {
    window.clearInterval(state.restartPollTimer);
    state.restartPendingPort = newPort;
    state.restartPollAttempts = 0;
    state.restartPollTimer = window.setInterval(pollPortChange, 1200);
    window.setTimeout(pollPortChange, 500);
  }

  async function fetchWithTimeout(url, options, timeoutMs) {
    var controller = new AbortController();
    var timer = window.setTimeout(function () { controller.abort(); }, timeoutMs);
    try {
      return await fetch(url, Object.assign({ cache: "no-store", signal: controller.signal }, options || {}));
    } finally {
      window.clearTimeout(timer);
    }
  }

  async function pollPortChange() {
    if (!state.restartPendingPort) return;
    state.restartPollAttempts += 1;
    var newPort = state.restartPendingPort;
    // O servidor voltou na porta antiga (rollback)?
    try {
      var oldResp = await fetchWithTimeout("/api/public", {}, 1200);
      if (oldResp && oldResp.ok) {
        clearRestartPending("A porta " + newPort + " não pôde ser usada; o servidor foi restaurado na porta anterior.");
        connectAdminWs();
        return;
      }
    } catch (err) {
      /* servidor antigo ainda fora do ar: normal durante o reinício */
    }
    // O servidor novo já responde na nova porta?
    try {
      await fetchWithTimeout("http://localhost:" + newPort + "/api/public", { mode: "no-cors" }, 1200);
      showRestartBanner(
        "Servidor ativo na nova porta " + newPort + ". Abra o painel no novo endereço para continuar.",
        "http://localhost:" + newPort + "/admin",
        true
      );
    } catch (err) {
      /* ainda reiniciando */
    }
    if (state.restartPollAttempts > 25 && state.restartPendingPort) {
      window.clearInterval(state.restartPollTimer);
      state.restartPollTimer = null;
      showRestartBanner(
        "O servidor não respondeu na porta " + newPort + " nem na anterior. Verifique o aplicativo e tente abrir o painel novamente.",
        null,
        false
      );
    }
  }

  async function saveServer(event) {
    if (event) event.preventDefault();
    if (state.busyServer) return;
    var errorEl = $("#server-error");
    errorEl.textContent = "";
    var station = $("#input-station").value.trim();
    if (!station) {
      errorEl.textContent = "O nome da transmissão não pode ficar vazio.";
      return;
    }
    var port = parseInt($("#input-port").value, 10);
    if (!(port >= 1024 && port <= 65535)) {
      errorEl.textContent = "A porta HTTP deve estar entre 1024 e 65535.";
      return;
    }
    var payload = {
      station_name: station,
      port: port,
      open_browser: $("#input-open-browser").checked,
    };
    var audioPayload = {
      vu_preview_when_idle: $("#input-vu-preview").checked,
      resume_stream_on_start: $("#input-resume").checked,
    };
    state.busyServer = true;
    var btn = $("#btn-save-server");
    btn.disabled = true;
    try {
      var result = await api("PUT", "/api/settings/server", payload);
      if (result && result.settings) state.settings = result.settings;
      var audioResult = await api("PUT", "/api/settings/audio", audioPayload);
      if (audioResult && audioResult.settings) state.settings = audioResult.settings;
      if (audioResult && audioResult.stream) state.stream = audioResult.stream;
      state.serverDirty = false;
      syncSettingsForms(true);
      renderStaticSettings();
      renderAccess();
      renderStream();
      if (result && result.restart_required) {
        toast("Configurações salvas. O servidor está reiniciando na porta " + port + "…", "info", 6000);
        showRestartBanner(
          "Reiniciando o servidor na porta " + port + "…",
          "http://localhost:" + port + "/admin",
          false
        );
        setConn("warn", "Servidor reiniciando…");
        startPortChangeWatch(port);
      } else {
        toast("Configurações do servidor salvas.", "ok");
      }
    } catch (err) {
      errorEl.textContent = err.message;
      toast(err.message, "err", 6000);
    } finally {
      state.busyServer = false;
      btn.disabled = false;
    }
  }

  async function restartServer() {
    if (state.busyServer) return;
    state.busyServer = true;
    var btn = $("#btn-restart-server");
    btn.disabled = true;
    try {
      await api("POST", "/api/server/restart", {});
      state.restarting = true;
      setConn("warn", "Reiniciando servidor…");
      showRestartBanner("Reiniciando o servidor… O painel reconecta automaticamente.", null, false);
      toast("Reiniciando o servidor…", "info");
    } catch (err) {
      toast(err.message, "err", 6000);
    } finally {
      state.busyServer = false;
      btn.disabled = false;
    }
  }

  // ------------------------------------------------------------------ VU Meter
  function dbToPct(db) {
    if (db === null || db === undefined || !isFinite(db)) return 0;
    if (db <= -60) return 0;
    if (db >= 0) return 100;
    return ((db + 60) / 60) * 100;
  }

  function updateVuTarget(message) {
    state.vu.rms_db = Array.isArray(message.rms_db) ? message.rms_db : state.vu.rms_db;
    state.vu.peak_db = Array.isArray(message.peak_db) ? message.peak_db : state.vu.peak_db;
    state.vu.channels = message.channels || state.vu.channels;
    state.vu.clipped = !!message.clipped;
    state.vu.silent = !!message.silent;
    state.vu.active = !!message.active;

    var active = state.vu.active && !state.vu.silent;
    var clip = $("#vu-clip");
    var idle = $("#vu-idle");
    clip.hidden = !(state.vu.active && state.vu.clipped);
    idle.hidden = state.vu.active;
    var l = state.vu.rms_db[0];
    var r = state.vu.rms_db[1];
    $("#vu-val-l").textContent = active ? fmtDb(l) + " dB" : "-∞";
    $("#vu-val-r").textContent = active ? fmtDb(r) + " dB" : "-∞";
    var rmsMax = Math.max(l === undefined ? -90 : l, r === undefined ? -90 : r);
    var peakMax = Math.max(
      state.vu.peak_db[0] === undefined ? -90 : state.vu.peak_db[0],
      state.vu.peak_db[1] === undefined ? -90 : state.vu.peak_db[1]
    );
    $("#vu-rms").textContent = active ? fmtDb(rmsMax) : "-∞";
    $("#vu-pk").textContent = active ? fmtDb(peakMax) : "-∞";
  }

  function vuFrame(timestamp) {
    var vu = state.vu;
    var anim = state.vuAnim;
    var active = vu.active && !vu.silent;
    var covers = [$("#vu-cover-l"), $("#vu-cover-r")];
    var peaks = [$("#vu-peak-l"), $("#vu-peak-r")];
    for (var i = 0; i < 2; i += 1) {
      var targetDb = active ? vu.rms_db[i] : -90;
      var target = dbToPct(targetDb);
      var current = anim.cur[i];
      if (target > current) current += (target - current) * 0.55;
      else current += (target - current) * 0.16;
      if (current < 0.15) current = 0;
      anim.cur[i] = current;
      if (covers[i]) covers[i].style.width = (100 - current).toFixed(2) + "%";

      var peakTarget = active ? dbToPct(vu.peak_db[i]) : 0;
      if (peakTarget >= anim.peak[i]) {
        anim.peak[i] = peakTarget;
        anim.holdUntil[i] = timestamp + 900;
      } else if (timestamp > anim.holdUntil[i]) {
        anim.peak[i] = Math.max(current, anim.peak[i] - 0.85);
      }
      if (peaks[i]) {
        peaks[i].style.left = clamp(anim.peak[i], 0, 100).toFixed(2) + "%";
        peaks[i].style.opacity = anim.peak[i] > 0.5 ? "0.95" : "0";
      }
    }
    window.requestAnimationFrame(vuFrame);
  }

  // ------------------------------------------------------------------ scrollspy
  var navLinks = [];
  function initScrollSpy() {
    navLinks = $$(".side-nav .nav-link");
    var sections = navLinks
      .map(function (link) {
        var id = link.getAttribute("data-nav");
        var section = document.getElementById(id);
        return section ? { id: id, el: section, link: link } : null;
      })
      .filter(Boolean);
    if (!sections.length) return;
    var ticking = false;
    function update() {
      ticking = false;
      var marker = 150;
      var activeId = sections[0].id;
      sections.forEach(function (section) {
        var rect = section.el.getBoundingClientRect();
        if (rect.top <= marker) activeId = section.id;
      });
      if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4) {
        activeId = sections[sections.length - 1].id;
      }
      sections.forEach(function (section) {
        section.link.classList.toggle("is-active", section.id === activeId);
      });
    }
    function onScroll() {
      if (!ticking) {
        ticking = true;
        window.requestAnimationFrame(update);
      }
    }
    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll);
    sections.forEach(function (section) {
      section.link.addEventListener("click", function () {
        sections.forEach(function (other) {
          other.link.classList.toggle("is-active", other.id === section.id);
        });
      });
    });
    update();
  }

  // ------------------------------------------------------------------ eventos
  function bindEvents() {
    $("#btn-start").addEventListener("click", startStream);
    $("#btn-stop").addEventListener("click", stopStream);
    $("#btn-copy-url").addEventListener("click", copyUrl);
    $("#select-interface").addEventListener("change", changeInterface);
    $("#btn-refresh-devices").addEventListener("click", refreshDevices);

    $("#devices-container").addEventListener("click", function (event) {
      var card = event.target.closest(".device-card");
      if (!card || card.disabled) return;
      selectDevice(card.dataset.deviceId);
    });

    $("#clients-body").addEventListener("click", function (event) {
      var button = event.target.closest('button[data-action="disconnect"]');
      if (!button) return;
      var row = button.closest("tr[data-client-id]");
      if (!row) return;
      disconnectClient(row.dataset.clientId, button);
    });

    // Qualidade
    $("#profile-grid").addEventListener("change", function (event) {
      if (event.target && event.target.name === "quality-profile") {
        markQualityDirty(false);
      }
    });
    ["custom-bitrate-range", "custom-bitrate", "custom-channels", "custom-ptime", "custom-buffer", "custom-fec"].forEach(
      function (id) {
        var el = document.getElementById(id);
        if (!el) return;
        var handler = function () {
          if (id === "custom-bitrate-range") {
            $("#custom-bitrate").value = el.value;
          } else if (id === "custom-bitrate") {
            var val = parseInt(el.value, 10);
            if (isFinite(val)) $("#custom-bitrate-range").value = String(clamp(val, 16, 256));
          }
          markQualityDirty(true);
        };
        el.addEventListener("input", handler);
        el.addEventListener("change", handler);
      }
    );
    $("#btn-apply-quality").addEventListener("click", applyQuality);
    profileCards = $$("#profile-grid .profile-card");

    // Segurança
    $("#form-security").addEventListener("submit", saveSecurity);
    $("#form-security").addEventListener("input", function () {
      state.securityDirty = true;
    });
    $("#btn-toggle-password-form").addEventListener("click", function () {
      showPasswordForm($("#password-form").hidden);
    });
    $("#btn-cancel-password").addEventListener("click", function () {
      showPasswordForm(false);
    });
    $("#btn-remove-password").addEventListener("click", removePassword);

    // Servidor
    $("#form-server").addEventListener("submit", saveServer);
    $("#form-server").addEventListener("input", function () {
      state.serverDirty = true;
    });
    $("#btn-restart-server").addEventListener("click", restartServer);
  }

  // ------------------------------------------------------------------ início
  function init() {
    bindEvents();
    initScrollSpy();
    renderStaticSettings();
    renderStream();
    renderAccess();
    renderDevices();
    renderClients();
    renderQuality(true);
    connectAdminWs();
    window.setInterval(updateOnAirTimer, 1000);
    window.requestAnimationFrame(vuFrame);
    // Watchdog: se o WebSocket caiu sem evento (raro), garante a reconexão.
    window.setInterval(function () {
      if (!state.ws && !state.restartPendingPort && document.visibilityState === "visible") {
        connectAdminWs();
      }
    }, 7000);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible" && !state.ws && !state.restartPendingPort) {
        connectAdminWs();
      }
      if (document.visibilityState === "visible") updateOnAirTimer();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
