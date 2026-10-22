// Небольшие улучшения поверх страниц: без этого файла всё работает, только без числа во вкладке.
(function () {
  var baseTitle = document.title.replace(/^\(\d+\)\s*/, "");
  function showCount() {
    var node = document.getElementById("updates");
    var count = node ? parseInt(node.getAttribute("data-count") || "0", 10) : 0;
    document.title = count > 0 ? "(" + count + ") " + baseTitle : baseTitle;
  }
  document.addEventListener("htmx:afterSwap", showCount);
  document.addEventListener("DOMContentLoaded", showCount);
})();
