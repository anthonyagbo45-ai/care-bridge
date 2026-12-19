// Progressive enhancement: load a report preview into the side panel
// without leaving or reloading the video consultation page. Without
// JavaScript, the same links open the preview in a new tab.
(function () {
  "use strict";
  var container = document.getElementById("report-preview");
  var frame = document.getElementById("report-preview-frame");
  var title = document.getElementById("report-preview-title");
  var closeButton = document.getElementById("report-preview-close");
  if (!container || !frame || !closeButton) {
    return;
  }
  var lastLink = null;

  document.querySelectorAll("[data-report-preview]").forEach(function (link) {
    link.addEventListener("click", function (event) {
      event.preventDefault();
      lastLink = link;
      var name = link.getAttribute("data-report-name") || "Report";
      title.textContent = name;
      frame.title = "Report preview: " + name;
      frame.src = link.href;
      container.hidden = false;
      closeButton.focus();
    });
  });

  closeButton.addEventListener("click", function () {
    container.hidden = true;
    frame.removeAttribute("src");
    frame.title = "Report preview";
    title.textContent = "Report preview";
    if (lastLink) {
      lastLink.focus();
    }
  });
})();
