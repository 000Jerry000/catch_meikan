import { toCsv } from "./columns.js";

const $ = (id) => document.getElementById(id);
const send = (message) => chrome.runtime.sendMessage(message);

async function rowsOf(prefix) {
  const all = await chrome.storage.local.get(null);
  return Object.keys(all).filter((k) => k.startsWith(prefix)).map((k) => all[k]).sort((a, b) => a.id - b.id);
}

async function render() {
  const { state = {}, log = [] } = await chrome.storage.local.get(["state", "log"]);
  const rows = (await rowsOf("row:")).length;
  const testRows = (await rowsOf("test:")).length;
  const running = Boolean(state.running);

  if (state.phase) $("phase").textContent = state.phase;
  $("progress").hidden = !state.total;
  $("progress").max = state.total || 1;
  $("progress").value = state.done || 0;
  $("count").textContent = `${running && state.total ? `${state.done} of ${state.total}. ` : ""}${rows} profiles saved.`;
  $("start").hidden = running;
  $("start").textContent = rows ? "Continue" : "Start";
  $("pause").hidden = !running;
  $("test").disabled = $("refresh").disabled = $("clear").disabled = running;
  $("download").disabled = !rows;
  $("downloadTest").disabled = !testRows;

  const box = $("log");
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
  box.textContent = log.join("\n") || "Nothing yet.";
  if (atEnd) box.scrollTop = box.scrollHeight;
}

async function download(prefix, name) {
  const url = URL.createObjectURL(new Blob([toCsv(await rowsOf(prefix))], { type: "text/csv" }));
  Object.assign(document.createElement("a"), { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

$("start").onclick = async () => {
  await send({ command: "start", refreshLists: $("refresh").checked });
  $("refresh").checked = false;
};
$("pause").onclick = () => send({ command: "pause" });
$("download").onclick = () => download("row:", "freelancers.csv");
$("downloadTest").onclick = () => download("test:", "freelancers_test.csv");
$("test").onclick = () => {
  const testIds = [...new Set(($("ids").value.match(/\d+/g) ?? []).map(Number))];
  if (testIds.length) send({ command: "start", testIds });
};

// Deleting needs a second press within 4 seconds.
let armed = null;
$("clear").onclick = async () => {
  if (!armed) {
    $("clear").textContent = "Press again to delete";
    armed = setTimeout(() => { armed = null; $("clear").textContent = "Delete saved data"; }, 4000);
    return;
  }
  clearTimeout(armed);
  armed = null;
  $("clear").textContent = "Delete saved data";
  await send({ command: "clear" });
  $("phase").textContent = "Saved data deleted.";
};

let queued = false;
chrome.storage.onChanged.addListener(() => {
  if (queued) return;
  queued = true;
  setTimeout(() => { queued = false; render(); }, 150);
});
render();
