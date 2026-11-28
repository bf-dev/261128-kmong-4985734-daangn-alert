// Small progressive enhancements for the settings page. The page works without this file.
(function () {
  "use strict";

  var WON = 10000;

  function toWon(input) {
    var raw = (input.value || "").replace(/[^0-9]/g, "");
    if (!raw) { input.value = ""; return null; }
    return parseInt(raw, 10);
  }

  function displayWon(input) {
    var n = toWon(input);
    if (n === null) { input.value = ""; return; }
    input.value = n.toLocaleString("ko-KR");
  }

  // Price fields hold won amounts; typing 만원 is understood too ("50만" -> 500,000).
  function wirePrice(input) {
    if (!input) return;
    input.addEventListener("input", function () {
      var typed = input.value;
      if (/만\s*$/.test(typed)) {
        var num = parseInt(typed.replace(/[^0-9]/g, ""), 10);
        if (!isNaN(num)) input.value = (num * WON).toLocaleString("ko-KR");
        return;
      }
      var caretEnd = typed.length === input.value.length;
      displayWon(input);
      if (caretEnd) input.setSelectionRange(input.value.length, input.value.length);
    });
    input.addEventListener("blur", function () { displayWon(input); });
  }

  function setupForm(form) {
    if (!form) return;
    var min = form.querySelector('input[name="price_min"]');
    var max = form.querySelector('input[name="price_max"]');
    wirePrice(min);
    wirePrice(max);

    var presetRow = form.querySelector("[data-presets]");
    if (presetRow) {
      presetRow.addEventListener("click", function (ev) {
        var btn = ev.target.closest(".chip");
        if (!btn) return;
        var lo = btn.getAttribute("data-min");
        var hi = btn.getAttribute("data-max");
        min.value = lo ? parseInt(lo, 10).toLocaleString("ko-KR") : "";
        max.value = hi ? parseInt(hi, 10).toLocaleString("ko-KR") : "";
        presetRow.querySelectorAll(".chip").forEach(function (c) { c.classList.remove("is-active"); });
        btn.classList.add("is-active");
      });
    }

    form.querySelectorAll("[data-reset-price]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        min.value = "";
        max.value = "";
        if (presetRow) presetRow.querySelectorAll(".chip").forEach(function (c) { c.classList.remove("is-active"); });
      });
    });
  }

  setupForm(document.getElementById("add-form"));
  setupForm(document.getElementById("edit-form"));

  // Delete confirmation
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      if (!window.confirm(form.getAttribute("data-confirm"))) ev.preventDefault();
    });
  });

  // Edit dialog
  var dialog = document.getElementById("edit-dialog");
  var editForm = document.getElementById("edit-form");
  document.querySelectorAll(".kw-card [data-edit]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var card = btn.closest(".kw-card");
      var id = card.getAttribute("data-kw-id");
      editForm.action = "/keywords/" + id + "/update";
      editForm.elements.keyword.value = card.getAttribute("data-keyword") || "";
      editForm.elements.exclude.value = card.getAttribute("data-exclude") || "";
      editForm.elements.regions.value = card.getAttribute("data-regions") || "";
      var pmin = card.getAttribute("data-price-min");
      var pmax = card.getAttribute("data-price-max");
      editForm.elements.price_min.value = pmin ? parseInt(pmin, 10).toLocaleString("ko-KR") : "";
      editForm.elements.price_max.value = pmax ? parseInt(pmax, 10).toLocaleString("ko-KR") : "";
      if (dialog && dialog.showModal) dialog.showModal();
    });
  });
  var closeBtn = document.querySelector("[data-close-dialog]");
  if (closeBtn) closeBtn.addEventListener("click", function () { if (dialog) dialog.close(); });

  // Live status refresh (every 20 s, only the numbers)
  function refreshStatus() {
    fetch("/api/status", { headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        var map = { "st-last-cycle": d.last_cycle, "st-last-alert": d.last_alert, "st-total": d.alerts_total + "건" };
        Object.keys(map).forEach(function (id) {
          var el = document.getElementById(id);
          if (el) el.textContent = map[id];
        });
      })
      .catch(function () {});
  }
  if (document.getElementById("st-last-cycle")) {
    setInterval(refreshStatus, 20000);
  }
})();
