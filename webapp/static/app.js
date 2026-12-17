"use strict";
const root = document.documentElement;
const csrf = document.querySelector("meta[name=csrf]").content;
root.classList.add("js");

// Ask before actions that are hard to undo.
document.addEventListener("submit", (e) => {
  const text = e.target.dataset.confirm;
  if (text && !confirm(text)) e.preventDefault();
});

// A photo that does not load reveals the initial behind it.
const dropBroken = (img) => img.remove();
document.addEventListener("error", (e) => { if (e.target.matches?.(".photo img")) dropBroken(e.target); }, true);
document.querySelectorAll(".photo img").forEach((img) => { if (img.complete && img.src && !img.naturalWidth && img.loading !== "lazy") dropBroken(img); });

// ---------------------------------------------------------------- directory
const form = document.getElementById("filters");
if (form) {
  const results = document.getElementById("results");
  if (matchMedia("(max-width: 820px)").matches) document.getElementById("panel").open = false;
  let request = null;
  let timer = null;

  function address() {
    const params = new URLSearchParams(new FormData(form));
    if (!params.get("q")?.trim()) params.delete("q");
    if (params.get("sort") === "newest") params.delete("sort");
    return form.getAttribute("action") + (params.size ? `?${params}` : "");
  }

  // Only the results and the numbers are replaced, so open groups and scrolling stay put.
  async function refresh() {
    clearTimeout(timer);
    request?.abort();
    request = new AbortController();
    const url = address();
    results.classList.add("loading");
    try {
      const response = await fetch(url, { signal: request.signal });
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (!response.ok || !page.getElementById("results")) return location.assign(url); // logged out, for example
      results.replaceChildren(...page.getElementById("results").childNodes);
      document.getElementById("save-forms").replaceChildren(...page.getElementById("save-forms").childNodes);
      const numbers = new Map([...page.querySelectorAll("[data-count]")].map((o) => [o.dataset.count, o.textContent]));
      for (const o of form.querySelectorAll("[data-count]")) {
        o.textContent = numbers.get(o.dataset.count) ?? "0";
        o.closest(".choice").classList.toggle("none", o.textContent === "0");
      }
      history.replaceState(null, "", url);
      results.classList.remove("loading");
    } catch (e) {
      if (e.name !== "AbortError") location.assign(url);
    }
  }

  form.addEventListener("change", (e) => {
    if (e.target.type === "search") return;
    const leaves = e.target.closest(".choice")?.parentElement.querySelector(":scope > .leaves");
    if (leaves && !e.target.checked) leaves.querySelectorAll("input").forEach((i) => { i.checked = false; });
    refresh();
  });
  form.addEventListener("input", (e) => {
    if (e.target.type !== "search") return;
    clearTimeout(timer);
    timer = setTimeout(refresh, 300);
  });
  form.addEventListener("submit", (e) => { e.preventDefault(); refresh(); });

  document.addEventListener("click", async (e) => {
    const star = e.target.closest(".star");
    if (!star) return;
    e.preventDefault();
    star.disabled = true;
    try {
      const response = await fetch(star.form.action, { method: "POST", headers: { "X-CSRF-Token": csrf } });
      if (!response.headers.get("Content-Type")?.includes("json")) return location.reload();
      const { saved, total } = await response.json();
      star.setAttribute("aria-pressed", saved);
      document.getElementById("saved-total").textContent = total;
    } catch {
      alert("Could not save. Check your connection and try again.");
    }
    star.disabled = false;
  });
}

// ---------------------------------------------------------------- running job
const job = document.getElementById("job");
if (job) {
  const log = job.querySelector("[data-log]");
  const bar = job.querySelector("progress");
  log.scrollTop = log.scrollHeight;
  const poll = async () => {
    try {
      const response = await fetch(job.dataset.status);
      if (response.redirected || response.status === 404) return location.reload();
      const s = await response.json();
      if (!s.running) return location.reload();
      job.querySelector("[data-phase]").textContent = s.phase;
      bar.hidden = !s.total;
      bar.max = s.total || 1;
      bar.value = s.done;
      job.querySelector("[data-numbers]").textContent = s.total ? `${s.done} of ${s.total}` : "";
      const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
      log.textContent = s.log.join("\n");
      if (atEnd) log.scrollTop = log.scrollHeight;
    } catch { /* the server may be restarting: try again */ }
    setTimeout(poll, 2000);
  };
  setTimeout(poll, 1500);
}
