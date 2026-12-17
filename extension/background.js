// Runs the export in one background tab. Progress lives in chrome.storage.local, so a run
// continues if Chrome restarts this worker, and can be resumed after a pause.
const BASE = "https://freelance-meikan.com";
const ALL = "(all freelancers)"; // the unfiltered list, for people listed under no purpose
const DELAY = [2000, 4000];      // random pause before each page, ms
const RETRY_WAIT = 15000;
const MAX_FAILS = 5;             // failures in a row before stopping

const local = chrome.storage.local;
const session = chrome.storage.session; // emptied when Chrome closes or the extension reloads

class StopRun extends Error {}

let wanted = false; // false = pause was requested
let loop = null;    // promise of the run in progress

// ------------------------------------------------------------ state and log

async function setState(patch) {
  const { state = {} } = await local.get("state");
  await local.set({ state: { ...state, ...patch } });
}

async function log(message) {
  const { log: lines = [] } = await local.get("log");
  const time = new Date().toLocaleTimeString("ja-JP", { hour12: false });
  await local.set({ log: [...lines, `${time}  ${message}`].slice(-200) });
}

function localTime() {
  const now = new Date();
  return new Date(now - now.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
}

async function savedIds(prefix) {
  return new Set(Object.keys(await local.get(null)).filter((k) => k.startsWith(prefix)).map((k) => Number(k.slice(prefix.length))));
}

async function sleep(ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (!wanted) throw new StopRun("Paused.");
    await new Promise((r) => setTimeout(r, Math.min(500, end - Date.now())));
  }
  if (!wanted) throw new StopRun("Paused.");
}

// ------------------------------------------------------------ working tab

async function workingTab() {
  const { tabId } = await session.get("tabId");
  if (tabId !== undefined) {
    try {
      await chrome.tabs.get(tabId);
      return tabId;
    } catch {
      throw new StopRun("The working tab was closed.");
    }
  }
  const tab = await chrome.tabs.create({ url: "about:blank", active: false });
  await chrome.tabs.update(tab.id, { autoDiscardable: false });
  await session.set({ tabId: tab.id });
  return tab.id;
}

async function closeWorkingTab() {
  const { tabId } = await session.get("tabId");
  await session.remove("tabId");
  if (tabId !== undefined) await chrome.tabs.remove(tabId).catch(() => {});
}

function load(tabId, url) {
  return new Promise((resolve, reject) => {
    let started = false;
    const finish = (fn, value) => {
      clearTimeout(timer);
      chrome.tabs.onUpdated.removeListener(onUpdated);
      chrome.tabs.onRemoved.removeListener(onRemoved);
      fn(value);
    };
    const onUpdated = (id, info) => {
      if (id !== tabId) return;
      if (info.status === "loading") started = true;
      if (info.status === "complete" && started) finish(resolve);
    };
    const onRemoved = (id) => id === tabId && finish(reject, new StopRun("The working tab was closed."));
    const timer = setTimeout(() => finish(reject, new Error("the page took too long to load")), 45000);
    chrome.tabs.onUpdated.addListener(onUpdated);
    chrome.tabs.onRemoved.addListener(onRemoved);
    chrome.tabs.update(tabId, { url }).catch((e) => finish(reject, e));
  });
}

async function read(url, what) {
  await sleep(DELAY[0] + Math.random() * (DELAY[1] - DELAY[0]));
  const tabId = await workingTab();
  await load(tabId, url);
  const target = { tabId };
  await chrome.scripting.executeScript({ target, files: ["page.js"] });
  const [{ result }] = await chrome.scripting.executeScript({ target, func: (w) => globalThis.meikanRead(w), args: [what] });
  if (!result) throw new Error("the page changed while it was being read");
  if (result.stop) throw new StopRun(result.stop);
  if (result.error) throw new Error(result.error);
  return result;
}

async function readList(url, what) {
  for (let attempt = 1; ; attempt++) {
    try {
      const result = await read(url, what);
      if (result.missing) throw new Error("HTTP 404");
      return result;
    } catch (e) {
      if (e instanceof StopRun) throw e;
      if (attempt >= 3) throw new StopRun(`Could not read ${url}: ${e.message}.`);
      await log(`${url}: ${e.message}, trying again`);
      await sleep(RETRY_WAIT * attempt);
    }
  }
}

// ------------------------------------------------------------ the export

