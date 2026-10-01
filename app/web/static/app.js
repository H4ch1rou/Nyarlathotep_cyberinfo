// JS mínimo sin inline (CSP: script-src 'self').
(function () {
  function csrfToken() {
    try {
      return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRF-Token"] || "";
    } catch (e) {
      return "";
    }
  }

  function setupThemeToggle() {
    var btn = document.getElementById("theme-toggle");
    if (!btn) return;
    btn.addEventListener("click", function () {
      var root = document.documentElement;
      var next = root.classList.contains("dark") ? "light" : "dark";
      root.classList.toggle("dark", next === "dark");
      root.setAttribute("data-theme", next);
      try { window.localStorage.setItem("theme", next); } catch (e) { /* ignorar */ }
      var body = new URLSearchParams({ theme: next });
      fetch("/prefs/theme", {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken() },
        body: body,
        credentials: "same-origin",
      });
    });
  }

  // Al abrir el link original (clic, clic central o Enter) se registra la lectura en segundo
  // plano; la navegación no se bloquea porque el link abre en otra pestaña.
  function markRead(event) {
    var link = event.target.closest && event.target.closest("a[data-mark-read]");
    if (!link || (event.type === "auxclick" && event.button !== 1)) return;
    var id = link.getAttribute("data-mark-read");
    if (!/^\d+$/.test(id)) return;
    var url = "/articles/" + id + "/read";
    var card = document.getElementById("article-" + id);
    if (window.htmx && card && link.getAttribute("data-mark-read-swap") !== "false") {
      window.htmx.ajax("POST", url, { source: link, target: card, swap: "outerHTML" });
    } else {
      fetch(url, {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken() },
        credentials: "same-origin",
        keepalive: true,
      });
    }
  }

  document.addEventListener("DOMContentLoaded", setupThemeToggle);
  document.addEventListener("click", markRead);
  document.addEventListener("auxclick", markRead);
})();
