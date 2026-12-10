(function () {
  "use strict";

  // The guided tour on the demo (serve/tour.py). The server decides every step and draws the panel; this script
  // only helps the eye: it brings the marked element into view, opens the disclosure it sits in, and reloads a
  // panel left behind when a step ended in another window (a chart opens in one of its own).

  // Opens every closed disclosure around the element; says whether it opened any.
  function openDisclosures(el) {
    var opened = false;
    var d = el.closest("details");
    while (d) {
      opened = opened || !d.open;
      d.open = true;
      d = d.parentElement ? d.parentElement.closest("details") : null;
    }
    return opened;
  }

  function visible(el) {
    return typeof el.checkVisibility === "function" ? el.checkVisibility() : el.getClientRects().length > 0;
  }

  function show() {
    var el = document.querySelector("[data-tour-active]");
    if (!el) {
      return;
    }
    var opened = openDisclosures(el);
    // A section that keeps its content behind one disclosure (Setup's) shows it.
    var inner = el.querySelector(":scope > details");
    if (inner && !inner.open) {
      inner.open = true;
      opened = true;
    }
    // A sidebar link on a narrow screen sits in the closed Menu; the stylesheet marks the Menu button instead.
    if (el.closest(".site-menu") && !visible(el)) {
      el = document.querySelector(".nav-toggle") || el;
    }
    var reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var r = el.getBoundingClientRect();
    var h = window.innerHeight;
    var tall = r.height > h * 0.6;
    if (opened) {
      // Its height is still growing as it opens: line its top up with the top of the window unless it's there.
      if (r.top < 0 || r.top > h * 0.35) {
        el.scrollIntoView({ block: "start", behavior: reduce ? "auto" : "smooth" });
      }
      return;
    }
    // Left where it is when it is already in view (or, if taller than most of the window, its top is). Otherwise
    // centred, or a tall one to its top, where its summary line is.
    if (r.top >= 0 && (r.bottom <= h || (tall && r.top < h * 0.5))) {
      return;
    }
    el.scrollIntoView({ block: tall ? "start" : "center", behavior: reduce ? "auto" : "smooth" });
  }

  function recheck() {
    if (document.visibilityState !== "visible") {
      return;
    }
    var shown = document.body ? document.body.getAttribute("data-tour-step") : null;
    fetch("/tour/now", { headers: { Accept: "application/json" }, credentials: "same-origin" })
      .then(function (res) {
        return res.ok ? res.json() : null;
      })
      .then(function (data) {
        if (data && String(data.step) !== shown) {
          window.location.reload();
        }
      })
      .catch(function () {});
  }

  document.addEventListener("visibilitychange", recheck);
  // Back to a page the browser kept in memory shows its old panel; ask the server where the tour is.
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      recheck();
    }
  });
  window.addEventListener("focus", recheck);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", show);
  } else {
    show();
  }
})();
