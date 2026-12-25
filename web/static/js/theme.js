/* Alternância de tema claro/escuro com persistência local (sem flash).
   Carregado de forma síncrona no <head>; a ligação dos botões ocorre no DOMContentLoaded. */
(function () {
  "use strict";

  var KEY = "ans-theme";
  var root = document.documentElement;

  function readSaved() {
    try {
      var value = window.localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch (err) {
      return null;
    }
  }

  function systemTheme() {
    try {
      return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
        ? "dark"
        : "light";
    } catch (err) {
      return "light";
    }
  }

  function current() {
    return root.dataset.theme === "dark" ? "dark" : "light";
  }

  function syncMeta(theme) {
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute("content", theme === "dark" ? "#060b15" : "#f2f5fa");
    }
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    for (var i = 0; i < buttons.length; i += 1) {
      var btn = buttons[i];
      btn.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
      btn.setAttribute("aria-label", theme === "dark" ? "Mudar para tema claro" : "Mudar para tema escuro");
      btn.setAttribute("title", theme === "dark" ? "Tema claro" : "Tema escuro");
    }
  }

  function apply(theme) {
    root.dataset.theme = theme === "dark" ? "dark" : "light";
    syncMeta(root.dataset.theme);
  }

  function set(theme, persist) {
    apply(theme);
    if (persist !== false) {
      try {
        window.localStorage.setItem(KEY, current());
      } catch (err) {
        /* armazenamento indisponível (modo privado restrito): tema só nesta sessão */
      }
    }
  }

  function toggle() {
    set(current() === "dark" ? "light" : "dark");
  }

  // Aplica o tema salvo (ou o do sistema) antes da primeira pintura.
  apply(readSaved() || systemTheme());

  document.addEventListener("DOMContentLoaded", function () {
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    for (var i = 0; i < buttons.length; i += 1) {
      buttons[i].addEventListener("click", toggle);
    }
    syncMeta(current());
    // Acompanha mudanças do sistema enquanto o usuário não escolheu manualmente.
    if (window.matchMedia) {
      var media = window.matchMedia("(prefers-color-scheme: dark)");
      var onChange = function (event) {
        if (!readSaved()) {
          apply(event.matches ? "dark" : "light");
        }
      };
      if (media.addEventListener) {
        media.addEventListener("change", onChange);
      } else if (media.addListener) {
        media.addListener(onChange);
      }
    }
  });

  window.ANSTheme = {
    get: current,
    set: set,
    toggle: toggle,
    system: systemTheme,
  };
})();
