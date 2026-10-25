// Эффекты на шейдерах Paper Shaders 0.0.82 (Apache-2.0, ADR-0022): живой фон, градиент блока и знак γ из жидкого серебра.
// Всё необязательно: без WebGL 2 или при сбое остаётся запасной вариант на CSS, а при «меньше движения» кадр рисуется один раз.
(function () {
  "use strict";

  var VENDOR = "/static/vendor/paper-shaders/";
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // Слабое устройство или экономия трафика: один статичный кадр вместо движения.
  var saveData = Boolean(navigator.connection && navigator.connection.saveData);
  var weak = (navigator.hardwareConcurrency || 4) <= 2;
  var still = reduced || saveData || weak;

  // Проверка создаёт настоящий контекст WebGL, а их у вкладки ограничено число: делаем её один раз и сразу отпускаем контекст.
  var webGl2 = null;
  function hasWebGl2() {
    if (webGl2 !== null) { return webGl2; }
    try {
      var context = document.createElement("canvas").getContext("webgl2");
      webGl2 = Boolean(context);
      var lose = context && context.getExtension("WEBGL_lose_context");
      if (lose) { lose.loseContext(); }
    } catch (error) { webGl2 = false; }
    return webGl2;
  }

  // Смонтированные холсты: после перехода на другую страницу блок уходит из документа, и его холст надо освободить,
  // иначе (особенно при одном кадре без движения) контексты копятся до лимита браузера, и самый старый гаснет.
  var live = [];
  function release(entry) {
    try { entry.mount.dispose(); } catch (error) { /* уже освобождён */ }
  }
  function sweep() {
    live = live.filter(function (entry) {
      if (entry.host.isConnected) { return true; }
      release(entry);
      return false;
    });
  }

  function number(value, fallback) {
    var parsed = parseFloat(value);
    return isNaN(parsed) ? fallback : parsed;
  }

  // Знак рисуется тем же шрифтом, что и в шапке, вписывается в холст по реальным размерам и отдаётся шейдеру как маска.
  function glyphUrl(glyph) {
    var size = 640;
    var canvas = document.createElement("canvas");
    canvas.width = size;
    canvas.height = size;
    var ctx = canvas.getContext("2d");
    var family = "'Gamma Glyph', Georgia, 'Times New Roman', serif";
    ctx.font = "700 400px " + family;
    var box = ctx.measureText(glyph);
    var width = box.actualBoundingBoxLeft + box.actualBoundingBoxRight;
    var height = box.actualBoundingBoxAscent + box.actualBoundingBoxDescent;
    var scale = Math.min(size * 0.7 / width, size * 0.7 / height);
    ctx.font = "700 " + Math.round(400 * scale) + "px " + family;
    box = ctx.measureText(glyph);
    width = box.actualBoundingBoxLeft + box.actualBoundingBoxRight;
    height = box.actualBoundingBoxAscent + box.actualBoundingBoxDescent;
    ctx.fillStyle = "#000";
    ctx.fillText(glyph, (size - width) / 2 + box.actualBoundingBoxLeft, (size - height) / 2 + box.actualBoundingBoxAscent);
    return new Promise(function (resolve, reject) {
      canvas.toBlob(function (blob) { return blob ? resolve(URL.createObjectURL(blob)) : reject(new Error("glyph")); }, "image/png");
    });
  }

  // ShaderMount принимает для картинок готовый элемент Image, а не ссылку.
  function loadImage(url) {
    return new Promise(function (resolve, reject) {
      var image = new Image();
      image.onload = function () { resolve(image); };
      image.onerror = function () { reject(new Error("image")); };
      image.src = url;
    });
  }

  function colorsOf(host) {
    return String(host.dataset.colors || "#e3f4d7,#bde6a3").split(",").map(function (c) { return c.trim(); });
  }

  // Один общий цикл кадров вместо встроенного, который рисует с частотой монитора (60–144 в секунду) отдельно для каждого блока.
  // Фон движется медленно, поэтому 12–24 кадра в секунду глазом не отличить, а нагрузка падает в разы. Цикл идёт по кадрам
  // браузера (ровный шаг, без дрожания таймера) и за один кадр рисует не больше одного блока, самого просроченного: работа
  // раскладывается по кадрам, и страница не подвисает, когда на ней сразу несколько эффектов. Если рисование блока дорогое,
  // его следующий кадр откладывается. Не рисуем в скрытой вкладке, когда блок вне экрана и когда человек 90 секунд ничего не
  // делает (кадр замирает до первого движения).
  var IDLE_MS = 90000;
  var SLEEP_MS = 400;
  var COST_FACTOR = 3;
  var lastActive = performance.now();
  ["pointermove", "pointerdown", "keydown", "scroll", "touchstart", "focus"].forEach(function (name) {
    window.addEventListener(name, function () { lastActive = performance.now(); }, { passive: true, capture: true });
  });

  var runners = [];
  var running = false;

  function step(now) {
    // Страницу заменил переход без перезагрузки: блок ушёл из документа, его цикл не нужен, холст освободит sweep.
    runners = runners.filter(function (runner) { return runner.host.isConnected; });
    if (!runners.length) { running = false; return; }
    var drawing = !document.hidden && now - lastActive < IDLE_MS;
    var chosen = null;
    runners.forEach(function (runner) {
      if (drawing && runner.visible && now >= runner.due && (!chosen || runner.due < chosen.due)) { chosen = runner; }
    });
    if (chosen) {
      var began = performance.now();
      chosen.frame += (now - chosen.last) * chosen.speed;
      chosen.mount.setFrame(chosen.frame);
      chosen.cost = chosen.cost * 0.7 + (performance.now() - began) * 0.3;
      chosen.last = now;
      chosen.due = now + Math.max(chosen.interval, chosen.cost * COST_FACTOR);
    }
    // Пока блок не рисуется, время идёт, но кадр не прыгает: при возвращении движение продолжается с того же места.
    runners.forEach(function (runner) { if (runner !== chosen && !(drawing && runner.visible)) { runner.last = now; } });
    if (drawing) { window.requestAnimationFrame(step); } else { window.setTimeout(function () { window.requestAnimationFrame(step); }, SLEEP_MS); }
  }

  function drive(mount, host, speed, fps) {
    live.push({ mount: mount, host: host });
    if (still || !speed) { return; }
    var runner = { mount: mount, host: host, speed: speed, interval: 1000 / fps, frame: mount.getCurrentFrame(), last: performance.now(), due: 0, cost: 0, visible: true };
    if ("IntersectionObserver" in window) {
      new IntersectionObserver(function (entries) { runner.visible = entries[0].isIntersecting; }).observe(host);
    }
    runners.push(runner);
    if (!running) { running = true; window.requestAnimationFrame(step); }
  }

  function sizing(modules, fit) {
    return {
      u_fit: modules.sizing.ShaderFitOptions[fit],
      u_rotation: 0, u_scale: 1, u_offsetX: 0, u_offsetY: 0, u_originX: 0.5, u_originY: 0.5, u_worldWidth: 0, u_worldHeight: 0,
    };
  }

  function mountMesh(modules, host) {
    var colors = colorsOf(host).map(modules.color.getShaderColorFromString);
    var uniforms = Object.assign({
      u_colors: colors,
      u_colorsCount: colors.length,
      u_distortion: number(host.dataset.distortion, 0.8),
      u_swirl: number(host.dataset.swirl, 0.2),
      u_grainMixer: 0,
      u_grainOverlay: 0,
    }, sizing(modules, "cover"));
    var mount = new modules.mount.ShaderMount(host, modules.mesh.meshGradientFragmentShader, uniforms, {}, 0, number(host.dataset.frame, 0), 1, number(host.dataset.pixels, 120000));
    drive(mount, host, number(host.dataset.speed, 0.2), number(host.dataset.fps, 20));
  }

  // В Paper Shaders тёмная полоса металла зашита в код шейдера (почти чёрная), и на зелёной панели знак выглядит тяжёлым.
  // Подменяем в тексте шейдера на лету две базовые краски: почти белое серебро и светло-серебристую тень с лёгкой мятой,
  // чтобы знак вливался в зелёную гамму. Сам файл библиотеки не правится; если строки в новой версии выглядят иначе,
  // подмена не срабатывает и остаётся исходный металл.
  var LIGHT_METAL = "vec3 color1 = vec3(.99, 1., .995);";
  var SILVER_METAL = "vec3 color2 = vec3(.8, .88, .85 + .06 * smoothstep(.7, 1.3, diagTLtoBR));";
  function silverMetal(source) {
    var patched = source.replace(/vec3 color1 = vec3\([^;]*\);/, LIGHT_METAL).replace(/vec3 color2 = vec3\([^;]*\);/, SILVER_METAL);
    return patched.indexOf(SILVER_METAL) === -1 || patched.indexOf(LIGHT_METAL) === -1 ? source : patched;
  }

  function mountLogo(modules, metal, host, image) {
    var uniforms = Object.assign({
      u_colorBack: modules.color.getShaderColorFromString(host.dataset.back || "#00000000"),
      u_colorTint: modules.color.getShaderColorFromString(host.dataset.tint || "#f2ffe9"),
      u_image: image,
      u_contour: 0.4,
      u_distortion: 0.07,
      u_softness: 0.1,
      u_repetition: 2,
      u_shiftRed: 0.06,
      u_shiftBlue: 0.06,
      u_angle: 70,
      u_isImage: true,
      u_shape: metal.LiquidMetalShapes.none,
    }, sizing(modules, "contain"));
    var mount = new modules.mount.ShaderMount(host, silverMetal(metal.liquidMetalFragmentShader), uniforms, { alpha: true, premultipliedAlpha: true }, 0, number(host.dataset.frame, 0), 2, 512 * 512, ["u_image"]);
    drive(mount, host, number(host.dataset.speed, 0.6), number(host.dataset.fps, 30));
  }

  // Буква-запас показывается, только когда шейдер не заработал: пока он грузится, место пустое, и ничего не перескакивает.
  function giveUp(hosts) {
    hosts.forEach(function (host) { if (host.dataset.shader === "logo") { host.classList.add("shader-failed"); } });
  }

  function start(hosts) {
    var VENDOR_FILES = ["shader-mount.js", "shader-sizing.js", "get-shader-color-from-string.js", "shaders/mesh-gradient.js"];
    Promise.all(VENDOR_FILES.map(function (file) { return import(VENDOR + file); })).then(function (loaded) {
      var modules = { mount: loaded[0], sizing: loaded[1], color: loaded[2], mesh: loaded[3] };
      var logos = hosts.filter(function (host) { return host.dataset.shader === "logo"; });
      hosts.forEach(function (host) {
        if (host.dataset.shader !== "mesh") { return; }
        try { mountMesh(modules, host); host.classList.add("shader-ready"); } catch (error) { /* остаётся CSS-фон */ }
      });
      // Знак готовится после фона и после первой отрисовки страницы: обработка картинки тяжёлая и не должна мешать появлению входа.
      var logoSetup = logos.length
        ? new Promise(function (resolve) { window.setTimeout(resolve, 150); }).then(function () {
            var glyph = logos[0].dataset.glyph || "γ";
            var fontReady = document.fonts && document.fonts.load ? document.fonts.load("700 400px 'Gamma Glyph'", glyph).catch(function () { return []; }) : Promise.resolve([]);
            return Promise.all([import(VENDOR + "shaders/liquid-metal.js"), fontReady.then(function () { return glyphUrl(glyph); })]);
          }).then(function (pair) {
            return pair[0].toProcessedLiquidMetal(pair[1]).then(function (result) { return loadImage(URL.createObjectURL(result.pngBlob)); }).then(function (image) { return { metal: pair[0], image: image }; });
          })
        : Promise.resolve(null);
      logoSetup.then(function (logo) {
        if (!logo) { return; }
        logos.forEach(function (host) {
          try { mountLogo(modules, logo.metal, host, logo.image); host.classList.add("shader-ready"); } catch (error) { giveUp([host]); }
        });
      }).catch(function () { giveUp(logos); });
    }).catch(function () { giveUp(hosts); /* эффекты не загрузились: интерфейс работает без них */ });
  }

  // Блоки на странице ищем при загрузке и после каждого перехода без перезагрузки (htmx): смонтированные пропускаем.
  function scan() {
    sweep();
    var fresh = Array.prototype.slice.call(document.querySelectorAll("[data-shader]:not([data-shader-mounted])"));
    if (!fresh.length) { return; }
    if (!hasWebGl2()) { giveUp(fresh); return; }
    fresh.forEach(function (host) { host.setAttribute("data-shader-mounted", ""); });
    start(fresh);
  }
  document.addEventListener("htmx:afterSettle", scan);
  document.addEventListener("htmx:historyRestore", scan);
  scan();
}());
