/* Care Bridge dark/light choice.
   Loaded synchronously in <head> (CSP is script-src 'self', so no inline
   script) so the saved choice is applied before first paint — no flash.
   Until the user chooses, follow the device's prefers-color-scheme. */
(function () {
  "use strict";
  var KEY = "carebridge-theme";
  var root = document.documentElement;

  function stored() {
    try {
      var value = window.localStorage.getItem(KEY);
      return value === "dark" || value === "light" ? value : null;
    } catch (error) {
      return null;
    }
  }

  function deviceTheme() {
    return window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  function apply(theme) {
    root.setAttribute("data-theme", theme);
    var meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) {
      meta.setAttribute("content", theme);
    }
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    for (var i = 0; i < buttons.length; i += 1) {
      var dark = theme === "dark";
      buttons[i].setAttribute("aria-pressed", dark ? "true" : "false");
      buttons[i].setAttribute(
        "aria-label",
        dark ? "Switch to light mode" : "Switch to dark mode"
      );
      var label = buttons[i].querySelector("[data-theme-label]");
      if (label) {
        label.textContent = dark ? "Light" : "Dark";
      }
    }
  }

  apply(stored() || deviceTheme());

  document.addEventListener("DOMContentLoaded", function () {
    apply(root.getAttribute("data-theme") || deviceTheme());
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    for (var i = 0; i < buttons.length; i += 1) {
      buttons[i].addEventListener("click", function () {
        var next =
          root.getAttribute("data-theme") === "dark" ? "light" : "dark";
        try {
          window.localStorage.setItem(KEY, next);
        } catch (error) {
          /* Private browsing etc.: choice still applies for this page. */
        }
        apply(next);
      });
    }
  });

  /* If the user has not chosen, keep following the device setting. */
  var query = window.matchMedia("(prefers-color-scheme: dark)");
  if (query.addEventListener) {
    query.addEventListener("change", function () {
      if (!stored()) {
        apply(deviceTheme());
      }
    });
  }
})();
