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
      // Visitantes sin cuenta: la preferencia queda solo en este navegador.
      if (btn.getAttribute("data-persist") !== "true") return;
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

  // --- Tiempo real (SSE) ----------------------------------------------------------------------
  // Las tarjetas nuevas llegan a #live-buffer (oculto). Si el usuario está arriba se insertan
  // de inmediato al inicio de la lista; si no, se muestra el aviso "N noticias nuevas" y se
  // insertan al pulsarlo o al volver arriba, para no mover el contenido bajo su cursor.
  var TOP_THRESHOLD = 120;

  function atTop() {
    return window.scrollY <= TOP_THRESHOLD;
  }

  function liveParts() {
    return {
      list: document.getElementById("article-list"),
      buffer: document.getElementById("live-buffer"),
      pill: document.getElementById("new-articles-pill"),
    };
  }

  function pendingCards(p) {
    if (!p.buffer || !p.list) return [];
    return Array.prototype.filter.call(p.buffer.children, function (card) {
      return card.id && !p.list.querySelector("#" + CSS.escape(card.id));
    });
  }

  function updatePill() {
    var p = liveParts();
    if (!p.pill) return;
    var n = pendingCards(p).length;
    p.pill.hidden = n === 0;
    p.pill.querySelector(".pill-count").textContent = String(n);
    p.pill.querySelector(".pill-label").textContent = n === 1 ? "noticia nueva" : "noticias nuevas";
  }

  function flushLive() {
    var p = liveParts();
    if (!p.buffer || !p.list || !p.buffer.children.length) return;
    var frag = document.createDocumentFragment();
    // El buffer ya está en orden (la más nueva primero, por afterbegin).
    Array.prototype.slice.call(p.buffer.children).forEach(function (card) {
      var old = card.id && p.list.querySelector("#" + CSS.escape(card.id));
      if (old) old.remove(); // reenvío tras reconexión: queda la versión nueva
      frag.appendChild(card);
    });
    p.list.insertBefore(frag, p.list.firstChild);
    var empty = document.getElementById("empty-state");
    if (empty) empty.remove();
    updatePill();
  }

  function rememberEventId(elt, id) {
    // Si htmx recrea el EventSource (conexión CLOSED), el navegador no envía Last-Event-ID:
    // lo llevamos en la URL para que el servidor reenvíe lo perdido.
    var host = elt && elt.closest("[sse-connect]");
    if (!host || !/^\d+$/.test(id || "")) return;
    var url = new URL(host.getAttribute("sse-connect"), window.location.origin);
    url.searchParams.set("last_event_id", id);
    host.setAttribute("sse-connect", url.pathname + url.search);
  }

  function setLiveStatus(connected) {
    var status = document.getElementById("live-status");
    if (!status) return;
    var dot = status.querySelector(".live-dot");
    dot.classList.toggle("bg-emerald-500", connected);
    dot.classList.toggle("bg-slate-400", !connected);
    status.querySelector(".live-label").textContent = connected ? "En vivo" : "Reconectando…";
  }

  function setupLive() {
    document.body.addEventListener("htmx:sseOpen", function (evt) {
      setLiveStatus(true);
      var source = evt.detail && evt.detail.source;
      if (!source || source.__cyberinfoTracked) return;
      source.__cyberinfoTracked = true;
      source.addEventListener("sync", function (e) {
        rememberEventId(evt.target, e.lastEventId);
      });
    });
    document.body.addEventListener("htmx:sseError", function () {
      setLiveStatus(false);
    });
    document.body.addEventListener("htmx:sseMessage", function (evt) {
      if (!evt.target || evt.target.id !== "live-buffer") return;
      rememberEventId(evt.target, evt.detail && evt.detail.lastEventId);
      if (atTop()) flushLive();
      else updatePill();
    });
    document.body.addEventListener("click", function (evt) {
      if (!evt.target.closest || !evt.target.closest("#new-articles-pill")) return;
      flushLive();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    window.addEventListener(
      "scroll",
      function () {
        if (atTop()) flushLive();
      },
      { passive: true }
    );
    // El scroll infinito pagina por offset: si entraron noticias nuevas arriba, una página
    // puede repetir tarjetas ya mostradas. Se conserva la primera aparición.
    document.body.addEventListener("htmx:afterSettle", function () {
      var list = document.getElementById("article-list");
      if (!list) return;
      var seen = {};
      Array.prototype.slice.call(list.querySelectorAll(":scope > article")).forEach(function (card) {
        if (seen[card.id]) card.remove();
        seen[card.id] = true;
      });
    });
  }

  // --- Tooltips de gráficos -----------------------------------------------------------------
  // Marcas con data-tip-value/data-tip-label. Se insertan con textContent (datos no confiables).
  function setupVizTooltip() {
    var tip = document.getElementById("viz-tooltip");
    if (!tip) return;
    function show(target, x, y) {
      tip.querySelector(".tip-value").textContent = target.getAttribute("data-tip-value") || "";
      tip.querySelector(".tip-label").textContent = target.getAttribute("data-tip-label") || "";
      tip.hidden = false;
      var w = tip.offsetWidth, h = tip.offsetHeight;
      var left = Math.min(Math.max(8, x - w / 2), window.innerWidth - w - 8);
      var top = y - h - 12 < 8 ? y + 16 : y - h - 12;
      tip.style.left = left + "px";
      tip.style.top = top + "px";
    }
    function hide() { tip.hidden = true; }
    document.addEventListener("pointermove", function (e) {
      var t = e.target.closest && e.target.closest("[data-tip-value]");
      if (t) show(t, e.clientX, e.clientY); else hide();
    });
    document.addEventListener("focusin", function (e) {
      var t = e.target.closest && e.target.closest("[data-tip-value]");
      if (!t) return hide();
      var r = t.getBoundingClientRect();
      show(t, r.left + r.width / 2, r.top);
    });
    document.addEventListener("focusout", hide);
    window.addEventListener("scroll", hide, { passive: true });
  }

  document.addEventListener("DOMContentLoaded", setupVizTooltip);
  document.addEventListener("DOMContentLoaded", setupLive);
  document.addEventListener("DOMContentLoaded", setupThemeToggle);
  document.addEventListener("click", markRead);
  document.addEventListener("auxclick", markRead);
})();
