/* Landing page motion: scroll reveal + gentle hero parallax.
   Progressive enhancement only — the page is complete without this file,
   and everything here is disabled for prefers-reduced-motion. */
(function () {
  "use strict";
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  if (reduced.matches) return;

  /* Scroll reveal */
  var revealEls = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window && revealEls.length) {
    var observer = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            entry.target.classList.add("is-visible");
            observer.unobserve(entry.target);
          }
        });
      },
      { threshold: 0.16, rootMargin: "0px 0px -6% 0px" }
    );
    revealEls.forEach(function (el) {
      el.classList.add("reveal-init");
      observer.observe(el);
    });
  }

  /* Hero parallax: floating cards drift a few px against the pointer */
  var media = document.querySelector(".hero-media");
  if (media && window.matchMedia("(pointer: fine)").matches) {
    var raf = null;
    media.addEventListener("pointermove", function (event) {
      if (raf) return;
      raf = window.requestAnimationFrame(function () {
        raf = null;
        var rect = media.getBoundingClientRect();
        var x = (event.clientX - rect.left) / rect.width - 0.5;
        var y = (event.clientY - rect.top) / rect.height - 0.5;
        media.style.setProperty("--px", x.toFixed(3));
        media.style.setProperty("--py", y.toFixed(3));
      });
    });
    media.addEventListener("pointerleave", function () {
      media.style.setProperty("--px", "0");
      media.style.setProperty("--py", "0");
    });
  }
})();
