// Injected into the working tab. Reads the page that is open there; same rules as ../scraper.py.
(() => {
  const CHANNEL_COLUMNS = {
    email: "email", phone: "phone", line: "line", chatwork: "chatwork", twitter: "x",
    facebook: "facebook", instagram: "instagram", youtube: "youtube", tiktok: "tiktok",
  };
  // Hosts that are never a "company website"
  const NOT_COMPANY = [
    "freelance-meikan.com", "twitter.com", "x.com", "instagram.com", "facebook.com", "fb.com", "linkedin.com",
    "youtube.com", "youtu.be", "tiktok.com", "note.com", "lin.ee", "line.me", "threads.net", "github.com",
    "qiita.com", "zenn.dev", "google.com", "googleapis.com", "gstatic.com", "googletagmanager.com",
    "doubleclick.net", "apple.com", "wa.me",
  ];
  const EMAIL_RE = /[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}/g;
  const URL_RE = /https?:\/\/[^\s<>"'、。）)]+/g;

  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => [...root.querySelectorAll(s)];
  const clean = (s) => (s ?? "").split(/\s+/).filter(Boolean).join(" ");
  const join = (list) => [...new Set(list)].join(" | ");
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const stop = (message) => Object.assign(new Error(message), { stop: true });
  const refused = (status) => [401, 403, 429].includes(status);

  function checkPage() {
    const status = performance.getEntriesByType("navigation")[0]?.responseStatus ?? 0;
    if (refused(status)) throw stop(`The site refused the request (HTTP ${status}).`);
    if (status === 404) return false;
    if (status >= 400) throw new Error(`HTTP ${status}`);
    if (location.pathname.includes("/login") || $(".site-header--guest, a.header-button--login")) {
      throw stop("You are not logged in. Log in to freelance-meikan.com in this Chrome, then press Start.");
    }
    return true;
  }

  function purposes() {
    return { purposes: $$("a.filter-links__link[href*='purpose=']").map((a) => [clean(a.textContent), a.href]) };
  }

  function listing() {
    const ids = $$("a[href]")
      .map((a) => new URL(a.href, location.href))
      .filter((u) => u.host === location.host)
      .map((u) => u.pathname.match(/^\/freelance\/(\d+)\/?$/)?.[1])
      .filter(Boolean).map(Number);
    const total = document.body.innerText.match(/([\d,]+)\s*名のフリーランス/)?.[1];
    return {
      ids: [...new Set(ids)],
      total: total ? Number(total.replaceAll(",", "")) : null,
      next: $("a.pagination__step--next")?.href ?? null,
    };
  }

  // Press 連絡先を表示. Only the button in 連絡先, not the 所在地 (address) one in 会社情報.
  async function revealContacts() {
    for (const button of $$("#contacts-body [data-contacts-reveal]:not([hidden])")) {
      if (!button.getClientRects().length) continue;
      button.click();
      const deadline = Date.now() + 20000;
      while (!button.hidden && !button.textContent.includes("読み込めませんでした") && Date.now() < deadline) {
        await sleep(200);
      }
      if (button.hidden) continue;
      const status = performance.getEntriesByType("resource")
        .filter((e) => /\/freelance\/\d+\/contacts/.test(e.name)).at(-1)?.responseStatus;
      if (refused(status)) throw stop(`The site refused to show contacts (HTTP ${status}).`);
      throw new Error(`contacts did not load (${status ? `HTTP ${status}` : "no response"})`);
    }
  }

  function industries() {
    const groups = [];
    for (const p of $$(".profile-hero__tags .industry-groups > p")) {
      const text = clean(p.textContent);
      if (p.classList.contains("industry-groups__category")) groups.push([text, []]);
      else groups.at(-1)?.[1].push(...text.split("｜").map((x) => x.trim()).filter(Boolean));
    }
    return groups.map(([c, types]) => (types.length ? `${c}: ${types.join(" / ")}` : c)).join(" | ");
  }

  function isCompanySite(href) {
    let host;
    try { host = new URL(href).hostname.replace(/^www\./, ""); } catch { return false; }
    return !NOT_COMPANY.some((h) => host === h || host.endsWith("." + h));
  }

  async function profile() {
    const category = clean($(".profile-hero__jobs .job-summary__category")?.textContent);
    const types = $$(".profile-hero__jobs .job-summary__type").map((e) => clean(e.textContent)).filter(Boolean);
    const area = $$(".profile-hero__facts .fact")
      .find((f) => clean($("dt", f)?.textContent) === "活動エリア");

    await revealContacts();
    let rows = $$("#contacts-body [data-contact-channel]").map((e) => ({
      channel: e.dataset.contactChannel,
      label: clean($("dt", e.closest(".contact-list__row") ?? e)?.textContent) || e.dataset.contactChannel,
      value: clean(e.textContent),
      hrefs: $$("a[href]", e).map((a) => a.href),
    }));
    const masked = rows.some((r) => r.value.includes("●●●"));
    const locked = masked && $("#contacts-body .contacts-gate__area, #contacts-body [data-contacts-gate-open]");
    if (masked && !locked) throw new Error("contacts are still masked");
    const status = locked ? "locked" : rows.length ? "shown" : "not published";
    rows = rows.filter((r) => !r.value.includes("●●●"));

    const contacts = Object.fromEntries(Object.values(CHANNEL_COLUMNS).map((c) => [c, []]));
    const links = [
      ...$$("#company-body a[href]").map((a) => a.href),
      ...$$("#company-body dd").flatMap((d) => d.textContent.match(URL_RE) ?? []),
    ];
    for (const r of rows) {
      const column = CHANNEL_COLUMNS[r.channel];
      if (!column) { links.push(...r.hrefs, ...(r.value.match(URL_RE) ?? [])); continue; }
      if (!r.value) continue;
      const found = column === "email" ? r.value.match(EMAIL_RE) ?? [] : r.hrefs.filter((h) => h.startsWith("http"));
      contacts[column].push(...(found.length ? found : [r.value]));
    }
    const sites = new Map(links.filter((h) => /^https?:/.test(h) && isCompanySite(h)).map((h) => [h.replace(/\/+$/, ""), h]));

    return {
      row: {
        avatar_url: $(".profile-hero__photo img.avatar")?.src ?? "",
        name: clean($("h1.profile-hero__name")?.textContent),
        role: category && types.length ? `${category}: ${types.join(" / ")}` : category || types.join(" / "),
        area: clean($(".fact__value", area ?? document.createElement("i"))?.textContent),
        industries: industries(),
        company_website: [...sites.values()].join(" | "),
        ...Object.fromEntries(Object.entries(contacts).map(([c, v]) => [c, join(v)])),
        contact_status: status,
        contacts_text: rows.map((r) => `${r.label}: ${r.value}`).join(" | "),
      },
    };
  }

  const readers = { purposes, listing, profile };
  globalThis.meikanRead = async (what) => {
    try {
      return checkPage() ? await readers[what]() : { missing: true };
    } catch (e) {
      return e.stop ? { stop: e.message } : { error: e.message };
    }
  };
})();
