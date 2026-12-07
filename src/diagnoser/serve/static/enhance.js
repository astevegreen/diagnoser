(function () {
  "use strict";

  var SEVERITY_LABELS = {
    0: "None",
    1: "Very mild",
    2: "Very mild",
    3: "Mild",
    4: "Mild",
    5: "Moderate",
    6: "Moderate",
    7: "Severe",
    8: "Severe",
    9: "Very severe",
    10: "Worst imaginable",
  };

  function findOmitCheckbox(sliderId) {
    if (!sliderId) {
      return null;
    }
    var boxes = document.querySelectorAll('input[type="checkbox"][data-omit-range]');
    for (var i = 0; i < boxes.length; i += 1) {
      if (boxes[i].dataset.omitRange === sliderId) {
        return boxes[i];
      }
    }
    return null;
  }

  function syncRange(slider, clearOmit) {
    var outId = slider.dataset.rangeOutput;
    var out = outId ? document.getElementById(outId) : null;
    var omit = findOmitCheckbox(slider.id);
    if (clearOmit && omit && omit.checked) {
      omit.checked = false;
    }
    slider.style.setProperty("--attr-min", slider.min || "0");
    slider.style.setProperty("--attr-max", slider.max || "10");
    slider.style.setProperty("--control-value", slider.value);
    var text;
    if (omit && omit.checked) {
      text = "Not rated";
    } else {
      var val = Number(slider.value);
      var label = Object.prototype.hasOwnProperty.call(SEVERITY_LABELS, val) ? SEVERITY_LABELS[val] : "";
      text = label ? val + " \u2014 " + label : String(slider.value);
    }
    if (out) {
      out.textContent = text;
    }
    slider.setAttribute("aria-valuetext", text);
  }

  function applyChip(btn) {
    var targetId = btn.dataset.chipTarget;
    var input = targetId ? document.getElementById(targetId) : null;
    if (!input) {
      return;
    }
    var val = (btn.dataset.chipValue || btn.textContent || "").trim();
    if (!val) {
      return;
    }
    var mode = btn.dataset.chipMode || "append";
    if (mode === "replace") {
      input.value = val;
    } else {
      var parts = input.value.split(",");
      var cleaned = [];
      var seen = false;
      var needle = val.toLowerCase();
      for (var i = 0; i < parts.length; i += 1) {
        var part = parts[i].trim();
        if (part) {
          cleaned.push(part);
          if (part.toLowerCase() === needle) {
            seen = true;
          }
        }
      }
      if (!seen) {
        cleaned.push(val);
      }
      input.value = cleaned.join(", ");
    }
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function init() {
    var sliders = document.querySelectorAll('input[type="range"][data-range-output]');
    for (var i = 0; i < sliders.length; i += 1) {
      syncRange(sliders[i], false);
    }
  }

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || typeof target.closest !== "function") {
      return;
    }
    var btn = target.closest("button[data-chip-target]");
    if (btn) {
      applyChip(btn);
    }
  });

  document.addEventListener("input", function (event) {
    var target = event.target;
    if (target && target.matches && target.matches('input[type="range"][data-range-output]')) {
      syncRange(target, true);
    }
  });

  document.addEventListener("change", function (event) {
    var target = event.target;
    if (target && target.matches && target.matches('input[type="checkbox"][data-omit-range]')) {
      var slider = document.getElementById(target.dataset.omitRange);
      if (slider) {
        syncRange(slider, false);
      }
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
