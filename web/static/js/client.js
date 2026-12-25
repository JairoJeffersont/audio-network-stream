/* Player do ouvinte — Audio Network Stream.
 *
 * Fluxo resumido:
 *  - o usuário toca no botão principal (gesto obrigatório para liberar o som);
 *  - o player abre /ws/signal, envia uma oferta WebRTC recvonly e aplica a resposta;
 *  - o áudio recebido alimenta o <audio> e um AnalyserNode (VU local medido no navegador);
 *  - métricas reais chegam do transmissor pelo próprio WebSocket ("stats");
 *  - quedas, transmissão pausada, limite de ouvintes e reinício do servidor são
 *    tratados com reconexão automática; "removido pelo transmissor" e senha têm
 *    tratamento próprio.
 */
(function () {
  "use strict";

  // ------------------------------------------------------------------ helpers
  function $(selector, root) {
    return (root || document).querySelector(selector);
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
  function readStorage(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (err) {
      return null;
    }
  }
  function writeStorage(key, value) {
    try {
      if (value === null || value === undefined) window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, String(value));
    } catch (err) {
      /* armazenamento indisponível: mantém apenas em memória */
    }
  }

  var STORAGE = {
    token: "ans.authToken",
    volume: "ans.volume",
    muted: "ans.muted",
    wake: "ans.wakeLock",
    name: "ans.deviceName"
  };
  var QUALITY_TEXT = {
    excellent: "Excelente",
    good: "Boa",
    fair: "Regular",
    poor: "Ruim",
    unknown: "—"
  };
  var REASON_TEXT = {
    stream_stopped: "A transmissão foi parada pelo transmissor.",
    limit_reached: "O limite de ouvintes simultâneos foi atingido.",
    settings_changed: "O transmissor alterou as configurações de áudio.",
    server_restart: "O transmissor está reiniciando.",
    server_shutdown: "O transmissor foi encerrado.",
    connection_failed: "A conexão de áudio falhou.",
    connection_lost: "A conexão de áudio foi perdida.",
    idle_timeout: "A sessão ficou inativa por muito tempo.",
    auth_changed: "A senha de acesso foi alterada pelo transmissor.",
    removed: "Você foi desconectado pelo transmissor.",
    busy: "Muitas conexões sendo negociadas ao mesmo tempo."
  };

  var ICON_INFO =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg>';
  var ICON_WARN =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3.5 2.8 19.2a1.2 1.2 0 0 0 1 1.8h16.4a1.2 1.2 0 0 0 1-1.8Z"/><path d="M12 10v4.2M12 17.2h.01"/></svg>';
  var ICON_BAD =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/></svg>';
  var ICON_OK =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8.2 12.4 2.6 2.6 5-5.2"/></svg>';

  // -------------------------------------------------------------------- estado
  var el = {};
  var state = {
    // informações públicas do transmissor
    publicInfo: null,
    authRequired: false,
    streaming: false,
    streamState: "stopped",
    maxClients: 0,

    // fase do player: idle | connecting | waiting | connected | reconnecting | blocked | attention
    phase: "idle",
    desired: false, // o usuário quer ouvir (habilita reconexão automática)
    gen: 0, // geração da tentativa de conexão atual (descarta eventos antigos)
    streamPaused: false, // transmissor pausou mantendo a sessão aberta

    // credenciais
    token: readStorage(STORAGE.token),
    pendingStartAfterAuth: false,

    // conexão
    ws: null,
    pc: null,
    sessionId: "",
    config: null,
    localCandidates: 0,
    lastMessageAt: 0,
    lastDisconnected: null,
    lastRejected: null,
    reconnectAttempt: 0,
    reconnectTimer: null,
    reconnectReason: "",
    waitingForStream: false,

    // temporizadores
    pingTimer: null,
    watchdogTimer: null,
    timerHandle: null,
    sessionStart: 0,
    elapsedBase: 0,

    // áudio
    audioGraphReady: false,
    audioGraphFailed: false,
    audioCtx: null,
    tapSource: null,
    audioTapStream: null,
    splitter: null,
    analyserL: null,
    analyserR: null,
    silentGain: null,
    bufferL: null,
    bufferR: null,
    audioUnlocked: false,
    pendingAutoplay: false,
    audioPausedBySystem: false,
    tearingDown: false,

    // preferências locais
    volume: clamp(parseInt(readStorage(STORAGE.volume), 10) || 100, 0, 100),
    muted: readStorage(STORAGE.muted) === "1",
    wakeEnabled: readStorage(STORAGE.wake) === "1",
    wakeLock: null,

    // PWA
    deferredPrompt: null,
    isStandalone: false,

    // VU
    vuVisible: false,
    vuRaf: null,
    vuLastText: 0,
    vu: {
      level: [0, 0],
      peak: [0, 0],
      holdUntil: [0, 0],
      clipUntil: 0,
      rmsDb: [-90, -90],
      peakDb: [-90, -90],
      channels: 2
    },

    // ouvintes / métricas
    listeners: 0,
    pollHandle: null,
    pollBusy: false,
    pollLast: 0,
    visibilityHandler: null,

    // senha
    authBusy: false,
    modalOpen: false,
    modalFocusBefore: null
  };

  function cacheElements() {
    var ids = [
      "player-card", "station-title", "station-meta", "live-badge", "live-badge-dot",
      "live-badge-text", "btn-play", "icon-play", "icon-stop", "play-spinner",
      "status-title", "status-detail", "status-alert", "status-alert-text", "btn-retry",
      "chip-quality", "chip-timer", "player-vu", "vu-clip", "vu-row-l", "vu-row-r",
      "vu-label-l", "vu-label-r", "vu-cover-l", "vu-cover-r", "vu-peak-l", "vu-peak-r",
      "vu-val-l", "vu-val-r", "vu-rms", "vu-pk", "vu-hint", "btn-mute", "volume",
      "volume-value", "audio", "quality-badge", "metric-rtt", "metric-bitrate",
      "metric-loss", "metric-jitter", "conn-quality", "conn-buffer", "conn-session",
      "wake-row", "toggle-wake", "install-row", "btn-install", "btn-install-card",
      "bg-note-main", "password-modal", "password-modal-title", "password-modal-text",
      "password-form", "password-input", "password-error", "btn-password-cancel",
      "btn-password-submit", "toast-stack"
    ];
    ids.forEach(function (id) {
      el[id.replace(/-([a-z])/g, function (_m, c) {
        return c.toUpperCase();
      })] = document.getElementById(id);
    });
  }

  // -------------------------------------------------------------------- toasts
  function toast(message, kind) {
    if (!el.toastStack) return;
    var node = document.createElement("div");
    node.className = "toast toast-" + (kind || "info");
    node.setAttribute("role", kind === "err" ? "alert" : "status");
    var icon = kind === "ok" ? ICON_OK : kind === "err" ? ICON_BAD : ICON_INFO;
    node.innerHTML = icon + "<span></span>";
    node.querySelector("span").textContent = message;
    el.toastStack.appendChild(node);
    window.setTimeout(function () {
      node.classList.add("toast-out");
      window.setTimeout(function () {
        if (node.parentNode) node.parentNode.removeChild(node);
      }, 240);
    }, 4200);
  }

  // ------------------------------------------------------------- interface (UI)
  function setBadge(kind, text) {
    if (!el.liveBadge) return;
    var cls = "badge ";
    var pulse = false;
    if (kind === "live") {
      cls += "badge-live";
      pulse = true;
    } else if (kind === "connecting" || kind === "reconnecting") {
      cls += "badge-warn";
      pulse = true;
    } else if (kind === "attention") {
      cls += "badge-warn";
    } else if (kind === "blocked") {
      cls += "badge-bad";
    } else {
      cls += "badge-neutral";
    }
    el.liveBadge.className = cls;
    el.liveBadgeDot.className = "dot" + (pulse ? " dot-pulse" : "");
    el.liveBadgeText.textContent = text;
  }

  function setPlayButton(mode, label) {
    if (!el.btnPlay) return;
    el.btnPlay.dataset.mode = mode;
    el.btnPlay.setAttribute(
      "aria-label",
      label || (mode === "stop" ? "Parar de ouvir" : mode === "busy" ? "Cancelar conexão" : "Ouvir transmissão")
    );
  }

  function setPlayerClasses(playing, attention) {
    if (!el.playerCard) return;
    el.playerCard.classList.toggle("is-playing", !!playing);
    el.playerCard.classList.toggle("is-attention", !!attention);
  }

  function setStatus(title, detail, alert) {
    if (el.statusTitle) el.statusTitle.textContent = title;
    if (el.statusDetail) el.statusDetail.textContent = detail || "";
    var box = el.statusAlert;
    if (!box) return;
    if (!alert) {
      box.hidden = true;
      return;
    }
    var tone = alert.tone || "info";
    box.className = "alert alert-" + tone + " status-alert";
    box.hidden = false;
    // O ícone varia conforme o tom do aviso (o texto e o botão são preservados).
    var oldIcon = box.querySelector("svg");
    if (oldIcon) {
      var tmp = document.createElement("span");
      tmp.innerHTML = tone === "bad" ? ICON_BAD : tone === "warn" ? ICON_WARN : ICON_INFO;
      oldIcon.parentNode.replaceChild(tmp.firstChild, oldIcon);
    }
    el.statusAlertText.textContent = alert.text || "";
    el.btnRetry.hidden = !alert.retry;
  }

  function setQualityChip(descriptor) {
    if (!el.chipQuality) return;
    if (!descriptor) {
      el.chipQuality.textContent = "Qualidade —";
      return;
    }
    var parts = [descriptor.label || "Personalizada"];
    if (descriptor.bitrate_kbps) parts.push(descriptor.bitrate_kbps + " kbps");
    if (descriptor.channels) parts.push(descriptor.channels === 1 ? "mono" : "estéreo");
    el.chipQuality.textContent = parts.join(" · ");
    el.chipQuality.title =
      "Perfil " + (descriptor.label || "") + ": Opus " + (descriptor.bitrate_kbps || "?") + " kbps, " +
      (descriptor.ptime_ms || "?") + " ms por pacote" + (descriptor.fec ? ", com FEC" : "");
  }

  function setStationTitle(name) {
    var title = (name || "").trim() || "Audio Network Stream";
    if (el.stationTitle) el.stationTitle.textContent = title;
    document.title =
      title.toLowerCase() === "audio network stream"
        ? "Ouvir — Audio Network Stream"
        : title + " — Audio Network Stream";
    updateMediaMetadata();
  }

  function describePublicMeta(info) {
    if (!info) return "";
    var stream = info.stream || {};
    var q = stream.quality || {};
    var parts = [];
    if (stream.streaming) {
      parts.push("Transmissão ao vivo");
      if (q.label) parts.push("perfil " + q.label);
      if (q.bitrate_kbps) parts.push(q.bitrate_kbps + " kbps");
      if (q.channels) parts.push(q.channels === 1 ? "mono" : "estéreo");
    } else {
      parts.push("Transmissão parada no transmissor");
    }
    return parts.join(" · ");
  }

  function updateMetrics(metrics) {
    if (!metrics) return;
    el.metricRtt.textContent = fmtMs(metrics.rtt_ms);
    el.metricBitrate.textContent = fmtKbps(metrics.bitrate_kbps);
    el.metricLoss.textContent = fmtPercent(metrics.loss_percent);
    el.metricJitter.textContent = fmtMs(metrics.jitter_ms);
    var q = metrics.quality || "unknown";
    el.connQuality.textContent = QUALITY_TEXT[q] || "—";
    if (el.qualityBadge) {
      var cls = "badge ";
      if (q === "excellent") cls += "badge-ok";
      else if (q === "good") cls += "badge-accent";
      else if (q === "fair") cls += "badge-warn";
      else if (q === "poor") cls += "badge-bad";
      else cls += "badge-neutral";
      el.qualityBadge.className = cls;
      el.qualityBadge.textContent =
        q === "unknown"
          ? "Aguardando métricas"
          : "Qualidade da conexão: " + (QUALITY_TEXT[q] || q);
    }
  }

  function resetMetrics() {
    el.metricRtt.textContent = "—";
    el.metricBitrate.textContent = "—";
    el.metricLoss.textContent = "—";
    el.metricJitter.textContent = "—";
    el.connQuality.textContent = "—";
    el.connSession.textContent = "—";
    el.qualityBadge.className = "badge badge-neutral";
    el.qualityBadge.textContent = "Sem conexão";
    if (state.config && state.config.playback_buffer_ms) {
      el.connBuffer.textContent = state.config.playback_buffer_ms + " ms";
    } else {
      el.connBuffer.textContent = "—";
    }
  }

  // -------------------------------------------------------------- métricas de sessão
  function updateQualityFromConfig(config) {
    if (!config) return;
    if (config.quality) setQualityChip(config.quality);
    if (config.playback_buffer_ms) el.connBuffer.textContent = config.playback_buffer_ms + " ms";
    if (config.quality && config.quality.channels) {
      state.vu.channels = config.quality.channels === 1 ? 1 : 2;
      applyVuChannels();
    }
  }

  // ----------------------------------------------------------- áudio e volume
  function applyVolume() {
    state.volume = clamp(Math.round(state.volume), 0, 100);
    el.volume.value = String(state.volume);
    // A reprodução fica a cargo do próprio elemento <audio>; o grafo Web Audio
    // é apenas uma "derivação" silenciosa usada para medir o nível recebido.
    el.audio.volume = state.volume / 100;
    el.audio.muted = !!state.muted;
    el.volumeValue.textContent = state.muted ? "Mudo" : state.volume + "%";
    el.btnMute.setAttribute("aria-pressed", state.muted ? "true" : "false");
    el.btnMute.setAttribute("aria-label", state.muted ? "Reativar som" : "Silenciar");
    el.btnMute.title = state.muted ? "Reativar som" : "Silenciar";
  }

  function toggleMute() {
    state.muted = !state.muted;
    writeStorage(STORAGE.muted, state.muted ? "1" : "0");
    applyVolume();
  }

  function resumeAudioContext() {
    if (!state.audioCtx) return;
    if (state.audioCtx.state === "suspended" && typeof state.audioCtx.resume === "function") {
      try {
        var p = state.audioCtx.resume();
        if (p && typeof p.catch === "function") p.catch(function () {});
      } catch (err) {
        /* contexto será retomado no próximo gesto */
      }
    }
  }

  /** Cria (uma única vez, dentro de um gesto do usuário) o grafo de medição:
   *  cada fluxo remoto é ligado a um splitter -> 2 analisadores -> ganho 0.
   *  O som audível continua sendo reproduzido pelo elemento <audio>. */
  function ensureAudioGraph() {
    if (state.audioGraphReady) {
      resumeAudioContext();
      return true;
    }
    if (state.audioGraphFailed) return false;
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) {
      state.audioGraphFailed = true;
      if (el.vuHint) {
        el.vuHint.textContent =
          "Este navegador não permite medir o nível do áudio recebido; a reprodução continua normalmente.";
      }
      return false;
    }
    try {
      var ctx = new Ctx();
      var splitter = ctx.createChannelSplitter(2);

      var anL = ctx.createAnalyser();
      anL.fftSize = 2048;
      anL.smoothingTimeConstant = 0.2;
      anL.minDecibels = -100;
      anL.maxDecibels = 0;
      var anR = ctx.createAnalyser();
      anR.fftSize = 2048;
      anR.smoothingTimeConstant = 0.2;
      anR.minDecibels = -100;
      anR.maxDecibels = 0;
      splitter.connect(anL, 0);
      splitter.connect(anR, 1);

      var silent = ctx.createGain();
      silent.gain.value = 0;
      anL.connect(silent);
      anR.connect(silent);
      silent.connect(ctx.destination);

      state.audioCtx = ctx;
      state.splitter = splitter;
      state.analyserL = anL;
      state.analyserR = anR;
      state.silentGain = silent;
      state.bufferL = new Float32Array(anL.fftSize);
      state.bufferR = new Float32Array(anR.fftSize);
      state.audioGraphReady = true;
      resumeAudioContext();
      return true;
    } catch (err) {
      state.audioGraphFailed = true;
      state.audioGraphReady = false;
      if (el.vuHint) {
        el.vuHint.textContent =
          "Não foi possível medir o nível do áudio neste navegador; a reprodução continua normalmente.";
      }
      return false;
    }
  }

  /** Conecta o fluxo remoto recebido ao medidor (sem duplicar o som). */
  function attachAudioTap(stream) {
    detachAudioTap();
    if (!stream || !ensureAudioGraph() || !state.audioCtx || !state.splitter) return;
    try {
      // createMediaStreamSource funciona com fluxos WebRTC; createMediaElementSource
      // não entrega amostras de um MediaStream em vários navegadores.
      var source = state.audioCtx.createMediaStreamSource(stream);
      source.connect(state.splitter);
      state.tapSource = source;
      state.audioTapStream = stream;
      resumeAudioContext();
    } catch (err) {
      if (el.vuHint) {
        el.vuHint.textContent =
          "Não foi possível medir o nível do áudio neste navegador; a reprodução continua normalmente.";
      }
    }
  }

  function detachAudioTap() {
    var source = state.tapSource;
    state.tapSource = null;
    state.audioTapStream = null;
    if (!source) return;
    try {
      source.disconnect();
    } catch (err) {
      /* já desconectado */
    }
  }

  // ---------------------------------------------------------------- VU local
  function levelToDb(level) {
    if (level <= 0.2) return -Infinity;
    return (level / 100) * 60 - 60;
  }

  function applyVuChannels() {
    var mono = state.vu.channels === 1;
    if (el.vuRowR) el.vuRowR.hidden = mono;
    if (el.vuLabelL) el.vuLabelL.textContent = mono ? "M" : "L";
    if (mono) {
      state.vu.level[1] = 0;
      state.vu.peak[1] = 0;
      if (el.vuCoverR) el.vuCoverR.style.width = "100%";
      if (el.vuPeakR) el.vuPeakR.style.opacity = "0";
      if (el.vuValR) el.vuValR.textContent = "-∞";
    }
  }

  function resetVuDisplay() {
    state.vu.level = [0, 0];
    state.vu.peak = [0, 0];
    state.vu.holdUntil = [0, 0];
    state.vu.clipUntil = 0;
    ["vuCoverL", "vuCoverR"].forEach(function (key) {
      if (el[key]) el[key].style.width = "100%";
    });
    ["vuPeakL", "vuPeakR"].forEach(function (key) {
      if (el[key]) el[key].style.opacity = "0";
    });
    ["vuValL", "vuValR"].forEach(function (key) {
      if (el[key]) el[key].textContent = "-∞";
    });
    if (el.vuRms) el.vuRms.textContent = "-∞";
    if (el.vuPk) el.vuPk.textContent = "-∞";
    if (el.vuClip) el.vuClip.hidden = true;
  }

  function measureBuffer(buffer) {
    var rms = 0;
    var peak = 0;
    for (var i = 0; i < buffer.length; i += 1) {
      var v = buffer[i];
      rms += v * v;
      var a = v < 0 ? -v : v;
      if (a > peak) peak = a;
    }
    rms = Math.sqrt(rms / buffer.length);
    var rmsDb = rms > 0.000001 ? 20 * Math.log10(rms) : -120;
    var peakDb = peak > 0.000001 ? 20 * Math.log10(peak) : -120;
    return {
      rmsDb: Math.max(-90, Math.min(0, rmsDb)),
      peakDb: Math.max(-90, Math.min(0, peakDb))
    };
  }

  function startVu() {
    if (!state.audioGraphReady) return;
    state.vuVisible = true;
    if (state.vuRaf === null) {
      state.vuRaf = window.requestAnimationFrame(vuFrame);
    }
  }

  function stopVu() {
    // O loop se encerra sozinho quando os níveis decaem até zero.
    state.vuVisible = false;
  }

  function vuFrame(timestamp) {
    state.vuRaf = null;
    var now = timestamp || (window.performance ? window.performance.now() : Date.now());
    var vu = state.vu;
    var active =
      state.vuVisible &&
      state.audioGraphReady &&
      !!state.tapSource &&
      state.phase === "connected" &&
      !state.streamPaused &&
      el.audio &&
      !el.audio.paused &&
      !el.audio.ended;

    if (active) {
      try {
        state.analyserL.getFloatTimeDomainData(state.bufferL);
        var l = measureBuffer(state.bufferL);
        var r = l;
        if (vu.channels === 2 && state.analyserR && state.bufferR) {
          state.analyserR.getFloatTimeDomainData(state.bufferR);
          r = measureBuffer(state.bufferR);
        }
        var measured = [l, r];
        for (var c = 0; c < 2; c += 1) {
          var m = measured[c];
          var target = clamp((m.rmsDb + 60) / 60, 0, 1) * 100;
          // Ataque rápido e queda suave, como num VU de pico programável.
          vu.level[c] = target > vu.level[c] ? target : vu.level[c] + (target - vu.level[c]) * 0.16;
          var peakFrac = clamp((m.peakDb + 60) / 60, 0, 1) * 100;
          if (peakFrac >= vu.peak[c] || now > vu.holdUntil[c]) {
            vu.peak[c] = peakFrac;
            vu.holdUntil[c] = now + 1400;
          }
          if (m.peakDb >= -0.5) vu.clipUntil = now + 1500;
        }
      } catch (err) {
        stopVu();
      }
    } else {
      for (var d = 0; d < 2; d += 1) {
        vu.level[d] *= 0.82;
        if (vu.level[d] < 0.15) vu.level[d] = 0;
        vu.peak[d] *= 0.9;
        if (vu.peak[d] < 0.15) vu.peak[d] = 0;
      }
    }

    // Peaks caem depois do tempo de retenção.
    for (var p = 0; p < 2; p += 1) {
      if (now > vu.holdUntil[p] && vu.peak[p] > vu.level[p]) {
        vu.peak[p] = Math.max(vu.level[p], vu.peak[p] - 1.4);
      }
    }

    for (var ch = 0; ch < 2; ch += 1) {
      var suffix = ch === 0 ? "L" : "R";
      var cover = el["vuCover" + suffix];
      var peakEl = el["vuPeak" + suffix];
      if (cover) cover.style.width = (100 - clamp(vu.level[ch], 0, 100)).toFixed(1) + "%";
      if (peakEl) {
        peakEl.style.left = clamp(vu.peak[ch], 0, 100).toFixed(1) + "%";
        peakEl.style.opacity = vu.peak[ch] > 1 ? "1" : "0";
      }
    }

    var showClip = now < vu.clipUntil;
    if (el.vuClip && el.vuClip.hidden === showClip) el.vuClip.hidden = !showClip;

    // Rótulos numéricos a ~10 Hz para não sobrecarregar o layout.
    if (now - state.vuLastText >= 100) {
      state.vuLastText = now;
      var dbL = levelToDb(vu.level[0]);
      var dbR = vu.channels === 2 ? levelToDb(vu.level[1]) : -Infinity;
      if (el.vuValL) el.vuValL.textContent = fmtDb(dbL);
      if (el.vuValR) el.vuValR.textContent = fmtDb(dbR);
      if (el.vuRms) el.vuRms.textContent = fmtDb(Math.max(dbL, dbR));
      var pkL = clamp(vu.peak[0], 0, 100);
      var pkR = vu.channels === 2 ? clamp(vu.peak[1], 0, 100) : 0;
      var pkDb = pkL <= 0.2 && pkR <= 0.2 ? -Infinity : levelToDb(Math.max(pkL, pkR));
      if (el.vuPk) el.vuPk.textContent = fmtDb(pkDb);
    }

    var settled = vu.level[0] < 0.15 && vu.level[1] < 0.15 && vu.peak[0] < 0.15 && vu.peak[1] < 0.15;
    if (active || !settled) {
      state.vuRaf = window.requestAnimationFrame(vuFrame);
    } else {
      state.vuLastText = 0;
      if (el.vuClip) el.vuClip.hidden = true;
    }
  }

  // ------------------------------------------------- Media Session / reprodução
  function updateMediaMetadata() {
    if (!("mediaSession" in navigator) || typeof window.MediaMetadata !== "function") return;
    try {
      var title = (el.stationTitle && el.stationTitle.textContent) || "Audio Network Stream";
      navigator.mediaSession.metadata = new window.MediaMetadata({
        title: title,
        artist: "Audio Network Stream",
        album: "Transmissão ao vivo na rede local"
      });
    } catch (err) {
      /* Media Session indisponível */
    }
  }

  function setMediaPlaybackState(value) {
    if (!("mediaSession" in navigator)) return;
    try {
      navigator.mediaSession.playbackState = value;
    } catch (err) {
      /* ignorado */
    }
  }

  function setupMediaSession() {
    try {
      if (navigator.audioSession && "type" in navigator.audioSession) {
        navigator.audioSession.type = "playback";
      }
    } catch (err) {
      /* recurso opcional (iOS) */
    }
    if (!("mediaSession" in navigator)) return;
    try {
      navigator.mediaSession.setActionHandler("play", function () {
        if (state.pendingAutoplay) resumeAudio();
        else if (!state.desired) startListening();
      });
      navigator.mediaSession.setActionHandler("pause", function () {
        stopListening();
      });
      navigator.mediaSession.setActionHandler("stop", function () {
        stopListening();
      });
    } catch (err) {
      /* alguns navegadores aceitam apenas parte das ações */
    }
  }

  function onAudioPlaying() {
    if (!state.desired || state.phase === "blocked") return;
    resumeAudioContext();
    state.pendingAutoplay = false;
    state.audioPausedBySystem = false;
    state.phase = "connected";
    state.reconnectAttempt = 0;
    if (!state.sessionStart) state.sessionStart = Date.now();
    startTimer();
    setPlayButton("stop");
    setPlayerClasses(true, false);
    sendSignal({ type: "state", playing: true });
    if (!state.streamPaused) {
      setBadge("live", "Ao vivo");
      setMediaPlaybackState("playing");
      setStatus("Reproduzindo ao vivo", "O áudio está tocando neste dispositivo. Você pode trocar de aba ou minimizar a janela.", null);
    } else {
      setBadge("attention", "Pausada");
      setMediaPlaybackState("paused");
      setStatus(
        "Transmissão pausada",
        "O transmissor parou a transmissão. Você continua conectado e o áudio volta automaticamente quando ela for retomada.",
        { tone: "info", text: "Aguardando o transmissor retomar…", retry: false }
      );
    }
    startVu();
    if (state.wakeEnabled) requestWakeLock();
    renderStationMeta();
  }

  function setAutoplayAttention(detail) {
    state.pendingAutoplay = true;
    setPlayButton("play", "Toque para ouvir");
    setPlayerClasses(false, true);
    setBadge("attention", "Toque para ouvir");
    setStatus(
      "Toque para ouvir",
      detail || "O navegador bloqueou a reprodução automática. Toque no botão para liberar o som neste dispositivo.",
      null
    );
    setMediaPlaybackState("paused");
  }

  /** Tenta iniciar/retomar o som do elemento <audio>. */
  function tryPlayAudio() {
    if (!el.audio.srcObject) return;
    resumeAudioContext();
    var attempt;
    try {
      attempt = el.audio.play();
    } catch (err) {
      setAutoplayAttention();
      return;
    }
    if (attempt && typeof attempt.catch === "function") {
      attempt.catch(function (err) {
        if (!state.pendingAutoplay && state.phase === "blocked") return;
        if (err && (err.name === "NotAllowedError" || err.name === "AbortError")) {
          setAutoplayAttention();
        } else if (err && err.name !== "AbortError") {
          setAutoplayAttention();
          toast("Não foi possível iniciar o som. Toque no botão para tentar novamente.", "err");
        }
      });
    }
  }

  /** Chamado pelo botão quando o navegador pediu um novo gesto. */
  function resumeAudio() {
    if (!el.audio.srcObject) return;
    ensureAudioGraph();
    state.audioUnlocked = true;
    tryPlayAudio();
  }

  // ------------------------------------------------------------- Wake Lock
  async function requestWakeLock() {
    if (!state.wakeEnabled || !("wakeLock" in navigator)) return;
    if (state.wakeLock || state.phase !== "connected" || document.visibilityState !== "visible") return;
    try {
      var lock = await navigator.wakeLock.request("screen");
      state.wakeLock = lock;
      lock.addEventListener("release", function () {
        if (state.wakeLock === lock) state.wakeLock = null;
      });
    } catch (err) {
      toast("Não foi possível manter a tela ligada neste dispositivo.", "err");
    }
  }

  async function releaseWakeLock() {
    var lock = state.wakeLock;
    state.wakeLock = null;
    if (!lock) return;
    try {
      await lock.release();
    } catch (err) {
      /* já liberado */
    }
  }

  function updateWakeRow() {
    if (!el.wakeRow) return;
    var supported = "wakeLock" in navigator;
    el.wakeRow.hidden = !supported;
    if (el.toggleWake) el.toggleWake.checked = !!state.wakeEnabled;
  }

  // ------------------------------------------------------------- PWA / instalação
  function updateInstallUi() {
    var show = !!state.deferredPrompt && !state.isStandalone;
    if (el.btnInstall) el.btnInstall.hidden = !show;
    if (el.installRow) el.installRow.hidden = !show;
  }

  async function promptInstall() {
    var evt = state.deferredPrompt;
    if (!evt) return;
    state.deferredPrompt = null;
    updateInstallUi();
    try {
      await evt.prompt();
      var choice = await evt.userChoice;
      if (choice && choice.outcome === "accepted") toast("Instalando o aplicativo…", "ok");
    } catch (err) {
      toast("Não foi possível abrir a instalação do aplicativo.", "err");
    }
  }

  function setupInstall() {
    try {
      state.isStandalone =
        (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) ||
        window.navigator.standalone === true;
    } catch (err) {
      state.isStandalone = false;
    }
    updateInstallUi();
    window.addEventListener("beforeinstallprompt", function (event) {
      event.preventDefault();
      state.deferredPrompt = event;
      updateInstallUi();
    });
    window.addEventListener("appinstalled", function () {
      state.deferredPrompt = null;
      updateInstallUi();
      toast("Aplicativo instalado.", "ok");
    });
    if (el.btnInstall) el.btnInstall.addEventListener("click", promptInstall);
    if (el.btnInstallCard) el.btnInstallCard.addEventListener("click", promptInstall);
  }

  function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    // O service worker guarda o shell do player para abrir mesmo com a rede oscilando.
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js").catch(function () {
        /* sem HTTPS/localhost o registro é recusado pelo navegador: o player funciona normalmente */
      });
    });
  }

  // ------------------------------------------------------------ timer de sessão
  function resetTimer() {
    if (state.timerHandle) {
      window.clearInterval(state.timerHandle);
      state.timerHandle = null;
    }
    state.sessionStart = 0;
    if (el.chipTimer) el.chipTimer.textContent = "00:00";
  }

  function startTimer() {
    if (state.timerHandle) return;
    var tick = function () {
      if (!state.sessionStart) return;
      var secs = (Date.now() - state.sessionStart) / 1000;
      if (el.chipTimer) el.chipTimer.textContent = formatDuration(secs);
    };
    tick();
    state.timerHandle = window.setInterval(tick, 500);
  }

  // -------------------------------------------------------------- senha/acesso
  function clearToken() {
    state.token = null;
    writeStorage(STORAGE.token, null);
  }

  function setPasswordBusy(busy) {
    state.authBusy = !!busy;
    el.btnPasswordSubmit.disabled = !!busy;
    el.passwordInput.disabled = !!busy;
    el.btnPasswordCancel.disabled = !!busy;
    el.btnPasswordSubmit.textContent = busy ? "Verificando…" : "Entrar e ouvir";
    el.passwordModal.setAttribute("aria-busy", busy ? "true" : "false");
  }

  function openPasswordModal(mode, message) {
    if (state.modalOpen) return;
    state.modalOpen = true;
    state.modalFocusBefore = document.activeElement;
    el.passwordError.textContent = "";
    el.passwordInput.value = "";
    setPasswordBusy(false);
    if (mode === "changed") {
      el.passwordModalTitle.textContent = "Nova senha necessária";
      el.passwordModalText.textContent =
        message ||
        "O transmissor alterou a senha de acesso. Digite a nova senha para continuar ouvindo.";
    } else {
      el.passwordModalTitle.textContent = "Transmissão protegida";
      el.passwordModalText.textContent =
        message || "Digite a senha de acesso informada pelo transmissor deste computador.";
    }
    el.passwordModal.hidden = false;
    window.setTimeout(function () {
      try {
        el.passwordInput.focus();
      } catch (err) {
        /* ignorado */
      }
    }, 40);
  }

  function closePasswordModal() {
    if (!state.modalOpen) return;
    state.modalOpen = false;
    el.passwordModal.hidden = true;
    el.passwordError.textContent = "";
    setPasswordBusy(false);
    try {
      if (state.modalFocusBefore && typeof state.modalFocusBefore.focus === "function") {
        state.modalFocusBefore.focus();
      }
    } catch (err) {
      /* ignorado */
    }
  }

  function showAccessRequiredState(message) {
    state.phase = "attention";
    state.desired = false;
    state.pendingAutoplay = false;
    setPlayButton("play");
    setPlayerClasses(false, false);
    setBadge("attention", "Acesso necessário");
    setStatus(
      "Acesso necessário",
      message || "Esta transmissão está protegida por senha. Toque em ouvir para digitar a senha.",
      null
    );
    resetMetrics();
    resetTimer();
  }

  function cancelPasswordModal() {
    if (state.authBusy) return;
    state.pendingStartAfterAuth = false;
    closePasswordModal();
    if (!state.desired) showAccessRequiredState();
  }

  function onModalKeydown(event) {
    if (!state.modalOpen) return;
    if (event.key === "Escape") {
      event.preventDefault();
      cancelPasswordModal();
      return;
    }
    if (event.key === "Tab") {
      var focusables = [el.passwordInput, el.btnPasswordCancel, el.btnPasswordSubmit].filter(function (node) {
        return node && !node.disabled;
      });
      if (!focusables.length) return;
      var first = focusables[0];
      var last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  }

  async function submitPassword(event) {
    if (event) event.preventDefault();
    if (state.authBusy) return;
    var password = el.passwordInput.value || "";
    if (!password) {
      el.passwordError.textContent = "Digite a senha de acesso.";
      el.passwordInput.focus();
      return;
    }
    setPasswordBusy(true);
    el.passwordError.textContent = "";
    try {
      var res = await fetch("/api/auth", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ password: password })
      });
      var data = null;
      try {
        data = await res.json();
      } catch (err) {
        data = null;
      }
      if (res.status === 401) {
        el.passwordError.textContent = "Senha incorreta. Verifique e tente novamente.";
        el.passwordInput.value = "";
        el.passwordInput.focus();
        return;
      }
      if (res.status === 429) {
        el.passwordError.textContent =
          (data && typeof data.detail === "string" && data.detail) ||
          "Muitas tentativas. Aguarde um minuto e tente novamente.";
        return;
      }
      if (!res.ok) throw new Error("HTTP " + res.status);
      if (data && data.required && data.token) {
        state.token = String(data.token);
        writeStorage(STORAGE.token, state.token);
      } else {
        clearToken();
        state.authRequired = false;
      }
      var shouldStart = state.pendingStartAfterAuth;
      state.pendingStartAfterAuth = false;
      closePasswordModal();
      toast("Acesso liberado.", "ok");
      if (shouldStart) {
        startListening();
      } else if (state.phase === "idle" || state.phase === "attention") {
        state.phase = "idle";
        renderIdleState();
      }
    } catch (err) {
      el.passwordError.textContent =
        "Não foi possível falar com o transmissor. Verifique a rede e tente novamente.";
    } finally {
      setPasswordBusy(false);
    }
  }

  async function validateStoredToken() {
    if (!state.token || !state.authRequired) return;
    try {
      var res = await fetch("/api/auth/check", {
        headers: { Authorization: "Bearer " + state.token, Accept: "application/json" },
        cache: "no-store"
      });
      if (!res.ok) return;
      var data = await res.json();
      if (data.required === false || data.valid === false) {
        clearToken();
        if (state.phase === "idle") renderIdleState();
      }
    } catch (err) {
      /* sem rede: mantém o token; o servidor decide na conexão */
    }
  }

  // ---------------------------------------------------- informações públicas
  function renderStationMeta() {
    if (!el.stationMeta) return;
    var info = state.publicInfo;
    var parts = [];
    if (state.streaming) {
      parts.push("Transmissão ao vivo");
      var q = (state.config && state.config.quality) || (info && info.stream && info.stream.quality) || null;
      if (q) {
        if (q.label) parts.push("perfil " + q.label);
        if (q.bitrate_kbps) parts.push(q.bitrate_kbps + " kbps");
        if (q.channels) parts.push(q.channels === 1 ? "mono" : "estéreo");
      }
      if (state.phase === "connected" && state.listeners > 0) {
        parts.push(state.listeners === 1 ? "1 ouvinte conectado" : state.listeners + " ouvintes conectados");
      }
    } else if (state.streamPaused) {
      parts.push("Transmissão pausada pelo transmissor");
      if (info && info.stream && info.stream.quality && info.stream.quality.label) {
        parts.push("perfil " + info.stream.quality.label);
      }
    } else if (info) {
      parts.push("Transmissão parada no transmissor");
    } else {
      parts.push("Verificando o transmissor…");
    }
    el.stationMeta.textContent = parts.join(" · ");
  }

  function renderIdleState() {
    if (state.phase !== "idle") return;
    state.streamPaused = false;
    setPlayButton("play");
    setPlayerClasses(false, false);
    var info = state.publicInfo;
    setQualityChip(info && info.stream ? info.stream.quality : null);
    if (state.streaming) {
      setBadge("live", "No ar");
      var needsPassword = state.authRequired && !state.token;
      var detail = needsPassword
        ? "A transmissão exige senha de acesso. Toque no botão para informar a senha."
        : "Toque no botão para ouvir a transmissão ao vivo.";
      setStatus("Pronto para ouvir", detail, null);
    } else {
      setBadge("offline", "Fora do ar");
      setStatus(
        "Transmissão parada",
        info
          ? "O transmissor ainda não iniciou a transmissão. Esta página atualiza o estado automaticamente."
          : "Não foi possível falar com o transmissor. Verifique se ele está ligado e na mesma rede.",
        null
      );
    }
    renderStationMeta();
    resetMetrics();
    resetTimer();
  }

  function handlePublicUnavailable() {
    if (state.phase !== "idle") return;
    setBadge("offline", "Sem conexão");
    setStatus(
      "Transmissor indisponível",
      "Não foi possível falar com o computador que transmite. Verifique se ele está ligado e na mesma rede. Tentando novamente…",
      null
    );
    setQualityChip(null);
    if (el.stationMeta) el.stationMeta.textContent = "Sem conexão com o transmissor";
  }

  function applyPublicInfo(info) {
    if (!info || typeof info !== "object") return;
    state.publicInfo = info;
    state.authRequired = !!info.password_required;
    state.streaming = !!(info.stream && info.stream.streaming);
    state.streamState = (info.stream && info.stream.state) || (state.streaming ? "streaming" : "stopped");
    state.maxClients = Number(info.max_clients) || 0;

    setStationTitle(info.station_name);

    if (!state.authRequired && state.token) clearToken();

    if (state.publicDown) {
      state.publicDown = false;
      // O transmissor voltou a responder: se estávamos em espera, tenta já.
      if (state.phase === "reconnecting" && state.desired) forceReconnectNow();
    }

    if (state.phase === "idle") {
      renderIdleState();
      return;
    }

    if (state.phase === "attention" && !state.desired) {
      if (state.modalOpen && !state.authRequired && !state.authBusy) {
        var pending = state.pendingStartAfterAuth;
        state.pendingStartAfterAuth = false;
        closePasswordModal();
        if (pending) {
          startListening();
          return;
        }
      }
      if (!state.authRequired && !state.modalOpen && !state.authBusy) {
        if (state.pendingStartAfterAuth) {
          // A senha foi removida enquanto aguardávamos o acesso: retoma a escuta.
          state.pendingStartAfterAuth = false;
          state.phase = "idle";
          startListening();
          return;
        }
        state.phase = "idle";
        renderIdleState();
        return;
      }
      setQualityChip(info.stream ? info.stream.quality : null);
      renderStationMeta();
      return;
    }

    renderStationMeta();

    // Enquanto aguardamos a transmissão voltar, a checagem pública acelera a retomada.
    if (state.phase === "reconnecting" && state.desired && state.waitingForStream && state.streaming) {
      forceReconnectNow();
    }
  }

  async function checkPublicNow() {
    try {
      var res = await fetch("/api/public", {
        cache: "no-store",
        headers: { Accept: "application/json" }
      });
      if (!res.ok) return null;
      var info = await res.json();
      applyPublicInfo(info);
      return info;
    } catch (err) {
      return null;
    }
  }

  async function fetchPublic() {
    if (state.pollBusy) return null;
    state.pollBusy = true;
    try {
      var res = await fetch("/api/public", {
        cache: "no-store",
        headers: { Accept: "application/json" }
      });
      if (!res.ok) throw new Error("HTTP " + res.status);
      var info = await res.json();
      state.pollBusy = false;
      state.pollLast = Date.now();
      applyPublicInfo(info);
      return info;
    } catch (err) {
      state.pollBusy = false;
      state.publicDown = true;
      handlePublicUnavailable();
      return null;
    }
  }

  function pollTick() {
    if (state.pollBusy) return;
    // Durante a reprodução o WebSocket já traz o estado em tempo real.
    if (document.visibilityState === "hidden" && state.phase === "connected") return;
    fetchPublic();
  }

  // ------------------------------------------------------- conexão WebRTC/WS
  function wsUrl() {
    var scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
    var url = scheme + "//" + window.location.host + "/ws/signal";
    if (state.token) url += "?token=" + encodeURIComponent(state.token);
    return url;
  }

  function sendSignal(payload) {
    var ws = state.ws;
    if (!ws || ws.readyState !== 1) return false;
    try {
      ws.send(JSON.stringify(payload));
      return true;
    } catch (err) {
      return false;
    }
  }

  function collectClientIdentity() {
    var ua = navigator.userAgent || "";
    var browser = "Navegador";
    if (/Edg\//.test(ua) || /EdgA\//.test(ua)) browser = "Edge";
    else if (/OPR\//.test(ua)) browser = "Opera";
    else if (/SamsungBrowser\//.test(ua)) browser = "Samsung Internet";
    else if (/Firefox\//.test(ua) || /FxiOS\//.test(ua)) browser = "Firefox";
    else if (/Chrome\//.test(ua) || /CriOS\//.test(ua)) browser = "Chrome";
    else if (/Safari\//.test(ua) && /Version\//.test(ua)) browser = "Safari";
    var osName = "Outro";
    if (/Android/.test(ua)) osName = "Android";
    else if (/iPhone|iPad|iPod/.test(ua)) osName = "iOS";
    else if (/Windows/.test(ua)) osName = "Windows";
    else if (/Mac OS X|Macintosh/.test(ua)) osName = "macOS";
    else if (/Linux/.test(ua)) osName = "Linux";
    var type = "desktop";
    if (/iPad/.test(ua) || (/Android/.test(ua) && !/Mobile/.test(ua)) || /Tablet/.test(ua)) type = "tablet";
    else if (/Mobi/.test(ua) || /iPhone/.test(ua) || /Android/.test(ua)) type = "mobile";
    var name = browser + " em " + osName;
    var custom = readStorage(STORAGE.name);
    if (custom) name = String(custom).slice(0, 60);
    return { name: name, type: type, browser: browser, os: osName, ua: ua };
  }

  /** Garante `stereo=1;sprop-stereo=1` no fmtp do Opus da oferta local.
   *
   *  O Chrome só configura o decodificador Opus em estéreo quando o próprio SDP
   *  local (a oferta) anuncia esses parâmetros; sem eles a faixa remota chega
   *  mixada em mono mesmo que o servidor envie Opus estéreo. Isto anuncia
   *  apenas a capacidade de recepção — o transmissor continua enviando mono
   *  nos perfis de 1 canal. */
  function ensureStereoOfferSdp(sdp) {
    if (typeof sdp !== "string" || !sdp) return sdp;
    var eol = sdp.indexOf("\r\n") >= 0 ? "\r\n" : "\n";
    var lines = sdp.split(eol);
    var opusPts = {};
    var pts = [];
    var i;
    for (i = 0; i < lines.length; i += 1) {
      var rm = /^a=rtpmap:(\d+)\s+opus\/48000\/2(?:\s|$)/i.exec(lines[i]);
      if (rm && !opusPts[rm[1]]) {
        opusPts[rm[1]] = true;
        pts.push(rm[1]);
      }
    }
    if (!pts.length) return sdp;
    var hasFmtp = {};
    for (i = 0; i < lines.length; i += 1) {
      var fm = /^a=fmtp:(\d+)(?:\s+(.*))?$/i.exec(lines[i]);
      if (!fm || !opusPts[fm[1]]) continue;
      var pt = fm[1];
      hasFmtp[pt] = true;
      var tokens = (fm[2] || "").split(";");
      var kept = [];
      for (var k = 0; k < tokens.length; k += 1) {
        var token = tokens[k].replace(/^\s+|\s+$/g, "");
        if (!token || /^(?:stereo|sprop-stereo)\s*=/i.test(token)) continue;
        kept.push(token);
      }
      kept.push("stereo=1", "sprop-stereo=1");
      lines[i] = "a=fmtp:" + pt + " " + kept.join(";");
    }
    for (var p = 0; p < pts.length; p += 1) {
      if (hasFmtp[pts[p]]) continue;
      for (var m = 0; m < lines.length; m += 1) {
        var rt = /^a=rtpmap:(\d+)\s+opus\/48000\/2(?:\s|$)/i.exec(lines[m]);
        if (rt && rt[1] === pts[p]) {
          lines.splice(m + 1, 0, "a=fmtp:" + pts[p] + " stereo=1;sprop-stereo=1");
          break;
        }
      }
    }
    return lines.join(eol);
  }

  function stopLinkTimers() {
    if (state.pingTimer) {
      window.clearInterval(state.pingTimer);
      state.pingTimer = null;
    }
    if (state.watchdogTimer) {
      window.clearInterval(state.watchdogTimer);
      state.watchdogTimer = null;
    }
  }

  /** Encerra a conexão atual (WS + RTCPeerConnection + áudio remoto) sem alterar
   *  a fase do player; incrementa a geração para invalidar callbacks antigos. */
  function teardownConnection(options) {
    options = options || {};
    if (options.sendBye) sendSignal({ type: "bye" });
    state.gen += 1;
    stopLinkTimers();
    var ws = state.ws;
    state.ws = null;
    if (ws) {
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      try {
        ws.close();
      } catch (err) {
        /* já fechado */
      }
    }
    var pc = state.pc;
    state.pc = null;
    if (pc) {
      pc.onicecandidate = null;
      pc.ontrack = null;
      pc.onconnectionstatechange = null;
      try {
        pc.close();
      } catch (err) {
        /* já fechado */
      }
    }
    var track = state.audioTrack;
    state.audioTrack = null;
    state.receiver = null;
    if (track) {
      try {
        track.onended = null;
      } catch (err) {
        /* ignorado */
      }
    }
    detachAudioTap();
    state.pendingCandidates = [];
    state.offerSent = false;
    state.localCandidates = 0;
    state.lastMessageAt = 0;
    state.lastDisconnected = null;
    state.lastRejected = null;

    state.tearingDown = true;
    try {
      el.audio.pause();
    } catch (err) {
      /* ignorado */
    }
    try {
      el.audio.srcObject = null;
    } catch (err) {
      /* ignorado */
    }
    state.tearingDown = false;
    state.audioPausedBySystem = false;
  }

  function applyBufferHints() {
    var receiver = state.receiver;
    if (!receiver) return;
    var ms = state.config ? Number(state.config.playback_buffer_ms) : 0;
    if (!ms || ms <= 0) return;
    var seconds = Math.min(2, Math.max(0.02, ms / 1000));
    try {
      if ("playoutDelayHint" in receiver) receiver.playoutDelayHint = seconds;
    } catch (err) {
      /* dica não suportada */
    }
    try {
      if ("jitterBufferTarget" in receiver) receiver.jitterBufferTarget = ms;
    } catch (err) {
      /* dica não suportada */
    }
  }

  function clearReconnectTimer() {
    if (state.reconnectTimer) {
      window.clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
  }

  function nextBackoffDelay() {
    var attempt = state.reconnectAttempt;
    state.reconnectAttempt = Math.min(attempt + 1, 8);
    return Math.round(Math.min(8000, 800 * Math.pow(1.7, attempt)) + Math.random() * 300);
  }

  function scheduleReconnect(delay) {
    if (!state.desired) return;
    clearReconnectTimer();
    state.reconnectTimer = window.setTimeout(function () {
      state.reconnectTimer = null;
      if (state.desired) connect();
    }, Math.max(40, delay));
  }

  function forceReconnectNow() {
    if (!state.desired || state.phase !== "reconnecting") return;
    clearReconnectTimer();
    scheduleReconnect(80);
  }

  function failConnection(message) {
    if (!state.desired) return;
    teardownConnection({ sendBye: false });
    state.phase = "reconnecting";
    state.streamPaused = false;
    state.pendingAutoplay = false;
    state.audioPausedBySystem = false;
    resetTimer();
    stopVu();
    resetVuDisplay();
    setPlayButton("busy");
    setPlayerClasses(false, false);
    setBadge("reconnecting", "Reconectando…");
    setStatus(
      "Conexão perdida",
      message || "A conexão de áudio foi interrompida.",
      { tone: "warn", text: "Tentando reconectar automaticamente…", retry: true }
    );
    setMediaPlaybackState("paused");
    renderStationMeta();
    scheduleReconnect(nextBackoffDelay());
  }

  function connect() {
    if (!state.desired) return;
    if (state.authRequired && !state.token) {
      state.desired = false;
      state.pendingStartAfterAuth = true;
      state.phase = "attention";
      showAccessRequiredState();
      openPasswordModal("required");
      return;
    }
    clearReconnectTimer();
    teardownConnection({ sendBye: false });
    var gen = state.gen;

    state.phase = "connecting";
    state.waitingForStream = false;
    state.streamPaused = false;
    state.pendingAutoplay = false;
    state.config = null;
    state.sessionId = "";
    state.localCandidates = 0;
    state.pendingCandidates = [];
    state.offerSent = false;
    resetMetrics();
    resetTimer();
    stopVu();
    resetVuDisplay();
    setPlayButton("busy");
    setPlayerClasses(false, false);
    setBadge("connecting", "Conectando…");
    setStatus(
      "Conectando ao transmissor…",
      "Negociando a conexão de áudio (WebRTC/Opus) pela rede local.",
      null
    );
    renderStationMeta();

    var ws;
    try {
      ws = new WebSocket(wsUrl());
    } catch (err) {
      failConnection("Não foi possível abrir a conexão de sinalização.");
      return;
    }
    state.ws = ws;
    state.lastMessageAt = Date.now();
    ws.onopen = function () {
      if (gen !== state.gen) return;
      onWsOpen(gen);
    };
    ws.onmessage = function (event) {
      if (gen !== state.gen) return;
      onWsMessage(event.data);
    };
    ws.onclose = function (event) {
      if (gen !== state.gen) return;
      onWsClose(event.code, event.reason, gen);
    };
    ws.onerror = function () {
      /* o fechamento (onclose) sempre segue e trata a reconexão */
    };
    startWatchdog(gen);
  }

  function startWatchdog(gen) {
    if (state.watchdogTimer) window.clearInterval(state.watchdogTimer);
    state.watchdogTimer = window.setInterval(function () {
      if (gen !== state.gen) return;
      if (!state.ws || state.ws.readyState !== 1) return; // onclose cuida do caso
      var limit = state.pc && state.sessionId ? 40000 : 22000;
      if (Date.now() - state.lastMessageAt > limit) {
        failConnection("O transmissor parou de responder.");
      }
    }, 3000);
  }

  function startPing(gen) {
    if (state.pingTimer) window.clearInterval(state.pingTimer);
    state.pingTimer = window.setInterval(function () {
      if (gen !== state.gen) return;
      sendSignal({ type: "ping", t: Date.now() });
    }, 15000);
  }

  function pushCandidateOrQueue(candidate) {
    if (!candidate || !candidate.candidate) return;
    var payload = {
      type: "ice",
      candidate: candidate.candidate,
      sdpMid: candidate.sdpMid,
      sdpMLineIndex: candidate.sdpMLineIndex
    };
    if (!state.offerSent) {
      if (state.pendingCandidates.length < 40) state.pendingCandidates.push(payload);
      return;
    }
    sendSignal(payload);
  }

  function onWsOpen(gen) {
    if (gen !== state.gen) return;
    startPing(gen);
    state.localCandidates = 0;
    state.pendingCandidates = [];
    state.offerSent = false;

    var pc;
    try {
      pc = new RTCPeerConnection({ iceServers: [], bundlePolicy: "max-bundle" });
    } catch (err) {
      failConnection("Este navegador não suporta WebRTC para receber o áudio.");
      return;
    }
    state.pc = pc;

    // Faixa somente de recepção: o ouvinte nunca envia áudio capturado.
    try {
      pc.addTransceiver("audio", { direction: "recvonly" });
    } catch (err) {
      failConnection("Não foi possível preparar a recepção de áudio neste navegador.");
      return;
    }

    pc.onicecandidate = function (event) {
      if (gen !== state.gen) return;
      if (!event.candidate) return;
      state.localCandidates += 1;
      pushCandidateOrQueue(event.candidate);
    };

    pc.ontrack = function (event) {
      if (gen !== state.gen) return;
      if (!event.track || event.track.kind !== "audio") return;
      attachRemoteTrack(event.track, event.receiver || null, gen);
    };

    pc.onconnectionstatechange = function () {
      if (gen !== state.gen || state.pc !== pc) return;
      var cs = pc.connectionState;
      if (cs === "connected") {
        state.reconnectAttempt = 0;
        if (el.audio.srcObject && state.phase !== "blocked") tryPlayAudio();
      } else if (cs === "failed") {
        failConnection("A conexão de áudio falhou.");
      }
      // "disconnected": o servidor mantém uma janela de tolerância antes de encerrar;
      // aguardamos a recuperação do ICE ou o aviso de desconexão.
    };

    pc.createOffer()
      .then(function (offer) {
        if (gen !== state.gen || state.pc !== pc) return null;
        if (offer && typeof offer.sdp === "string") {
          offer.sdp = ensureStereoOfferSdp(offer.sdp);
        }
        return pc.setLocalDescription(offer);
      })
      .then(function () {
        if (gen !== state.gen || state.pc !== pc) return;
        var sdp = (pc.localDescription && pc.localDescription.sdp) || "";
        if (!sdp) throw new Error("SDP local vazio");
        sdp = ensureStereoOfferSdp(sdp);
        var sent = sendSignal({ type: "offer", sdp: sdp, client: collectClientIdentity() });
        if (!sent) throw new Error("WebSocket indisponível");
        state.offerSent = true;
        var queued = state.pendingCandidates;
        state.pendingCandidates = [];
        for (var i = 0; i < queued.length; i += 1) sendSignal(queued[i]);
      })
      .catch(function () {
        if (gen !== state.gen) return;
        failConnection("Não foi possível iniciar a negociação WebRTC.");
      });
  }

  function attachRemoteTrack(track, receiver, gen) {
    state.audioTrack = track;
    state.receiver = receiver;
    applyBufferHints();
    track.onended = function () {
      if (gen === state.gen && state.desired) {
        failConnection("O fluxo de áudio foi encerrado pelo transmissor.");
      }
    };
    var stream;
    try {
      stream = new MediaStream([track]);
    } catch (err) {
      stream = new MediaStream();
      stream.addTrack(track);
    }
    try {
      el.audio.srcObject = stream;
    } catch (err) {
      /* alguns navegadores antigos não aceitam srcObject */
    }
    el.audio.autoplay = true;
    attachAudioTap(stream);
    if (state.config) updateQualityFromConfig(state.config);
    tryPlayAudio();
  }

  function onAnswer(msg) {
    var pc = state.pc;
    if (!pc || typeof msg.sdp !== "string" || !msg.sdp) {
      failConnection("Resposta de conexão inválida do transmissor.");
      return;
    }
    state.sessionId = msg.session_id || "";
    state.config = msg.config || null;
    if (state.config) {
      if (state.config.station_name) {
        setStationTitle(state.config.station_name);
        if (state.publicInfo) state.publicInfo.station_name = state.config.station_name;
      }
      updateQualityFromConfig(state.config);
    }
    if (state.sessionId) el.connSession.textContent = state.sessionId;
    state.phase = "waiting";
    setStatus("Conectando o áudio…", "Recebendo o fluxo de áudio do transmissor…", null);
    applyBufferHints();
    var gen = state.gen;
    pc.setRemoteDescription({ type: "answer", sdp: msg.sdp })
      .then(function () {
        if (gen !== state.gen) return;
        applyBufferHints();
        if (el.audio.srcObject && state.phase !== "blocked") tryPlayAudio();
      })
      .catch(function () {
        if (gen !== state.gen) return;
        failConnection("Não foi possível aplicar a resposta de conexão do transmissor.");
      });
  }

  function onStats(msg) {
    state.listeners = Number(msg.clients) || 0;
    if (msg.session_id && !state.sessionId) {
      state.sessionId = String(msg.session_id);
      el.connSession.textContent = state.sessionId;
    }
    if (state.phase === "connected" || state.phase === "waiting") updateMetrics(msg.metrics);
    renderStationMeta();
  }

  function onStreamState(msg) {
    var wasPaused = state.streamPaused;
    var streaming = !!msg.streaming;
    state.streaming = streaming;
    state.streamState = msg.state || (streaming ? "streaming" : "stopped");
    if (msg.quality) {
      if (!state.config) state.config = {};
      state.config.quality = msg.quality;
      setQualityChip(msg.quality);
    }
    if (state.publicInfo) {
      state.publicInfo.stream = state.publicInfo.stream || {};
      state.publicInfo.stream.streaming = streaming;
      state.publicInfo.stream.state = state.streamState;
      if (msg.quality) state.publicInfo.stream.quality = msg.quality;
    }
    state.streamPaused = !streaming;
    renderStationMeta();

    if (!state.desired) {
      if (state.phase === "idle") renderIdleState();
      return;
    }

    if (!streaming) {
      // A sessão continua aberta: o áudio volta sozinho quando o transmissor retomar.
      stopVu();
      if (state.phase === "connected" || state.phase === "waiting") {
        setBadge("attention", "Pausada");
        setStatus(
          "Transmissão pausada",
          "O transmissor parou a transmissão. Você continua conectado e o áudio volta automaticamente quando ela for retomada.",
          { tone: "info", text: "Aguardando o transmissor retomar…", retry: false }
        );
        setMediaPlaybackState("paused");
      }
      return;
    }

    if (wasPaused) {
      if (state.phase === "connected") {
        setBadge("live", "Ao vivo");
        setStatus(
          "Reproduzindo ao vivo",
          "A transmissão foi retomada e o áudio está tocando neste dispositivo.",
          null
        );
        setMediaPlaybackState("playing");
        if (el.audio.paused && el.audio.srcObject) tryPlayAudio();
        startVu();
      } else if (state.phase === "waiting" || state.phase === "connecting") {
        setBadge("connecting", "Conectando…");
        setStatus("Conectando o áudio…", "Recebendo o fluxo de áudio do transmissor…", null);
      }
    }
  }

  function onWsMessage(raw) {
    state.lastMessageAt = Date.now();
    var msg;
    try {
      msg = JSON.parse(raw);
    } catch (err) {
      return;
    }
    if (!msg || typeof msg !== "object") return;
    switch (msg.type) {
      case "answer":
        onAnswer(msg);
        break;
      case "stats":
        onStats(msg);
        break;
      case "pong":
        break;
      case "stream_state":
        onStreamState(msg);
        break;
      case "station":
        if (msg.station_name) {
          setStationTitle(msg.station_name);
          if (state.publicInfo) state.publicInfo.station_name = msg.station_name;
        }
        break;
      case "disconnected":
        state.lastDisconnected = { code: msg.code || "", reason: msg.reason || "" };
        break;
      case "error":
        state.lastRejected = { code: msg.code || "", message: msg.message || "" };
        break;
      default:
        break;
    }
  }

  // ------------------------------------------------- desconexão / reconexão
  function onWsClose(code, reason, gen) {
    if (gen !== state.gen) return;
    if (!state.desired) {
      teardownConnection({ sendBye: false });
      return;
    }
    var info = state.lastDisconnected;
    if (!info && state.lastRejected) {
      info = { code: state.lastRejected.code, reason: state.lastRejected.message };
    }
    info = info || {};
    teardownConnection({ sendBye: false });
    handleDisconnect(code, info.code || "", info.reason || reason || "");
  }

  function handleDisconnect(wsCode, code, reason) {
    if (!state.desired) return;
    var hadSession = !!state.sessionId;
    state.sessionId = "";
    state.listeners = 0;
    state.phase = "reconnecting";
    state.streamPaused = false;
    state.pendingAutoplay = false;
    state.audioPausedBySystem = false;
    state.waitingForStream = false;
    stopVu();
    resetVuDisplay();
    resetTimer();
    setPlayerClasses(false, false);
    renderStationMeta();
    var detail = String(reason || REASON_TEXT[code] || "").trim();

    // 4001: removido pelo transmissor — não reconecta sozinho.
    if (wsCode === 4001 || code === "removed") {
      state.desired = false;
      state.phase = "blocked";
      state.reconnectAttempt = 0;
      setPlayButton("play");
      setMediaPlaybackState("paused");
      setBadge("blocked", "Desconectado");
      setStatus(
        "Você foi desconectado",
        detail || "O transmissor encerrou a sua sessão.",
        { tone: "warn", text: "Você pode tentar ouvir novamente quando quiser.", retry: true }
      );
      resetMetrics();
      return;
    }

    // 4401: senha necessária ou alterada — limpa o token e abre o modal.
    if (wsCode === 4401 || code === "auth_changed" || code === "auth_required") {
      clearToken();
      state.desired = false;
      state.phase = "attention";
      state.pendingStartAfterAuth = true;
      state.reconnectAttempt = 0;
      setPlayButton("play");
      setMediaPlaybackState("paused");
      setBadge("attention", "Acesso necessário");
      resetMetrics();
      var changed = code === "auth_changed";
      var accessText = changed
        ? "O transmissor alterou a senha de acesso. Digite a nova senha para continuar ouvindo."
        : "Esta transmissão está protegida por senha. Digite a senha para continuar ouvindo.";
      setStatus("Acesso necessário", accessText, null);
      if (changed) {
        // Pode ter sido alteração OU remoção da senha: confirma com o transmissor
        // antes de pedir uma nova senha (se removida, reconecta sozinho).
        checkPublicNow().then(function (fresh) {
          if (!fresh) {
            if (state.phase === "attention" && !state.modalOpen) {
              openPasswordModal("changed", detail || undefined);
            }
            return;
          }
          if (fresh.password_required && !state.modalOpen && state.phase === "attention") {
            openPasswordModal("changed", detail || undefined);
          }
        });
      } else {
        openPasswordModal("required");
      }
      return;
    }

    // 4004: transmissão parada — o servidor não aceita novos clientes até retomar.
    if (wsCode === 4004 || code === "stream_stopped") {
      state.reconnectAttempt = 0;
      state.waitingForStream = true;
      setPlayButton("busy");
      setBadge("reconnecting", "Aguardando…");
      setStatus(
        "Transmissão pausada",
        detail || "O transmissor parou a transmissão. O player vai reconectar automaticamente quando ela voltar.",
        { tone: "info", text: "Aguardando o transmissor retomar…", retry: false }
      );
      setMediaPlaybackState("paused");
      scheduleReconnect(state.streaming ? 1200 : 2500);
      return;
    }

    // 4003: limite de ouvintes — tenta novamente devagar.
    if (wsCode === 4003 || code === "limit_reached") {
      state.reconnectAttempt = 0;
      setPlayButton("busy");
      setBadge("reconnecting", "Aguardando vaga");
      var limitNote =
        state.maxClients > 0
          ? " Limite configurado: " + state.maxClients + (state.maxClients === 1 ? " ouvinte." : " ouvintes.")
          : "";
      setStatus(
        "Limite de ouvintes atingido",
        (detail || "O limite de ouvintes simultâneos foi atingido.") + limitNote + " Tentando novamente automaticamente…",
        { tone: "warn", text: "Aguarde enquanto o player tenta uma vaga.", retry: true }
      );
      setMediaPlaybackState("paused");
      scheduleReconnect(8000 + Math.round(Math.random() * 1500));
      return;
    }

    // 4029: transmissor ocupado negociando outras conexões.
    if (wsCode === 4029 || code === "busy") {
      setPlayButton("busy");
      setBadge("reconnecting", "Aguardando…");
      setStatus(
        "Transmissor ocupado",
        detail || "Muitas conexões sendo negociadas ao mesmo tempo. Tentando novamente…",
        { tone: "info", text: "Tentando novamente em instantes…", retry: false }
      );
      setMediaPlaybackState("paused");
      scheduleReconnect(2000);
      return;
    }

    // 4010: qualidade/parâmetros alterados — reconecta aplicando a nova configuração.
    if (wsCode === 4010 || code === "settings_changed") {
      state.reconnectAttempt = 0;
      setPlayButton("busy");
      setBadge("reconnecting", "Aplicando…");
      setStatus(
        "Aplicando novas configurações",
        detail || "O transmissor alterou as configurações de áudio. Reconectando…",
        null
      );
      setMediaPlaybackState("paused");
      scheduleReconnect(600);
      return;
    }

    // 1012 / 1001: transmissor reiniciando ou sendo encerrado.
    if (wsCode === 1012 || code === "server_restart" || wsCode === 1001 || code === "server_shutdown") {
      var restarting = wsCode === 1012 || code === "server_restart";
      state.reconnectAttempt = 0;
      setPlayButton("busy");
      setBadge("reconnecting", restarting ? "Reiniciando…" : "Aguardando…");
      setStatus(
        restarting ? "Transmissor reiniciando" : "Transmissor desligado",
        detail ||
          (restarting
            ? "O transmissor está reiniciando. O player vai reconectar automaticamente."
            : "O transmissor foi encerrado. O player vai reconectar quando ele voltar."),
        { tone: "warn", text: "Tentando reconectar automaticamente…", retry: true }
      );
      setMediaPlaybackState("paused");
      scheduleReconnect(restarting ? 1500 : 4000);
      return;
    }

    setPlayButton("busy");
    setBadge("reconnecting", "Reconectando…");
    setMediaPlaybackState("paused");

    // 4008: sessão inativa (pings periódicos evitam; se ocorrer, reconecta logo).
    if (wsCode === 4008 || code === "idle_timeout") {
      setStatus("Reconectando…", "A sessão foi renovada automaticamente.", null);
      scheduleReconnect(300);
      return;
    }

    // Demais casos (rede caiu, 4011, 4400, 4408, 1008, 1006, resposta inválida…).
    var title = hadSession ? "Conexão perdida" : "Não foi possível conectar";
    var defaultDetail = hadSession
      ? "A conexão com o transmissor foi interrompida."
      : "O transmissor não respondeu. Verifique se o computador que transmite está ligado e na mesma rede.";
    setStatus(
      title,
      detail || defaultDetail,
      { tone: "warn", text: "Tentando reconectar automaticamente…", retry: true }
    );
    scheduleReconnect(nextBackoffDelay());
  }

  // ----------------------------------------------------- ações do usuário
  function onPlayClick() {
    if (el.btnPlay.disabled) return;
    // Gesto do usuário: cria/retoma o contexto de áudio e libera o som.
    ensureAudioGraph();
    state.audioUnlocked = true;
    if (state.pendingAutoplay) {
      resumeAudio();
      return;
    }
    if (state.modalOpen) return;
    if (state.desired) {
      stopListening();
      return;
    }
    startListening();
  }

  function onRetryClick() {
    if (state.modalOpen) return;
    if (state.phase === "blocked") {
      startListening();
      return;
    }
    if (state.desired && state.phase === "reconnecting") {
      clearReconnectTimer();
      connect();
      return;
    }
    if (!state.desired) startListening();
  }

  function startListening() {
    if (el.btnPlay && el.btnPlay.disabled) return;
    if (state.authRequired && !state.token) {
      state.pendingStartAfterAuth = true;
      state.desired = false;
      state.phase = "attention";
      showAccessRequiredState();
      openPasswordModal("required");
      return;
    }
    state.desired = true;
    state.pendingStartAfterAuth = false;
    state.reconnectAttempt = 0;
    state.publicDown = false;
    ensureAudioGraph();
    state.audioUnlocked = true;
    connect();
  }

  function stopListening() {
    state.desired = false;
    state.pendingStartAfterAuth = false;
    state.reconnectAttempt = 0;
    state.waitingForStream = false;
    state.streamPaused = false;
    state.pendingAutoplay = false;
    state.audioPausedBySystem = false;
    state.phase = "idle";
    clearReconnectTimer();
    teardownConnection({ sendBye: true });
    releaseWakeLock();
    resetTimer();
    stopVu();
    resetVuDisplay();
    setPlayerClasses(false, false);
    setMediaPlaybackState("paused");
    setPlayButton("play");
    if (state.modalOpen) closePasswordModal();
    renderIdleState();
  }

  function onAudioPause() {
    if (state.tearingDown || !state.desired) return;
    if (state.phase !== "connected") return;
    if (state.streamPaused) return;
    if (!el.audio.srcObject || el.audio.ended) return;
    // Pausa externa (controles do sistema, tela bloqueada, outro app): pede um toque.
    state.audioPausedBySystem = true;
    setMediaPlaybackState("paused");
    setAutoplayAttention(
      "A reprodução foi pausada pelo sistema (tela bloqueada ou outro aplicativo). Toque no botão para retomar."
    );
  }

  function onVisibilityChange() {
    if (document.visibilityState === "visible") {
      fetchPublic();
      if (state.streamPaused && state.phase === "connected" && el.audio.paused && el.audio.srcObject) {
        tryPlayAudio();
      }
      if (state.wakeEnabled && state.phase === "connected") requestWakeLock();
    }
  }

  function onPageShow(event) {
    if (!event || !event.persisted) return;
    fetchPublic();
    if (state.desired) {
      // A aba voltou do cache de navegação: a conexão anterior já não existe.
      state.reconnectAttempt = 0;
      state.sessionId = "";
      clearReconnectTimer();
      connect();
    }
  }

  function bindEvents() {
    el.btnPlay.addEventListener("click", onPlayClick);
    el.btnRetry.addEventListener("click", onRetryClick);
    el.btnMute.addEventListener("click", toggleMute);
    el.volume.addEventListener("input", function () {
      state.volume = clamp(parseInt(el.volume.value, 10) || 0, 0, 100);
      writeStorage(STORAGE.volume, state.volume);
      applyVolume();
    });
    el.toggleWake.addEventListener("change", function () {
      state.wakeEnabled = !!el.toggleWake.checked;
      writeStorage(STORAGE.wake, state.wakeEnabled ? "1" : "0");
      if (state.wakeEnabled) requestWakeLock();
      else releaseWakeLock();
    });
    el.passwordForm.addEventListener("submit", submitPassword);
    el.btnPasswordCancel.addEventListener("click", cancelPasswordModal);
    el.passwordModal.addEventListener("mousedown", function (event) {
      if (event.target === el.passwordModal) cancelPasswordModal();
    });
    document.addEventListener("keydown", onModalKeydown);
    el.audio.addEventListener("playing", onAudioPlaying);
    el.audio.addEventListener("pause", onAudioPause);
    el.audio.addEventListener("error", function () {
      if (state.desired && state.phase === "connected") {
        toast("Ocorreu um erro na reprodução do áudio.", "err");
      }
    });
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("online", function () {
      if (state.phase === "idle") fetchPublic();
      else if (state.desired && state.phase === "reconnecting") forceReconnectNow();
    });
    window.addEventListener("pagehide", function () {
      if (state.desired) sendSignal({ type: "bye" });
    });
    window.addEventListener("pageshow", onPageShow);
  }

  // ------------------------------------------------------------------ início
  async function init() {
    cacheElements();
    bindEvents();
    applyVolume();
    updateWakeRow();
    setupMediaSession();
    setupInstall();
    applyVuChannels();
    resetVuDisplay();
    resetMetrics();
    setBadge("connecting", "Verificando…");
    renderStationMeta();
    if (el.btnPlay) el.btnPlay.disabled = true;
    registerServiceWorker();

    var info = await fetchPublic();
    if (info) {
      await validateStoredToken();
    } else {
      handlePublicUnavailable();
    }
    if (el.btnPlay) el.btnPlay.disabled = false;
    if (state.publicInfo && state.phase === "idle") renderIdleState();
    state.pollHandle = window.setInterval(pollTick, 4000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
