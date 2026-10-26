// Небольшие улучшения поверх страниц. Без этого файла всё работает: формы отправляются сразу,
// уведомление скрывает CSS, число обновлений во вкладке не появляется.
(function () {
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Число непросмотренных обновлений в названии вкладки.
  var baseTitle = document.title.replace(/^\(\d+\)\s*/, "");
  function rememberTitle() { baseTitle = document.title.replace(/^\(\d+\)\s*/, ""); }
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
      // Обновлённый подбор или статус мог заменить форму: старое подтверждение больше не действует.
      if (!form.isConnected) {
        text.textContent = "Данные на странице обновились. Проверьте условия и подтвердите действие заново.";
        proceed.hidden = true;
        cancel.textContent = "Понятно";
        cancel.focus();
        return;
      }
      close();
      confirmed.add(form);
      form.requestSubmit();
    });
    dialog.showModal();
    cancel.focus();
  }
  // Слушатель на захвате: форму отправляет htmx на самой форме, и без остановки он успел бы раньше диалога.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.hasAttribute || !form.hasAttribute("data-confirm") || confirmed.has(form)) { return; }
    if (typeof HTMLDialogElement === "undefined") { return; }
    event.preventDefault();
    event.stopImmediatePropagation();
    askConfirm(form);
  }, true);

  // Уведомление скрывается через 5 секунд или по крестику.
  function hideToasts() {
    document.querySelectorAll(".toast").forEach(function (toast) {
      setTimeout(function () { toast.remove(); }, 5000);
    });
  }
  document.addEventListener("click", function (event) {
    var close = event.target.closest && event.target.closest(".toast-close");
    if (close) { close.closest(".toast").remove(); }
  });

  // Ползунки: закрашенная часть дорожки до бегунка. Значение считает браузер, цвет задаёт переменная --fill.
  function paintRange(input) {
    var min = parseFloat(input.min || "0");
    var max = parseFloat(input.max || "100");
    var share = max > min ? ((parseFloat(input.value) - min) / (max - min)) * 100 : 0;
    input.style.setProperty("--fill", Math.max(0, Math.min(100, share)) + "%");
  }
  // Кнопка «Наверх» в левом нижнем углу длинной ленты кредитов: появляется после прокрутки.
  function setupToTop() {
    var button = document.querySelector("[data-to-top]");
    if (!button) { return; }
    // У предков страницы есть анимация с transform: из них fixed считался бы от страницы, а не от окна.
    document.body.appendChild(button);
    function update() { button.hidden = window.scrollY < 600; }
    button.addEventListener("click", function () {
      var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      window.scrollTo({ top: 0, behavior: calm ? "auto" : "smooth" });
    });
    window.addEventListener("scroll", update, { passive: true });
    update();
  }
  // Фильтры и «Что если» на телефоне свёрнуты, чтобы кредиты были видны сразу; на широком экране раскрыты.
  function setupFolds() {
    if (!window.matchMedia || !window.matchMedia("(max-width: 720px)").matches) { return; }
    document.querySelectorAll("details[data-fold]").forEach(function (fold) { fold.open = false; });
  }
  function setupRanges() {
    document.querySelectorAll('input[type="range"]').forEach(function (input) {
      paintRange(input);
      input.addEventListener("input", function () { paintRange(input); });
      linkNumber(input);
    });
  }
  // Сумма и срок можно вписать цифрами: поле и ползунок связаны. Отправляется значение поля (у ползунка нет имени).
  function linkNumber(range) {
    var number = range.dataset.number ? document.getElementById(range.dataset.number) : null;
    if (!number) { return; }
    var low = parseFloat(range.min);
    var high = parseFloat(range.max);
    range.addEventListener("input", function () {
      number.value = range.value;
      number.dispatchEvent(new Event("input", { bubbles: true }));
    });
    number.addEventListener("input", function () {
      var typed = parseFloat(number.value);
      if (isFinite(typed)) {
        range.value = String(Math.max(low, Math.min(high, typed)));
        paintRange(range);
      }
    });
    number.addEventListener("change", function () {
      var typed = parseFloat(number.value);
      number.value = String(Math.round(isFinite(typed) ? Math.max(low, Math.min(high, typed)) : low));
      range.value = number.value;
      paintRange(range);
      keepOrder(number);
    });
    range.addEventListener("change", function () { keepOrder(number); });
  }
  // «От» не больше «до»: если одно значение обогнало другое, второе подтягивается к нему.
  function pullTo(other, value) {
    if (!other || other.value === value) { return; }
    other.value = value;
    var slider = document.querySelector('input[type="range"][data-number="' + other.id + '"]');
    if (slider) { slider.value = value; paintRange(slider); }
    other.dispatchEvent(new Event("input", { bubbles: true }));
  }
  function keepOrder(number) {
    var high = number.dataset.pairHigh ? document.getElementById(number.dataset.pairHigh) : null;
    var low = number.dataset.pairLow ? document.getElementById(number.dataset.pairLow) : null;
    if (high && parseFloat(number.value) > parseFloat(high.value)) { pullTo(high, number.value); }
    if (low && parseFloat(number.value) < parseFloat(low.value)) { pullTo(low, number.value); }
  }

  // Отметка нового ответа поддержки: кружок у вкладки и у новых сообщений в чате. Клиенту сервер говорит,
  // когда поддержка писала в последний раз (/pulse), а «прочитано» помнит этот браузер.
  var SEEN_KEY = "support-seen";
  var seenBefore = "";
  var STAFF_SEEN_KEY = "support-queue-seen";
  function readSeen(key) {
    try { return window.localStorage.getItem(key || SEEN_KEY) || ""; } catch (error) { return ""; }
  }
  function writeSeen(value, key) {
    try { if (value > readSeen(key)) { window.localStorage.setItem(key || SEEN_KEY, value); } } catch (error) { /* без памяти */ }
  }
  // Сотрудник поддержки смотрит раздел обращений (очередь или чат): всё, что пришло к этому моменту, он видел.
  function staffOnSupport() {
    return !document.hidden && /^\/bank\/support(\/(?!lookup)|$)/.test(window.location.pathname);
  }
  function markDot(link, on) {
    if (!link) { return; }
    link.classList.toggle("has-dot", on);
    var label = link.querySelector("[data-dot-label]");
    if (on && !label) {
      label = document.createElement("span");
      label.className = "sr-only";
      label.setAttribute("data-dot-label", "");
      label.textContent = ", есть новое";
      link.appendChild(label);
    } else if (!on && label) {
      label.remove();
    }
  }
  function chatOnScreen() {
    var chat = document.getElementById("chat");
    return chat && chat.hasAttribute("data-last-reply") && !document.hidden ? chat : null;
  }
  function applyPulse() {
    var pulse = document.getElementById("pulse");
    if (!pulse) { return; }
    var reply = pulse.getAttribute("data-reply") || "";
    var waiting = parseInt(pulse.getAttribute("data-waiting") || "0", 10);
    markDot(document.querySelector('.bottom-nav a[href="/support"]'), Boolean(reply) && reply > readSeen() && !chatOnScreen());
    // Кружок у «Обращений»: пришло новое сообщение клиента, которое сотрудник ещё не видел. Когда он открыл раздел, кружок гаснет
    // и вернётся только от следующего сообщения клиента.
    var lastClient = pulse.getAttribute("data-client") || "";
    var viewing = staffOnSupport();
    if (viewing && lastClient) { writeSeen(lastClient, STAFF_SEEN_KEY); }
    markDot(document.querySelector('.bottom-nav a[href="/bank/support"]'), waiting > 0 && !viewing && lastClient > readSeen(STAFF_SEEN_KEY));
  }
  // Новые ответы поддержки светятся точкой, пока человек их читает, и через несколько секунд на экране становятся прочитанными:
  // точка гаснет, и при следующем открытии чата (в том числе после перехода без перезагрузки) её уже нет.
  var READ_AFTER_MS = 3000;
  var readTimer = 0;
  function markRead() {
    readTimer = 0;
    var chat = chatOnScreen();
    if (!chat) { return; }
    chat.querySelectorAll(".bubble.is-new").forEach(function (bubble) { bubble.classList.remove("is-new"); });
    seenBefore = chat.getAttribute("data-last-reply") || seenBefore;
  }
  function markChatSeen() {
    var chat = chatOnScreen();
    if (!chat) { return; }
    var fresh = 0;
    chat.querySelectorAll('.bubble[data-from="support"]').forEach(function (bubble) {
      var isNew = bubble.getAttribute("data-at") > seenBefore;
      bubble.classList.toggle("is-new", isNew);
      if (isNew) { fresh += 1; }
    });
    writeSeen(chat.getAttribute("data-last-reply") || "");
    applyPulse();
    if (fresh && !readTimer) { readTimer = window.setTimeout(markRead, READ_AFTER_MS); }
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

  // Частичный запрос (опрос, отправка в чат) никогда не вставляет в блок целую страницу: так бывает, если сервер ответил
  // переходом на вход или страницей ошибки. Страницу в странице не показываем: открываем адрес ответа как обычную страницу.
  document.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail;
    var text = detail.xhr && detail.xhr.responseText;
    // Очереди банка опрашивают целую страницу и берут из неё блок через hx-select: для них страница в ответе нормальна.
    var picksBlock = Boolean(detail.elt && detail.elt.hasAttribute && detail.elt.hasAttribute("hx-select"));
    if (detail.boosted || picksBlock || typeof text !== "string" || !/<html[\s>]/i.test(text)) { return; }
    detail.shouldSwap = false;
    var address = detail.xhr.responseURL;
    if (address && address !== window.location.href) { window.location.assign(address); }
  });

  // Список предложений пересчитывается при движении ползунков: раскрытые блоки «Переплата и график платежей» остаются раскрытыми.
  var openRepayments = [];
  document.addEventListener("htmx:beforeSwap", function (event) {
    var target = event.detail.target;
    if (!target || target.id !== "offers-list") { return; }
    openRepayments = Array.prototype.map.call(target.querySelectorAll("details.repayment[open]"), function (item) { return item.getAttribute("data-key"); });
  });
  document.addEventListener("htmx:afterSwap", function (event) {
    var target = event.detail.target;
    if (!target || target.id !== "offers-list") { return; }
    openRepayments.forEach(function (key) {
      var item = target.querySelector('details.repayment[data-key="' + key + '"]');
      if (item) { item.open = true; }
    });
  });

  // Опрос скрытой вкладки не нужен: страница обновится при возвращении, а сервер и браузер не работают впустую.
  document.addEventListener("htmx:beforeRequest", function (event) {
    var trigger = event.detail.elt && event.detail.elt.getAttribute && event.detail.elt.getAttribute("hx-trigger");
    if (document.hidden && trigger && trigger.indexOf("every") !== -1) { event.preventDefault(); }
  });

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
    if (!state || Date.now() - state.at > 15000 || state.pages.indexOf(location.pathname) === -1) { return false; }
    if (location.hash) { return false; }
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
    return true;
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
      field.dispatchEvent(new Event("input", { bubbles: true }));
      field.focus();
      field.classList.add("filled");
      setTimeout(function () { field.classList.remove("filled"); }, 900);
    });
  }

  // Поле ввода чата: растёт по тексту, Enter отправляет, Shift+Enter переносит строку, выбранный файл виден в поле.
  // На устройстве с сенсорным экраном (основной указатель — палец) Enter остаётся переносом строки.
  function setupComposer() {
    var form = document.querySelector("form.composer");
    if (!form) { return; }
    var text = form.elements.text;
    var file = form.elements.file;
    var label = form.querySelector("[data-file-name]");
    function grow() {
      text.style.height = "auto";
      text.style.height = Math.min(text.scrollHeight, 160) + "px";
    }
    text.addEventListener("input", grow);
    text.addEventListener("keydown", function (event) {
      var touch = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
      if (event.key !== "Enter" || event.shiftKey || event.isComposing || touch) { return; }
      event.preventDefault();
      if (text.value.trim() || (file && file.files.length)) { form.requestSubmit(); }
    });
    if (file && label) {
      file.addEventListener("change", function () {
        label.textContent = file.files.length ? file.files[0].name : "";
        label.hidden = !file.files.length;
      });
    }
    grow();
  }

  // Лента чата прокручивается внутри себя. Новое сообщение (своё или чужое, пока вы внизу) показывает конец ленты,
  // а если вы читали выше, при обновлении лента остаётся на том же месте.
  var threadState = null;
  function chatThread() { return document.querySelector("#chat .chat-thread"); }
  function scrollChatToEnd() {
    var thread = chatThread();
    if (thread) { thread.scrollTop = thread.scrollHeight; }
  }
  document.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail;
    threadState = null;
    if (!detail.shouldSwap || !detail.target || detail.target.id !== "chat") { return; }
    var thread = detail.target.querySelector(".chat-thread");
    if (!thread) { return; }
    var config = detail.requestConfig || {};
    threadState = {
      top: thread.scrollTop,
      atEnd: thread.scrollHeight - thread.scrollTop - thread.clientHeight < 48,
      own: Boolean(config.verb) && config.verb !== "get"
    };
  });
  document.addEventListener("htmx:afterSwap", function () {
    var thread = chatThread();
    if (threadState && thread) { thread.scrollTop = threadState.atEnd || threadState.own ? thread.scrollHeight : threadState.top; }
    threadState = null;
  });

  // После успешной отправки поле очищается; при ошибке (сервер отвечает текстом ошибки в другое место) текст остаётся.
  document.addEventListener("htmx:afterRequest", function (event) {
    var form = event.detail.elt;
    if (!form || !form.classList || !form.classList.contains("composer")) { return; }
    var failed = !event.detail.successful || event.detail.xhr.getResponseHeader("HX-Retarget");
    var note = document.getElementById("composer-error");
    if (failed) { return; }
    if (note) { note.textContent = ""; }
    form.reset();
    var label = form.querySelector("[data-file-name]");
    if (label) { label.textContent = ""; label.hidden = true; }
    var text = form.elements.text;
    if (text) { text.style.height = "auto"; text.focus(); }
  });
  function composerNote(message) {
    var note = document.getElementById("composer-error");
    if (!note) { return; }
    var box = document.createElement("div");
    box.className = "error";
    box.setAttribute("role", "alert");
    box.textContent = message;
    note.replaceChildren(box);
  }
  document.addEventListener("htmx:responseError", function (event) {
    var form = event.detail.elt;
    if (form && form.classList && form.classList.contains("composer")) {
      composerNote(event.detail.xhr.status === 429 ? "Слишком часто. Подождите немного и отправьте снова." : "Сообщение не отправилось. Обновите страницу и попробуйте ещё раз.");
    }
  });
  document.addEventListener("htmx:sendError", function (event) {
    var form = event.detail.elt;
    if (form && form.classList && form.classList.contains("composer")) { composerNote("Нет связи с сервером. Сообщение осталось в поле, отправьте его снова."); }
  });

  // Переходы без перезагрузки: ссылки и формы идут через htmx (hx-boost на body), подменяется только блок #page.
  // Фон на шейдерах, значки и скрипты остаются живыми. Ответ с ошибкой проверки (400, 409) тоже страница, её показываем.
  var navigating = false;
  document.addEventListener("htmx:beforeRequest", function (event) {
    if (!event.detail.boosted) { return; }
    navigating = true;
    window.setTimeout(function () { if (navigating) { document.documentElement.classList.add("is-loading"); } }, 150);
  });
  function navigationDone() { navigating = false; document.documentElement.classList.remove("is-loading"); }
  document.addEventListener("htmx:afterRequest", function (event) { if (event.detail.boosted) { navigationDone(); } });
  document.addEventListener("htmx:sendError", navigationDone);
  document.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail;
    if (!detail.boosted) { return; }
    var text = detail.xhr && detail.xhr.responseText;
    var page = document.getElementById("page");
    if (typeof text !== "string" || text.indexOf('id="page"') === -1 || !page) {
      // Не страница (файл, пустой ответ): для перехода по ссылке открываем адрес обычным способом.
      detail.shouldSwap = false;
      var verb = detail.requestConfig && detail.requestConfig.verb;
      if (verb === "get" && detail.pathInfo && detail.pathInfo.requestPath) { window.location.assign(detail.pathInfo.requestPath); }
      return;
    }
    detail.shouldSwap = true;
    detail.isError = false;
    detail.target = page;
    detail.selectOverride = "#page > *";
    detail.swapOverride = "innerHTML";
    lastPolled = {};
  });

  function refresh() { showCount(); hideToasts(); countUp(); applyPulse(); markChatSeen(); }
  // Всё, что оживляет только что появившуюся страницу: при первой загрузке и после каждого перехода без перезагрузки.
  function pageReady() {
    rememberTitle();
    seenBefore = readSeen();
    refresh(); setupRanges(); setupFolds(); setupToTop(); revealPasswords(); setupDemoLogin(); setupComposer(); setupDraft(); scrollChatToEnd();
  }
  document.addEventListener("htmx:afterSwap", function (event) {
    if (event.detail.boosted) { return; }
    refresh();
  });
  document.addEventListener("htmx:afterSettle", function (event) {
    var detail = event.detail;
    if (!detail.boosted || !detail.target || detail.target.id !== "page") { return; }
    pageReady();
    if (!restoreScroll()) { window.scrollTo(0, 0); }
  });
  document.addEventListener("htmx:historyRestore", function () { pageReady(); });
  document.addEventListener("visibilitychange", function () { applyPulse(); markChatSeen(); });
  document.addEventListener("DOMContentLoaded", function () {
    pageReady(); restoreScroll(); intro();
  });
})();
