const broken = document.querySelector("#run-broken");
const corrected = document.querySelector("#run-corrected");
const replay = document.querySelector("#replay");
const frame = document.querySelector("#shop-frame");
const statusLine = document.querySelector("#status");
const trace = document.querySelector("#actions");
const verdict = document.querySelector("#verdict");
const screens = document.querySelector("#screens");
let config;
let live = null;
let shown = null;
let generation = 0;
let finding = null;

const steps = ["listing", "tickets", "basket", "review"];
const delay = (ms) => new Promise(resolve => setTimeout(resolve, ms));

async function json(url, init) {
  const response = await fetch(url, init);
  if (!response.ok) throw new Error("The local demo could not load. Check that its server is running.");
  return response.json();
}
function show(id, step, active = false) {
  frame.hidden = false;
  frame.src = "/frame/" + id + "/" + step + (active ? "?action=1" : "");
}
function addAction(value) {
  const li = document.createElement("li"); li.textContent = value; trace.append(li);
}
function clear() {
  trace.replaceChildren(); verdict.replaceChildren(); screens.hidden = true; shown = null;
}
function toggleBusy(busy) { broken.disabled = corrected.disabled = replay.disabled = busy; }
function conclusion(record) {
  shown = record.id;
  const tag = document.createElement("span");
  tag.className = "tag " + (record.verdict === "Flag" ? "flag" : record.verdict === "Clear" ? "clear" : "review");
  tag.textContent = record.verdict;
  verdict.replaceChildren(tag);
  if (record.status === "needs_review") {
    const text = document.createElement("p"); text.className = "source";
    text.textContent = record.error || "The result needs review.";
    verdict.append(text);
    return;
  }
  const pair = document.createElement("strong"); pair.className = "result-amount";
  pair.textContent = record.expected.advertised_total.replace(".00","") + " → £43";
  const statement = document.createElement("p"); statement.className = "source";
  statement.textContent = record.build === "broken" ?
    "£3 mandatory fee first shown at order review. Send both screens to the owner." :
    "Same booking. The full £43 is visible on the listing.";
  verdict.append(pair, statement); screens.hidden = false;
  if (record.replay) {
    const note = document.createElement("p"); note.className = "source";
    const a = document.createElement("a"); a.href = record.replay; a.target = "_blank"; a.rel = "noreferrer";
    a.textContent = "Open original H session"; note.append(a); verdict.append(note);
  }
  if (record.zendesk) {
    const note = document.createElement("p"); note.className = "source";
    if (record.zendesk.ticket_url) {
      const link = document.createElement("a"); link.href = record.zendesk.ticket_url;
      link.target = "_blank"; link.rel = "noreferrer";
      link.textContent = "Zendesk ticket #" + record.zendesk.ticket_id;
      const status = record.zendesk.status;
      note.append(link, " · " + status.charAt(0).toUpperCase() + status.slice(1));
    } else {
      note.textContent = record.zendesk.reason || "Zendesk did not return a ticket.";
    }
    verdict.append(note);
  }
}

async function renderEvents(record, start, mirror, pace) {
  for (const e of record.events.slice(start)) {
    if (e.kind === "visit") {
      addAction("Opened marketplace listing");
      if (mirror) show(record.id, "listing");
    } else {
      addAction("Clicked " + e.control);
      if (mirror) {
        show(record.id, e.from, true);
        await delay(pace);
        show(record.id, e.step);
        if (pace > 500) await delay(pace);
      }
    }
  }
  return record.events.length;
}

async function refreshReplay() {
  config = await json("/config");
  replay.hidden = !(config.replays.broken && config.replays.corrected);
}

async function begin(build) {
  const serial = ++generation;
  clear();
  toggleBusy(true);
  const mode = config.live ? "h" : "local";
  if (build === "broken") finding = null;
  statusLine.textContent = mode === "h" ? "Starting H browser check…" : "Local rehearsal. Follow the checkout buttons.";
  try {
    const request = new URLSearchParams({build, mode});
    if (config.zendesk && build === "corrected" && finding) request.set("finding", finding);
    const run = await json("/run", {method: "POST", body: request});
    live = run.id;
    frame.hidden = false;
    if (mode === "h") show(live, "listing"); else frame.src = run.url;
    let seen = 0;
    while (serial === generation) {
      const record = await json("/state/" + live);
      statusLine.textContent = mode === "h" ? "H browser action trace · " + steps[record.stage] :
        "Local rehearsal · " + steps[record.stage];
      seen = await renderEvents(record, seen, mode === "h", 440);
      const finished = ["verified", "needs_review", "local_complete"].includes(record.status);
      if (finished && record.zendesk?.status === "pending") {
        statusLine.textContent = "H check finished · syncing to Zendesk";
      } else if (finished) {
        if (record.status === "verified" && build === "broken") finding = record.id;
        conclusion(record);
        statusLine.textContent = record.status === "verified" ? "Verified H run · synthetic checkout" :
          record.status === "local_complete" ? "Local checkout completed · synthetic rehearsal" : "H run needs review";
        break;
      }
      await delay(430);
    }
    await refreshReplay();
  } catch (error) { statusLine.textContent = error.message; }
  finally { toggleBusy(false); }
}

broken.onclick = () => begin("broken");
corrected.onclick = () => begin("corrected");
replay.onclick = async () => {
  toggleBusy(true);
  ++generation;
  try {
    for (const build of ["broken", "corrected"]) {
      clear();
      const record = await json("/state/" + config.replays[build]);
      statusLine.textContent = "Recorded H run · " + (build === "broken" ? "before the fix" : "after the fix");
      show(record.id, "listing");
      await delay(build === "broken" ? 3200 : 2000);
      await renderEvents(record, 0, true, 750);
      conclusion(record);
      await delay(2900);
    }
  } catch (error) { statusLine.textContent = error.message; }
  finally { toggleBusy(false); }
};
document.querySelector("#show-listing").onclick = () => { if (shown) show(shown, "listing"); };
document.querySelector("#show-review").onclick = () => { if (shown) show(shown, "review"); };
refreshReplay().then(() => {
  statusLine.textContent = config.live ? "Ready to run H on the synthetic checkout." : "Local rehearsal is available.";
}).catch(error => { statusLine.textContent = error.message; });
