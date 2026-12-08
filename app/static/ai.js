/* Окно «Спросить ИИ» (шаблон _ai_chat.html). Ответы приходят с сервера /ai/ask. */
(function () {
  "use strict";
  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  function fmt(s) {  // экранирование + **жирный** + переносы; формулы $...$ дорисует KaTeX
    return esc(s).replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>").replace(/^#{1,4}\s*/gm, "").replace(/\n/g, "<br>");
  }
  function csrf() {
    var i = document.querySelector("input[name=csrf]");
    return i ? i.value : "";
  }
  function add(box, cls, html) {
    var d = document.createElement("div");
    d.className = "ai-msg " + cls;
    d.innerHTML = html;
    box.querySelector(".ai-log").appendChild(d);
    return d;
  }
  function ask(box, q) {
    q = (q || "").trim();
    if (!q || box.dataset.busy) return;
    var hist = JSON.parse(box.dataset.hist || "[]");
    add(box, "me", fmt(q));
    var wait = add(box, "bot wait", "ИИ думает…");
    box.dataset.busy = "1";
    box.querySelector(".ai-send").disabled = true;
    var fd = new FormData();
    fd.append("csrf", csrf()); fd.append("kind", box.dataset.kind); fd.append("oid", box.dataset.id);
    fd.append("q", q); fd.append("history", JSON.stringify(hist));
    fetch("/ai/ask", { method: "POST", body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json().catch(function () { return { error: "Сессия устарела — обновите страницу." }; }); })
      .catch(function () { return { error: "Нет связи с сервером LISTA." }; })
      .then(function (res) {
        wait.classList.remove("wait");
        if (res.error) { wait.classList.add("err"); wait.innerHTML = fmt(res.error); }
        else {
          wait.innerHTML = fmt(res.answer);
          if (window.renderMath) window.renderMath(wait);
          hist.push({ role: "user", content: q }, { role: "assistant", content: res.answer });
          box.dataset.hist = JSON.stringify(hist.slice(-6));
        }
        delete box.dataset.busy;
        box.querySelector(".ai-send").disabled = false;
      });
  }
  document.addEventListener("click", function (e) {
    var box = e.target.closest && e.target.closest(".ai-chat");
    if (!box) return;
    if (e.target.matches(".ai-quick button")) ask(box, e.target.dataset.q);
    if (e.target.matches(".ai-send")) {
      var ta = box.querySelector("textarea");
      ask(box, ta.value); ta.value = "";
    }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && e.target.matches(".ai-chat textarea")) {
      e.preventDefault();
      var box = e.target.closest(".ai-chat");
      ask(box, e.target.value); e.target.value = "";
    }
  });
})();
