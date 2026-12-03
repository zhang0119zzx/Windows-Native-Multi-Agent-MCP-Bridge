// AgentBridge Manager: small progressive enhancements. Every action also works as a plain form.
(function () {
  "use strict";

  // Confirmation for destructive or risky actions: <form data-confirm="...">
  document.addEventListener("submit", function (event) {
    var form = event.target;
    var message = form.getAttribute("data-confirm");
    if (message && !window.confirm(message)) {
      event.preventDefault();
      return;
    }
    // Long-running actions (health check, MCP registration): disable the button and show progress.
    var busy = form.getAttribute("data-busy");
    if (busy) {
      var buttons = form.querySelectorAll("button");
      for (var i = 0; i < buttons.length; i++) {
        buttons[i].disabled = true;
      }
      var submitter = event.submitter;
      if (submitter) {
        submitter.textContent = busy;
      }
    }
  });

  // Copy buttons: <button data-copy="#element-id">
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-copy]");
    if (!button) {
      return;
    }
    var target = document.querySelector(button.getAttribute("data-copy"));
    if (!target) {
      return;
    }
    var text = target.value !== undefined ? target.value : target.textContent;
    var done = function () {
      var old = button.textContent;
      button.textContent = "已复制";
      setTimeout(function () { button.textContent = old; }, 1500);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done);
    } else if (target.select) {
      target.select();
      document.execCommand("copy");
      done();
    }
  });

  // Custom adapter field shown only when "custom" is selected.
  var adapterSelect = document.getElementById("adapter-select");
  var customRow = document.getElementById("adapter-custom-row");
  if (adapterSelect && customRow) {
    var sync = function () { customRow.hidden = adapterSelect.value !== "__custom__"; };
    adapterSelect.addEventListener("change", sync);
    sync();
  }

  // Same pattern for the model picker: the free-text field only shows for "自定义…".
  var modelSelect = document.getElementById("model-select");
  var modelCustomRow = document.getElementById("model-custom-row");
  if (modelSelect && modelCustomRow) {
    var syncModel = function () { modelCustomRow.hidden = modelSelect.value !== "__custom__"; };
    modelSelect.addEventListener("change", syncModel);
    syncModel();
  }

  // Optional auto refresh (5 s) on pages marked with data-autorefresh.
  var box = document.getElementById("autorefresh");
  if (box && document.body.hasAttribute("data-autorefresh")) {
    var key = "agentbridge.autorefresh";
    box.checked = window.localStorage.getItem(key) === "1";
    box.addEventListener("change", function () {
      window.localStorage.setItem(key, box.checked ? "1" : "0");
    });
    setInterval(function () {
      if (box.checked && !document.hidden) {
        window.location.reload();
      }
    }, 5000);
  }
})();
