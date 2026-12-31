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

  // `links`: the phrases of `text` that are links, in order, each with an address on this site.
  function makeBanner(level, text, links) {
    var p = document.createElement("p");
    p.className = "banner " + level;
    p.setAttribute("role", level === "fail" ? "alert" : "status");
    var at = 0;
    (links || []).forEach(function (link) {
      var start = text.indexOf(link.text, at);
      if (start < 0 || !/^\/(?![\/\\])/.test(link.href)) {
        return;
      }
      p.appendChild(document.createTextNode(text.slice(at, start)));
      var a = document.createElement("a");
      a.href = link.href;
      a.textContent = link.text;
      p.appendChild(a);
      at = start + link.text.length;
    });
    p.appendChild(document.createTextNode(text.slice(at)));
    return p;
  }

  // The one button to go on with once a task is done, or null when it names no next page of this site.
  function nextButton(st) {
    if (!st.next_label || !/^\/(?![\/\\])/.test(st.next_href || "")) {
      return null;
    }
    var row = document.createElement("p");
    var a = document.createElement("a");
    a.className = "btn-link";
    a.href = st.next_href;
    a.textContent = st.next_label;
    row.appendChild(a);
    return row;
  }

  // A link into a closed list (Setup's steps, "Add another person"), or to a section whose own box is closed, opens
  // it and goes there.
  function openHashTarget() {
    var target = window.location.hash.length > 1 && document.getElementById(window.location.hash.slice(1));
    if (!target) {
      return;
    }
    var opened = false;
    for (var el = target.querySelector(":scope > details.setup-disclosure") || target; el; el = el.parentElement) {
      if (el.tagName === "DETAILS" && !el.open) {
        el.open = true;
        opened = true;
      }
    }
    if (opened) {
      target.scrollIntoView();
    }
  }

  function setFormButtonsDisabled(form, disabled) {
    var buttons = form.querySelectorAll('button[type="submit"]');
    for (var i = 0; i < buttons.length; i += 1) {
      buttons[i].disabled = disabled;
    }
  }

  function ensureLiveRegion(form) {
    var anchor = form.closest(".setup-btn-row") || form;
    var next = anchor.nextElementSibling;
    if (next && next.classList.contains("task-live-region")) {
      return next;
    }
    var region = document.createElement("div");
    region.className = "task-live-region";
    region.setAttribute("aria-live", "polite");
    anchor.parentNode.insertBefore(region, anchor.nextSibling);
    return region;
  }

  function pollTaskStatus(statusUrl, onUpdate) {
    window.setTimeout(function () {
      fetch(statusUrl, {
        method: "GET",
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      })
        .then(function (res) {
          if (!res.ok) {
            throw new Error("Status request failed.");
          }
          return res.json();
        })
        .then(function (st) {
          var keepPolling = onUpdate(st);
          if (keepPolling) {
            pollTaskStatus(statusUrl, onUpdate);
          }
        })
        .catch(function () {
          onUpdate({
            status: "failed",
            error: "Lost connection while checking task progress.",
          });
        });
    }, 600);
  }

  function handleAsyncTaskForm(form) {
    var actionUrl = form.dataset.asyncTaskAction;
    if (!actionUrl) {
      return;
    }
    var region = ensureLiveRegion(form);
    region.replaceChildren(makeBanner("warn", "Starting task\u2026"));
    setFormButtonsDisabled(form, true);

    var body = new URLSearchParams(new FormData(form));
    fetch(actionUrl, {
      method: "POST",
      body: body,
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    })
      .then(function (res) {
        return res.json().then(function (data) {
          return { ok: res.ok, data: data };
        });
      })
      .then(function (resp) {
        if (!resp.ok) {
          region.replaceChildren(makeBanner("fail", (resp.data && resp.data.error) || "Could not start task."));
          var fixes = (resp.data && resp.data.fixes) || [];
          for (var f = 0; f < fixes.length; f += 1) {
            if (fixes[f].method !== "get" || typeof fixes[f].href !== "string" || fixes[f].href.charAt(0) !== "/" || fixes[f].href.charAt(1) === "/" || fixes[f].href.charAt(1) === "\\") continue;  // this page's own links only
            var link = document.createElement("a");
            link.className = "btn-link secondary";
            link.href = fixes[f].href;
            link.textContent = fixes[f].label;
            region.appendChild(link);
          }
          setFormButtonsDisabled(form, false);
          return;
        }
        var info = resp.data;
        var card = document.createElement("div");
        card.className = "task-live-card";

        var textEl = document.createElement("p");
        textEl.className = "task-progress-text";
        textEl.textContent = info.progress_text || "Starting\u2026";
        card.appendChild(textEl);

        var bar = document.createElement("progress");
        bar.className = "task-progress-bar";
        bar.value = 0;
        bar.max = 1;
        card.appendChild(bar);

        var resultBox = document.createElement("div");
        card.appendChild(resultBox);

        var actions = document.createElement("div");
        actions.className = "setup-btn-row";

        var cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "secondary";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", function () {
          cancelBtn.disabled = true;
          resultBox.replaceChildren(makeBanner("warn", "Stopping after the current item finishes\u2026"));
          fetch(info.cancel_url, {
            method: "POST",
            headers: { Accept: "application/json" },
            credentials: "same-origin",
          }).catch(function () {
            cancelBtn.disabled = false;
          });
        });
        actions.appendChild(cancelBtn);

        var pageLink = document.createElement("a");
        pageLink.href = "/setup/tasks/" + info.task_id;
        pageLink.className = "muted";
        pageLink.textContent = "Open status page";
        actions.appendChild(pageLink);

        card.appendChild(actions);
        region.replaceChildren(card);

        pollTaskStatus(info.status_url, function (st) {
          if (st.progress_text) {
            textEl.textContent = st.progress_text;
          }
          if (typeof st.total === "number" && st.total > 0) {
            bar.max = st.total;
            bar.value = typeof st.done === "number" ? st.done : 0;
          }
          if (st.status === "running") {
            if (st.cancelling) {
              cancelBtn.disabled = true;
            }
            return true;
          }
          if (cancelBtn.parentNode) {
            cancelBtn.parentNode.removeChild(cancelBtn);
          }
          setFormButtonsDisabled(form, false);
          if (st.status === "completed") {
            resultBox.replaceChildren(makeBanner(st.level || "ok", st.message || "Done.", st.links));
            var next = nextButton(st);
            if (next) {
              resultBox.appendChild(next);
              form.parentNode.removeChild(form);  // it started what is now over: one button to go on with
            }
          } else if (st.status === "cancelled") {
            resultBox.replaceChildren(makeBanner("warn", st.message || "Cancelled.", st.links));
          } else {
            resultBox.replaceChildren(makeBanner("fail", st.error || "The task could not finish.", st.links));
            var fix = nextButton(st);
            if (fix) {
              resultBox.appendChild(fix);
              form.parentNode.removeChild(form);
            }
          }
          return false;
        });
      })
      .catch(function () {
        region.replaceChildren(makeBanner("fail", "Could not start the task."));
        setFormButtonsDisabled(form, false);
      });
  }

  function initTaskPage() {
    var card = document.querySelector('[data-task-status="running"][data-status-url]');
    if (!card) {
      return;
    }
    var statusUrl = card.dataset.statusUrl;
    var textEl = document.getElementById("task-progress-text");
    var bar = document.getElementById("task-progress-bar");
    var resultBox = document.getElementById("task-result-region");
    var cancelForm = card.querySelector("form[data-task-cancel-form]");

    pollTaskStatus(statusUrl, function (st) {
      if (textEl && st.progress_text) {
        var strong = document.createElement("strong");
        strong.textContent = st.progress_text;
        textEl.replaceChildren(strong);
      }
      if (bar && typeof st.total === "number" && st.total > 0) {
        bar.max = st.total;
        bar.value = typeof st.done === "number" ? st.done : 0;
      }
      if (st.status === "running") {
        if (st.cancelling && cancelForm) {
          setFormButtonsDisabled(cancelForm, true);
        }
        return true;
      }
      card.dataset.taskStatus = st.status;
      var steps = card.querySelectorAll("[data-task-when]");  // the next step for how it ended
      for (var i = 0; i < steps.length; i += 1) {
        steps[i].hidden = steps[i].dataset.taskWhen.split(" ").indexOf(st.status) < 0;
      }
      if (cancelForm && cancelForm.parentNode) {
        cancelForm.parentNode.removeChild(cancelForm);
      }
      if (resultBox) {
        if (st.status === "completed") {
          resultBox.replaceChildren(makeBanner(st.level || "ok", st.message || "Done.", st.links));
        } else if (st.status === "cancelled") {
          resultBox.replaceChildren(makeBanner("warn", st.message || "Cancelled.", st.links));
        } else {
          resultBox.replaceChildren(makeBanner("fail", st.error || "The task could not finish.", st.links));
        }
        var next = st.status === "cancelled" || card.dataset.nextShown === st.next_href ? null : nextButton(st);
        if (next) {
          resultBox.appendChild(next);
        }
      }
      return false;
    });
  }

  function init() {
    var sliders = document.querySelectorAll('input[type="range"][data-range-output]');
    for (var i = 0; i < sliders.length; i += 1) {
      syncRange(sliders[i], false);
    }
    initTaskPage();
    openHashTarget();
    window.addEventListener("hashchange", openHashTarget);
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
    // A second click on the same link changes no hash, so no hashchange opens the list again.
    var link = target.closest('a[href*="#"]');
    if (link && link.pathname === window.location.pathname && link.hash === window.location.hash) {
      openHashTarget();
    }
  });

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || typeof form.matches !== "function") {
      return;
    }
    if (event.submitter && event.submitter.hasAttribute("formaction")) {
      return;  // a second button with its own address, such as the backup folder's check: a plain form post
    }
    if (form.matches("form[data-async-task-action]")) {
      event.preventDefault();
      handleAsyncTaskForm(form);
      return;
    }
    if (form.matches("form[data-task-cancel-form]")) {
      event.preventDefault();
      setFormButtonsDisabled(form, true);
      var resultBox = document.getElementById("task-result-region");
      if (resultBox) {
        resultBox.replaceChildren(makeBanner("warn", "Stopping after the current item finishes\u2026"));
      }
      fetch(form.action, {
        method: "POST",
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      }).catch(function () {
        setFormButtonsDisabled(form, false);
      });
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
