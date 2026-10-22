// Небольшие улучшения поверх страниц. Без этого файла всё работает: формы отправляются сразу,
// уведомление скрывает CSS, число во вкладке и подсказки показа не появляются.
(function () {
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Число непросмотренных обновлений в названии вкладки.
  var baseTitle = document.title.replace(/^\(\d+\)\s*/, "");
  function showCount() {
    var node = document.getElementById("updates");
    var count = node ? parseInt(node.getAttribute("data-count") || "0", 10) : 0;
    document.title = count > 0 ? "(" + count + ") " + baseTitle : baseTitle;
  }

  // Подтверждение необратимых действий: форма с data-confirm спрашивает в диалоге.
  var confirmed = new WeakSet();
  function askConfirm(form) {
    var dialog = document.createElement("dialog");
    dialog.className = "confirm";
    var text = document.createElement("p");
    text.textContent = form.getAttribute("data-confirm");
    var actions = document.createElement("div");
    actions.className = "actions";
    var cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "secondary";
    cancel.textContent = "Отмена";
    var proceed = document.createElement("button");
    proceed.type = "button";
    proceed.textContent = "Продолжить";
    actions.append(cancel, proceed);
    dialog.append(text, actions);
    document.body.appendChild(dialog);
    function close() { dialog.close(); dialog.remove(); }
    cancel.addEventListener("click", close);
    dialog.addEventListener("cancel", function () { dialog.remove(); });
    proceed.addEventListener("click", function () {
      close();
      // Пока диалог открыт, опрос статуса мог заменить блок вместе с формой: тогда ищем
      // ту же форму по адресу; если её больше нет, состояние изменилось — показываем новое.
      var action = form.getAttribute("action");
      var target = form.isConnected ? form : document.querySelector('form[action="' + action + '"]');
      if (!target) { window.location.reload(); return; }
      confirmed.add(target);
      target.requestSubmit();
    });
    dialog.showModal();
    cancel.focus();
  }
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.hasAttribute || !form.hasAttribute("data-confirm") || confirmed.has(form)) { return; }
    if (typeof HTMLDialogElement === "undefined") { return; }
    event.preventDefault();
    askConfirm(form);
  });

  // Уведомление скрывается через 5 секунд.
  function hideToasts() {
    document.querySelectorAll(".toast").forEach(function (toast) {
      setTimeout(function () { toast.remove(); }, 5000);
    });
  }

  // Число вероятности плавно доходит до значения; один раз на значение.
  var counted = {};
  function countUp() {
    document.querySelectorAll("[data-count-to]").forEach(function (node) {
      var target = parseInt(node.getAttribute("data-count-to"), 10);
      var key = node.getAttribute("data-count-key") || "";
      if (reduced || counted[key] === target || isNaN(target)) { return; }
      counted[key] = target;
      var start = performance.now();
      function frame(now) {
        var progress = Math.min((now - start) / 700, 1);
        node.textContent = Math.round(target * progress) + "%";
        if (progress < 1) { requestAnimationFrame(frame); }
      }
      requestAnimationFrame(frame);
    });
  }

  // Подсказки для показа: переключатель есть только в режиме показа; выбор помнит браузер.
  function setupHints() {
    var toggle = document.querySelector("[data-hints-toggle]");
    if (!toggle) { return; }
    function apply(on) {
      document.body.classList.toggle("show-hints", on);
      toggle.setAttribute("aria-pressed", on ? "true" : "false");
    }
    var stored = false;
    try { stored = window.localStorage.getItem("hints") === "1"; } catch (error) { stored = false; }
    apply(stored);
    toggle.addEventListener("click", function () {
      var on = !document.body.classList.contains("show-hints");
      apply(on);
      try { window.localStorage.setItem("hints", on ? "1" : "0"); } catch (error) { /* без памяти */ }
    });
  }

  // «Показать пароль»: на телефоне набирать длинный пароль вслепую неудобно.
  function revealPasswords() {
    document.querySelectorAll('input[type="password"]').forEach(function (field) {
      if (field.parentElement.classList.contains("password-wrap")) { return; }
      var wrap = document.createElement("div");
      wrap.className = "password-wrap";
      field.parentNode.insertBefore(wrap, field);
      wrap.appendChild(field);
      var toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "reveal";
      toggle.textContent = "Показать";
      toggle.addEventListener("click", function () {
        var shown = field.type === "text";
        field.type = shown ? "password" : "text";
        toggle.textContent = shown ? "Показать" : "Скрыть";
      });
      wrap.appendChild(toggle);
    });
  }

  function refresh() { showCount(); hideToasts(); countUp(); }
  document.addEventListener("htmx:afterSwap", refresh);
  document.addEventListener("DOMContentLoaded", function () { refresh(); setupHints(); revealPasswords(); });
})();