async function collectListings() {
  const { listings = {} } = await local.get("listings");
  const { purposes } = await readList(`${BASE}/freelance`, "purposes");
  if (!purposes.length) throw new StopRun("Could not find the 目的で探す list; the page layout may have changed.");
  const lists = [...purposes, [ALL, `${BASE}/freelance`]];
  for (const [i, [label, start]] of lists.entries()) {
    if (listings[label]) continue;
    const ids = new Set();
    const seen = new Set();
    let total = null;
    for (let url = start; url && !seen.has(url);) {
      await setState({ phase: `Reading list ${i + 1} of ${lists.length}: ${label}`, done: i, total: lists.length });
      seen.add(url);
      const page = await readList(url, "listing");
      page.ids.forEach((id) => ids.add(id));
      total ??= page.total;
      url = page.next;
    }
    listings[label] = [...ids];
    await local.set({ listings });
    const note = total === null || total === ids.size ? "" : `, but the site says ${total}`;
    await log(`${label}: ${ids.size} people${note}`);
  }
  return listings;
}

async function exportProfiles(ids, listings, prefix) {
  const done = await savedIds(prefix);
  const todo = ids.filter((id) => !done.has(id));
  await log(`${ids.length - todo.length} profiles already saved, ${todo.length} to open`);
  const failed = [];
  let fails = 0;
  let saved = ids.length - todo.length;
  for (const id of todo) {
    await setState({ phase: "Reading profiles", done: saved, total: ids.length });
    const url = `${BASE}/freelance/${id}`;
    try {
      const { row, missing } = await read(url, "profile");
      fails = 0;
      if (missing) { await log(`${id}: no longer exists, skipped`); continue; }
      const purposes = Object.keys(listings).filter((l) => l !== ALL && listings[l].includes(id)).join(" ; ");
      await local.set({ [prefix + id]: { id, profile_url: url, ...row, purposes, scraped_at: localTime() } });
      saved++;
      await log(`${id}: ${row.name || "?"} (contacts: ${row.contact_status})`);
    } catch (e) {
      if (e instanceof StopRun) throw e;
      failed.push(id);
      await log(`${id}: ERROR ${e.message}`);
      if (++fails >= MAX_FAILS) throw new StopRun(`${fails} profiles failed in a row.`);
      await sleep(RETRY_WAIT * fails);
    }
  }
  await setState({ done: saved, total: ids.length });
  return failed;
}

async function run() {
  const { state } = await local.get("state");
  const keepAlive = setInterval(chrome.runtime.getPlatformInfo, 20000); // Chrome stops idle workers after 30 s
  let message;
  try {
    let failed;
    if (state.testIds) {
      failed = await exportProfiles(state.testIds, {}, "test:");
    } else {
      const listings = await collectListings();
      const ids = [...new Set(Object.values(listings).flat())].sort((a, b) => a - b);
      failed = await exportProfiles(ids, listings, "row:");
    }
    message = failed.length
      ? `Finished, but ${failed.length} profiles failed and were not saved. Press Start to retry them: ${failed.join(", ")}`
      : "Finished.";
  } catch (e) {
    message = e instanceof StopRun ? e.message : `Unexpected error: ${e.message}`;
  } finally {
    clearInterval(keepAlive);
  }
  wanted = false;
  await chrome.alarms.clear("watchdog");
  await closeWorkingTab();
  await setState({ running: false, phase: message });
  await log(message);
}

function launch() {
  wanted = true;
  loop = run().finally(() => { loop = null; });
}

// ------------------------------------------------------------ commands from the panel

const commands = {
  async start({ testIds = null, refreshLists = false }) {
    if (loop && wanted) return;
    await loop;
    if (refreshLists) await local.remove("listings");
    if (testIds) await local.remove([...(await savedIds("test:"))].map((id) => `test:${id}`));
    await session.set({ live: true });
    await setState({ running: true, testIds, phase: "Starting", done: 0, total: 0 });
    await chrome.alarms.create("watchdog", { periodInMinutes: 1 });
    launch();
  },
  async pause() {
    wanted = false;
    await setState({ phase: "Pausing after this page" });
    if (!loop) await setState({ running: false, phase: "Paused." });
  },
  async clear() {
    if (loop) return;
    await local.clear();
  },
};

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  ready.then(() => commands[message.command]?.(message)).then(() => reply({ ok: true }), (e) => reply({ error: e.message }));
  return true;
});
chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
chrome.alarms.onAlarm.addListener(() => {}); // waking this worker is enough: see `ready`

// When the worker starts: continue a run Chrome interrupted, but not one from a closed browser.
const ready = (async () => {
  const [{ state }, { live }] = await Promise.all([local.get("state"), session.get("live")]);
  if (!state?.running) return;
  if (live) launch();
  else await setState({ running: false, phase: "Paused because Chrome was closed. Press Start to continue." });
})();
