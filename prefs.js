"use strict";
const form = document.querySelector("form");
const key = "mostro.console.v4";
const query = new URLSearchParams(location.search);
const values = () => new URLSearchParams(new FormData(form));
try {
  const saved = new URLSearchParams(localStorage.getItem(key) || "");
  if (!query.size && saved.size) location.replace("/?" + saved);
  if (form.elements.view.value === "settings") {
    form.addEventListener("submit", () => {
      const prefs = values();
      prefs.delete("view");
      localStorage.setItem(key, prefs.toString());
    });
  }
  form.elements.currency.addEventListener("change", () => {
    saved.set("currency", form.elements.currency.value);
    localStorage.setItem(key, saved.toString());
    form.requestSubmit();
  });
} catch { /* Browser storage may be disabled. */ }
function dates() {
  for (const name of ["month","start","end"]) {
    const field = form.elements[name];
    field.parentElement.hidden = form.elements.period.value !== (name === "month" ? "previous_month" : "custom");
    field.disabled = field.parentElement.hidden;
    field.required = !field.disabled && name !== "month";
  }
}
dates();
form.elements.period.addEventListener("change", dates);
const seconds = Number(form.elements.refresh.value);
if (seconds && form.elements.view.value !== "settings") {
  const timer = setTimeout(() => location.reload(), seconds * 1000);
  form.addEventListener("input", () => clearTimeout(timer));
}

const finLanguage = document.getElementById("fin-language");
if (finLanguage) {
    const panel = finLanguage.closest(".financial");
    try {
        finLanguage.value = localStorage.getItem("mostro.language") === "it" ? "it" : "en";
    } catch {}
    panel.dataset.lang = finLanguage.value;
    finLanguage.addEventListener("change", () => {
        panel.dataset.lang = finLanguage.value;
        try {
            localStorage.setItem("mostro.language", finLanguage.value);
        } catch {}
    });
}
