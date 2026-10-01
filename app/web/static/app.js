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

  document.addEventListener("DOMContentLoaded", setupThemeToggle);
})();
