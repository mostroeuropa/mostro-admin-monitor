"use strict";
const form = document.querySelector("form.filters");
if (form) {
  const key = "mostro.summary.preferences.v1";
  const query = new URLSearchParams(location.search);
  const fields = ["currency", "lang", "theme", "tz", "refresh"];
  try {
    const saved = new URLSearchParams(localStorage.getItem(key) || "");
    if (!query.size && saved.size) {
      const prefs = new URLSearchParams();
      for (const name of fields) if (saved.has(name)) prefs.set(name, saved.get(name));
      if (prefs.size) location.replace("/?" + prefs);
    }
    form.addEventListener("submit", () => {
      const prefs = new URLSearchParams();
      for (const name of fields) prefs.set(name, form.elements[name].value);
      localStorage.setItem(key, prefs.toString());
    });
  } catch { /* Storage is optional. */ }
  function dates() {
    for (const name of ["month", "start", "end"]) {
      const field = form.elements[name];
      field.parentElement.hidden = form.elements.period.value !== (name === "month" ? "previous_month" : "custom");
      field.disabled = field.parentElement.hidden;
      field.required = !field.disabled && name !== "month";
    }
  }
  dates();
  form.elements.period.addEventListener("change", dates);
  const seconds = Number(form.elements.refresh.value);
  if (seconds) {
    const timer = setTimeout(() => location.reload(), seconds * 1000);
    form.addEventListener("input", () => clearTimeout(timer));
  }
}
