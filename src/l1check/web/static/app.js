"use strict";
// Everything works without this file. It only saves some clicking.

// Reload the case page when a file has been read.
const reading = document.querySelector("[data-status-url]");
if (reading) {
  const before = reading.dataset.state;
  const poll = async () => {
    try {
      const r = await fetch(reading.dataset.statusUrl, { headers: { Accept: "application/json" } });
      if (r.redirected || !r.ok) return location.reload();
      const { files } = await r.json();
      const state = Object.entries(files).map(([k, v]) => k + v).sort().join();
      // Do not pull the page away from someone who is typing.
      const busy = document.activeElement && document.activeElement.matches("input, select, textarea");
      if (state !== before && !busy) return location.reload();
    } catch { /* offline for a moment: try again */ }
    setTimeout(poll, 2000);
  };
  setTimeout(poll, 1500);
}

for (const form of document.querySelectorAll("form[data-confirm]")) {
  form.addEventListener("submit", (e) => { if (!confirm(form.dataset.confirm)) e.preventDefault(); });
}

// A second click must not send the same form twice.
document.addEventListener("submit", (e) => {
  // After a download the page stays, so its buttons have to keep working.
  if (e.defaultPrevented || e.submitter?.dataset.download) return;
  setTimeout(() => { for (const b of e.target.querySelectorAll("button[type=submit]")) b.disabled = true; }, 0);
});
addEventListener("pageshow", () => { for (const b of document.querySelectorAll("button[type=submit]")) if (!b.dataset.off) b.disabled = false; });

for (const s of document.querySelectorAll("select[data-go]")) {
  s.addEventListener("change", () => { location.href = s.dataset.go + encodeURIComponent(s.value); });
}

const add = document.querySelector("[data-add-row]");
if (add) add.addEventListener("click", () => {
  const body = document.querySelector(".items tbody");
  const row = body.lastElementChild.cloneNode(true);
  for (const i of row.querySelectorAll("input")) i.value = "";
  body.append(row);
  row.querySelector("input").focus();
});
