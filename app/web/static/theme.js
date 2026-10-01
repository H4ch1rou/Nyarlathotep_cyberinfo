// Se carga de forma síncrona en <head> para evitar parpadeo: aplica el tema "system".
(function () {
  var root = document.documentElement;
  var pref = root.getAttribute("data-theme") || "system";
  if (pref === "system") {
    try {
      var stored = window.localStorage.getItem("theme");
      if (stored === "dark" || stored === "light") pref = stored;
    } catch (e) { /* almacenamiento no disponible */ }
  }
  if (pref === "system") {
    pref = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  root.classList.toggle("dark", pref === "dark");
})();
