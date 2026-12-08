/* LISTA — скрипт страницы прохождения теста.
 * Таймер, плавная навигация между вопросами (без перезагрузки страницы, чтобы
 * сохранялся полноэкранный режим), контроль ухода со страницы, запрет копирования.
 * Настройки берутся из data-атрибутов элемента #attempt-page.
 */
(function () {
  "use strict";
  var AWAY_MS = 2000;           // уход короче — не считается (всплывающие уведомления и т.п.)
  var S = { iv: null, away: null, tmr: null, sent: false, navigating: false, loaded: false };

  function root() { return document.getElementById("attempt-page"); }
  function cfg() { var r = root(); return r ? r.dataset : null; }
  function proctored() { var d = cfg(); return d && d.proctor && d.proctor !== "off"; }

  // ───────────── события контроля ─────────────
  function send(kind, dur, beacon) {
    var d = cfg();
    if (!d || !proctored()) return Promise.resolve(null);
    var fd = new FormData();
    fd.append("csrf", d.csrf); fd.append("kind", kind);
    fd.append("duration", String(Math.round(dur || 0))); fd.append("pos", d.pos || "0");
    var url = "/attempt/" + d.aid + "/event";
    if (beacon && navigator.sendBeacon) { navigator.sendBeacon(url, fd); return Promise.resolve(null); }
    return fetch(url, { method: "POST", body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); }).then(handle).catch(function () { return null; });
  }

  function handle(st) {
    if (!st) return st;
    var d = cfg();
    if (st.blocked) { leave(location.href); return st; }
    if (st.finished && d) { leave("/attempt/" + d.aid + "/result"); return st; }
    showWarn(st.violations, st.limit, st.mode);
    return st;
  }

  function showWarn(n, limit, mode) {
    var el = document.getElementById("pwarn");
    if (!el || !n || (mode !== "warn" && mode !== "finish")) return;
    var t = "Зафиксирован уход со страницы теста. Нарушений: " + n;
    t += mode === "finish" ? " из " + limit + ". При " + limit + " тест будет завершён автоматически."
                           : ". Преподаватель видит все нарушения.";
    el.textContent = t; el.hidden = false;
  }

  function goneAway() {
    if (S.away || S.navigating || !proctored()) return;
    S.away = Date.now(); S.sent = false;
    S.tmr = setTimeout(function () { if (S.away) { S.sent = true; send("away", 0, true); } }, AWAY_MS);
  }

  function cameBack() {
    if (!S.away || document.visibilityState !== "visible" || !document.hasFocus()) return;
    var ms = Date.now() - S.away, wasSent = S.sent;
    clearTimeout(S.tmr); S.away = null;
    if (ms < AWAY_MS && !wasSent) return;
    send(wasSent ? "back" : "away", ms / 1000);
  }

  // ───────────── полноэкранный режим ─────────────
  function fsSupported() { return !!(document.fullscreenEnabled && document.documentElement.requestFullscreen); }

  function overlay(show) {
    var ov = document.getElementById("fsov");
    if (!ov && show) {
      ov = document.createElement("div"); ov.id = "fsov";
      ov.innerHTML = '<div class="box"><h2>Тест проходит в полноэкранном режиме</h2>' +
        '<p>Не выходите из полноэкранного режима и не переключайтесь на другие окна — это фиксируется.</p>' +
        '<button type="button" class="big">Продолжить в полноэкранном режиме</button></div>';
      ov.querySelector("button").addEventListener("click", function () {
        document.documentElement.requestFullscreen().catch(function () {});
      });
      document.body.appendChild(ov);
    }
    if (ov) ov.hidden = !show;
  }

  function fsCheck() {
    var d = cfg();
    if (!d || d.fullscreen !== "1") { overlay(false); return; }
    if (!fsSupported()) { send("fullscreen_unsupported"); return; }  // телефоны iOS и т.п.
    overlay(!document.fullscreenElement);
  }

  document.addEventListener("fullscreenchange", function () {
    var d = cfg();
    if (!d || d.fullscreen !== "1" || S.navigating) return;
    if (document.fullscreenElement) { overlay(false); }
    else { send("fullscreen_exit"); overlay(true); }
  });

  // ───────────── навигация без перезагрузки ─────────────
  function leave(url) {
    S.navigating = true; clearInterval(S.iv); clearInterval(S.qiv);
    if (document.fullscreenElement) { document.exitFullscreen().catch(function () {}); }
    location.assign(url);
  }

  function softGo(url, opts, fallback) {
    return fetch(url, Object.assign({ credentials: "same-origin" }, opts || {}))
      .then(function (r) { return r.text().then(function (h) { return { url: r.url, html: h }; }); })
      .then(function (res) {
        var doc = new DOMParser().parseFromString(res.html, "text/html");
        if (!doc.getElementById("attempt-page")) { leave(res.url); return; }  // результат, отказ и т.п.
        document.querySelector("main").innerHTML = doc.querySelector("main").innerHTML;
        document.title = doc.title;
        history.replaceState(null, "", res.url);
        window.scrollTo(0, 0);
        init(false);
      })
      .catch(function () { S.navigating = true; if (fallback) fallback(); else location.assign(url); });
  }

  function submitForm(form) {
    softGo(form.action, { method: "POST", body: new FormData(form) }, function () { form.submit(); });
  }

  document.addEventListener("submit", function (e) {
    var f = e.target;
    if (!root() || !root().contains(f) || (f.method || "").toLowerCase() !== "post") return;
    e.preventDefault();
    // без возврата: пропуск вопроса без ответа — только по второму нажатию
    var d = cfg(), go = f.querySelector("[name=go]");
    var hasInputs = f.querySelector("input[name=option], input[name=opt], select.msel");
    var picked = f.querySelector("input[name=option]:checked, input[name=opt]:checked") ||
                 [].some.call(f.querySelectorAll("select.msel"), function (x) { return x.value; });
    if (d.sequential === "1" && go && go.value === "next" && !f.dataset.skipOk && hasInputs && !picked) {
      var note = document.getElementById("skipnote");
      if (note) { note.hidden = false; f.dataset.skipOk = "1"; return; }
    }
    submitForm(f);
  });

  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[href^='/attempt/']");
    if (!a || !root() || !root().contains(a)) return;
    e.preventDefault();
    softGo(a.getAttribute("href"));
  });

  // ───────────── запрет копирования ─────────────
  function noCopy() { var d = cfg(); return d && d.nocopy === "1"; }
  ["copy", "cut"].forEach(function (ev) {
    document.addEventListener(ev, function (e) {
      if (!noCopy()) return;
      e.preventDefault(); send("copy");
    });
  });
  document.addEventListener("contextmenu", function (e) {
    if (noCopy() && root() && root().contains(e.target)) e.preventDefault();
  });

  // ───────────── таймер и клавиши ─────────────
  function startTimer() {
    clearInterval(S.iv);
    var d = cfg(), el = document.getElementById("timer");
    if (!d || d.secondsLeft === "" || d.secondsLeft === undefined || !el) return;
    var end = Date.now() + parseInt(d.secondsLeft, 10) * 1000;
    function tick() {
      var s = Math.max(0, Math.round((end - Date.now()) / 1000));
      var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), sec = s % 60;
      el.textContent = (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(sec).padStart(2, "0");
      el.classList.toggle("low", s <= 60);
      if (s <= 0) {
        clearInterval(S.iv);
        var q = document.getElementById("qform"), f = document.getElementById("finishform");
        if (q) { q.querySelector("[name=go]").value = "timeout"; submitForm(q); }
        else if (f) { submitForm(f); }
        else { leave("/attempt/" + d.aid + "/result"); }
      }
    }
    S.iv = setInterval(tick, 500); tick();
  }

  function startQTimer() {
    clearInterval(S.qiv);
    var d = cfg(), el = document.getElementById("qtimer"), bar = document.getElementById("qbar");
    if (!d || d.qSecondsLeft === "" || d.qSecondsLeft === undefined || !el) return;
    var total = parseInt(d.qSecondsLeft, 10), end = Date.now() + total * 1000;
    function tick() {
      var s = Math.max(0, Math.round((end - Date.now()) / 1000));
      el.textContent = Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
      el.classList.toggle("low", s <= 10);
      if (bar && total > 0) { bar.style.width = (100 * s / total) + "%"; bar.style.background = s <= 10 ? "#d9534f" : ""; }
      if (s <= 0) {
        clearInterval(S.qiv);
        var q = document.getElementById("qform");
        if (q) { q.querySelector("[name=go]").value = "qtimeout"; submitForm(q); }
      }
    }
    S.qiv = setInterval(tick, 250); tick();
  }

  document.addEventListener("keydown", function (e) {
    if (!root() || (e.target.tagName === "INPUT" && e.target.type !== "radio") || e.target.tagName === "TEXTAREA") return;
    if (e.target.tagName === "SELECT") return;
    var radios = root().querySelectorAll("input[name=option]:not([disabled]), input[name=opt]:not([disabled])");
    var n = parseInt(e.key, 10);
    if (n >= 1 && n <= radios.length) {
      var r = radios[n - 1];
      r.checked = r.type === "checkbox" ? !r.checked : true;
    }
  });

  // ───────────── слежение за уходом ─────────────
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") goneAway(); else cameBack();
  });
  window.addEventListener("blur", goneAway);
  window.addEventListener("focus", cameBack);
  window.addEventListener("pagehide", function () { if (!S.navigating && root()) send("unload", 0, true); });

  function init(full) {
    var d = cfg();
    if (!d) return;
    if (window.renderMath) window.renderMath(document.querySelector("main"));
    startTimer();
    startQTimer();
    if (full && !S.loaded) { S.loaded = true; send("load"); }
    fsCheck();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { init(true); });
  else init(true);
})();
