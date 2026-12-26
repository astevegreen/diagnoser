// The brief preview's Print button: shown only where scripts run; Ctrl+P prints the same page.
document.addEventListener("DOMContentLoaded", () => {
  for (const b of document.querySelectorAll("[data-print]")) {
    b.hidden = false;
    b.addEventListener("click", () => {
      for (const line of document.querySelectorAll("[data-printed]")) {
        line.hidden = false;
      }
      setTimeout(() => window.print(), 50); // after the line is drawn: the print window stops the page
    });
  }
});
