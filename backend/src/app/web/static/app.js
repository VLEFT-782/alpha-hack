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

  // Опрос не должен мигать: если ответ совпал с прошлым, блок не заменяется вовсе.
  var lastPolled = {};
  document.addEventListener("htmx:beforeSwap", function (event) {
    var trigger = event.detail.elt && event.detail.elt.getAttribute && event.detail.elt.getAttribute("hx-trigger");
    if (!trigger || trigger.indexOf("every") === -1) { return; }
    var key = event.detail.pathInfo && event.detail.pathInfo.requestPath;
    var text = event.detail.xhr && event.detail.xhr.responseText;
    if (!key || typeof text !== "string") { return; }
    // Время последней сверки меняется при каждом ответе и содержимым не считается: при
    // остальном совпадении обновляем только его, не трогая блок.
    var stable = text.replace(/<span data-volatile>[^<]*<\/span>/g, "");
    if (lastPolled[key] === stable) {
      event.detail.shouldSwap = false;
      var fresh = text.match(/<span data-volatile>([^<]*)<\/span>/);
      var current = event.detail.elt.querySelector("[data-volatile]");
      if (fresh && current) { current.textContent = fresh[1]; }
      return;
    }
    lastPolled[key] = stable;
  });

  // После отправки формы страница остаётся там, где человек её оставил: к тому же блоку, а при
  // ошибке — к сообщению об ошибке. Браузер сам прокручивает вверх, поэтому запоминаем место.
  var KEY = "scroll-anchor";
  function blockOf(node) {
    var host = node.closest("[id]");
    return host && host.id ? host : null;
  }
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.method || form.method.toLowerCase() !== "post" || form.hasAttribute("hx-post")) { return; }
    var block = blockOf(form);
    var state = {
      pages: [location.pathname, new URL(form.action, location.href).pathname],
      id: block ? block.id : "",
      top: block ? block.getBoundingClientRect().top : 0,
      y: window.scrollY,
      at: Date.now()
    };
    try { sessionStorage.setItem(KEY, JSON.stringify(state)); } catch (error) { /* без памяти */ }
  }, true);
  function restoreScroll() {
    var state = null;
    try {
      state = JSON.parse(sessionStorage.getItem(KEY) || "null");
      sessionStorage.removeItem(KEY);
    } catch (error) { state = null; }
    if (!state || Date.now() - state.at > 15000 || state.pages.indexOf(location.pathname) === -1) { return; }
    if (location.hash) { return; }
    var behavior = document.documentElement.style;
    behavior.scrollBehavior = "auto";
    var problem = document.querySelector('.error[role="alert"], .field-error');
    var block = state.id ? document.getElementById(state.id) : null;
    if (problem) {
      problem.scrollIntoView({ block: "center" });
    } else if (block) {
      window.scrollTo(0, window.scrollY + block.getBoundingClientRect().top - state.top);
    } else {
      window.scrollTo(0, state.y);
    }
    behavior.scrollBehavior = "";
  }

  // Появление страницы: один раз при открытии, не при обновлении опрашиваемых блоков.
  function intro() {
    if (reduced) { return; }
    document.body.classList.add("intro");
    setTimeout(function () { document.body.classList.remove("intro"); }, 1200);
  }

  // Демо-доступ на странице входа: нажатие подставляет почту и пароль и входит сразу.
  function setupDemoLogin() {
    document.querySelectorAll("[data-demo-login]").forEach(function (button) {
      button.addEventListener("click", function () {
        var form = document.getElementById("login-form");
        if (!form) { return; }
        form.elements.email.value = button.getAttribute("data-email");
        form.elements.password.value = button.getAttribute("data-password");
        form.requestSubmit();
      });
    });
  }

  // Черновик ответа поддержки: вставляется в поле сообщения без перехода по ссылке.
  function setupDraft() {
    var insert = document.querySelector("[data-draft-insert]");
    var source = document.getElementById("draft-text");
    var field = document.getElementById("text");
    if (!insert || !source || !field) { return; }
    insert.addEventListener("click", function (event) {
      event.preventDefault();
      field.value = source.textContent.trim();
      field.focus();
      field.classList.add("filled");
      setTimeout(function () { field.classList.remove("filled"); }, 900);
    });
  }

  function refresh() { showCount(); hideToasts(); countUp(); }
  document.addEventListener("htmx:afterSwap", refresh);
  document.addEventListener("DOMContentLoaded", function () {
    refresh(); setupHints(); revealPasswords(); setupDemoLogin(); setupDraft(); restoreScroll(); intro();
  });
})();
