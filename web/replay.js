"use strict";
/*
 * Replay Protocol demo.
 *
 * Honest label: recorded sample capsule — simulation of replay.
 * The capsule below is embedded sample data (a checkout that failed
 * because SAVE10 was applied as 10 instead of 0.10). REPLAY_EVENTS is
 * what the same capsule produces when replayed with the discount bug
 * fixed: identical clock/uuid/random/downstream values up to the bug,
 * then a divergence at seq 6. Nothing here talks to a server.
 *
 * State is a pure function of the cursor: render(cursor, compare)
 * derives the entire view from those two inputs, so scrubbing
 * backwards re-derives exactly the state scrubbing forwards produced.
 */

/* BEGIN SAMPLE CAPSULE */
const CAPSULE = {
  "format": "replay-capsule/1",
  "id": "cap_checkout_save10_500",
  "created_at": "2026-12-12T10:53:11.204Z",
  "request": {
    "method": "POST",
    "path": "/checkout",
    "headers": { "content-type": "application/json", "x-request-id": "req_8f31" },
    "body_b64": "eyJpdGVtcyI6W3sic2t1IjoiTkItNDQxIiwicXR5IjoyfV0sImRpc2NvdW50X2NvZGUiOiJTQVZFMTAifQ=="
  },
  "events": [
    { "seq": 1, "kind": "clock", "name": "time.now",
      "data": { "iso": "2026-12-12T10:53:11.204Z", "epoch_ms": 1797072791204 },
      "hash": "92e221f2aa84c41ca2e9f7905f03da40b2e21fd501ca23e9a6c788b54796d837" },
    { "seq": 2, "kind": "uuid", "name": "uuid.uuid4",
      "data": { "value": "3f8a2c1e-7b4d-4e91-9a02-5c6d8e1f0a44", "purpose": "order_id" },
      "hash": "8c0d9b19ef024f2f8e359dc9a86a3d17e1a8cf6fc9395da842b68a40871f98cd" },
    { "seq": 3, "kind": "random", "name": "random.random",
      "data": { "value": 0.4173, "purpose": "fraud_check_sampling" },
      "hash": "4deb00016ace9d60aa6b9dbe346fc09ba54009611a1e48af885859ae7e809769" },
    { "seq": 4, "kind": "downstream", "name": "inventory.reserve",
      "data": { "request": { "sku": "NB-441", "qty": 2 }, "status": 200,
                "response": { "reserved": true, "warehouse": "blr-1" } },
      "hash": "e36baf1e297e2e564b6d2de5dd4dd1b2610629d33900cc9bd6485b8e1c7afa55" },
    { "seq": 5, "kind": "downstream", "name": "pricing.quote",
      "data": { "request": { "items": [{ "sku": "NB-441", "qty": 2, "unit_cents": 6000 }] },
                "status": 200,
                "response": { "subtotal_cents": 12000, "currency": "USD" } },
      "hash": "c3d84f901fcdfdd0976dc51fe13cd0e5d49dd5c1bc1219c30767a8a8a101e133" },
    { "seq": 6, "kind": "log", "name": "discount.applied",
      "data": { "code": "SAVE10", "percent": 10, "discount_cents": 120000, "total_cents": -108000 },
      "hash": "ff19ecb667ec7791c9740b58836d1829f6f09f2de99b79aaec17e0484cc40bfe" },
    { "seq": 7, "kind": "downstream", "name": "payments.charge",
      "data": { "request": { "amount_cents": -108000, "currency": "USD" }, "status": 422,
                "response": { "error": "amount_must_be_positive" } },
      "hash": "be094da8e6cdaa426cc3f8193a5c09f3568ab6ebf6ae5322b47f2952ab014ee1" },
    { "seq": 8, "kind": "log", "name": "checkout.failed",
      "data": { "reason": "payments.charge rejected a negative amount",
                "order_id": "3f8a2c1e-7b4d-4e91-9a02-5c6d8e1f0a44" },
      "hash": "2f60b7a39f52b3186f98a642b957d4593b8a1ef334dfe3c95469c564dced07ef" },
    { "seq": 9, "kind": "response", "name": "http.response",
      "data": { "status": 500,
                "body": { "error": "checkout_failed",
                          "detail": "payment provider rejected the charge" } },
      "hash": "bb066299f2bc7dcb7aba1ee9c364d0e7cfef92ee02f227b62d8d684e8704c99c" }
  ],
  "response": {
    "status": 500,
    "headers": { "content-type": "application/json" },
    "body_b64": "eyJlcnJvciI6ImNoZWNrb3V0X2ZhaWxlZCIsImRldGFpbCI6InBheW1lbnQgcHJvdmlkZXIgcmVqZWN0ZWQgdGhlIGNoYXJnZSJ9"
  },
  "integrity": {
    "head_hash": "bb066299f2bc7dcb7aba1ee9c364d0e7cfef92ee02f227b62d8d684e8704c99c",
    "event_count": 9
  }
};
/* END SAMPLE CAPSULE */

/* Same capsule replayed with the discount fix (percent / 100).
   Clock, uuid, random and the first downstream replies come from the
   capsule, so seq 1–5 match the recording exactly. */
/* BEGIN REPLAY EVENTS */
const REPLAY_EVENTS = [
  { "seq": 1, "kind": "clock", "name": "time.now",
    "data": { "iso": "2026-12-12T10:53:11.204Z", "epoch_ms": 1797072791204 } },
  { "seq": 2, "kind": "uuid", "name": "uuid.uuid4",
    "data": { "value": "3f8a2c1e-7b4d-4e91-9a02-5c6d8e1f0a44", "purpose": "order_id" } },
  { "seq": 3, "kind": "random", "name": "random.random",
    "data": { "value": 0.4173, "purpose": "fraud_check_sampling" } },
  { "seq": 4, "kind": "downstream", "name": "inventory.reserve",
    "data": { "request": { "sku": "NB-441", "qty": 2 }, "status": 200,
              "response": { "reserved": true, "warehouse": "blr-1" } } },
  { "seq": 5, "kind": "downstream", "name": "pricing.quote",
    "data": { "request": { "items": [{ "sku": "NB-441", "qty": 2, "unit_cents": 6000 }] },
              "status": 200,
              "response": { "subtotal_cents": 12000, "currency": "USD" } } },
  { "seq": 6, "kind": "log", "name": "discount.applied",
    "data": { "code": "SAVE10", "percent": 10, "discount_cents": 1200, "total_cents": 10800 } },
  { "seq": 7, "kind": "downstream", "name": "payments.charge",
    "data": { "request": { "amount_cents": 10800, "currency": "USD" }, "status": 200,
              "response": { "charge_id": "ch_51J8sample", "captured": true } } },
  { "seq": 8, "kind": "log", "name": "checkout.completed",
    "data": { "order_id": "3f8a2c1e-7b4d-4e91-9a02-5c6d8e1f0a44", "total_cents": 10800 } },
  { "seq": 9, "kind": "response", "name": "http.response",
    "data": { "status": 200,
              "body": { "order_id": "3f8a2c1e-7b4d-4e91-9a02-5c6d8e1f0a44",
                        "total_cents": 10800, "currency": "USD" } } }
];
/* END REPLAY EVENTS */

const EVENTS = CAPSULE.events;
const MAX_CURSOR = EVENTS.length;

/* Canonical JSON (sorted keys), matching the capsule contract, so
   divergence is "first event whose kind/name/data differs". */
function canonical(value) {
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  if (value && typeof value === "object") {
    return "{" + Object.keys(value).sort()
      .map((k) => JSON.stringify(k) + ":" + canonical(value[k])).join(",") + "}";
  }
  return JSON.stringify(value);
}

function firstDivergenceSeq(recorded, replayed) {
  for (let i = 0; i < recorded.length; i += 1) {
    const a = recorded[i];
    const b = replayed[i];
    if (!b || a.kind !== b.kind || a.name !== b.name ||
        canonical(a.data) !== canonical(b.data)) {
      return a.seq;
    }
  }
  return null;
}

const DIVERGENCE_SEQ = firstDivergenceSeq(EVENTS, REPLAY_EVENTS);

function money(cents) {
  const sign = cents < 0 ? "−" : "";
  return sign + "$" + (Math.abs(cents) / 100).toFixed(2);
}

function summarize(event) {
  const d = event.data;
  switch (event.name) {
    case "time.now": return "clock read from capsule: " + d.iso;
    case "uuid.uuid4": return "order id " + d.value.slice(0, 8) + "…";
    case "random.random": return d.purpose + " rolled " + d.value;
    case "inventory.reserve": return "reserved 2 × NB-441 (" + d.status + ")";
    case "pricing.quote": return "subtotal " + money(d.response.subtotal_cents);
    case "discount.applied":
      return d.code + " took " + money(d.discount_cents) +
             " off → total " + money(d.total_cents);
    case "payments.charge":
      return "charge " + money(d.request.amount_cents) + " → " + d.status;
    case "checkout.failed": return d.reason;
    case "checkout.completed": return "order placed, total " + money(d.total_cents);
    case "http.response": return "responded " + d.status;
    default: return event.kind;
  }
}

function pretty(value) { return JSON.stringify(value, null, 2); }

function decodeBody(b64) {
  try { return JSON.parse(atob(b64)); } catch (err) { return atob(b64); }
}

/* ---- DOM handles ---- */
const $ = (id) => document.getElementById(id);
const els = {
  skeleton: $("loading-skeleton"),
  app: $("app"),
  playPause: $("play-pause"),
  prev: $("step-prev"),
  next: $("step-next"),
  scrub: $("scrub"),
  cursorLabel: $("cursor-label"),
  compareToggle: $("compare-toggle"),
  divergenceBanner: $("divergence-banner"),
  eventList: $("event-list"),
  eventSummary: $("event-summary"),
  eventJson: $("event-detail-json"),
  requestSummary: $("request-summary"),
  requestJson: $("request-json"),
  responseSummary: $("response-summary"),
  responseJson: $("response-json"),
  comparisonPanel: $("comparison-panel"),
  comparisonSummary: $("comparison-summary"),
  comparisonRecorded: $("comparison-recorded"),
  comparisonReplayed: $("comparison-replayed"),
};

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

/* Build the timeline once; render() only restyles it. */
const eventItems = EVENTS.map((event) => {
  const li = document.createElement("li");
  li.className = "event-item";
  const button = document.createElement("button");
  button.type = "button";
  button.dataset.seq = String(event.seq);
  button.setAttribute("aria-label",
    "Jump to event " + event.seq + ": " + event.name);

  const seq = document.createElement("span");
  seq.className = "seq";
  seq.textContent = "seq " + event.seq;
  const chip = document.createElement("span");
  chip.className = "kind-chip kind-" + event.kind;
  chip.textContent = event.kind;
  const name = document.createElement("span");
  name.className = "name";
  name.textContent = event.name;
  const summary = document.createElement("span");
  summary.className = "summary";
  summary.textContent = summarize(event);
  button.append(seq, chip, name, summary);

  if (event.seq === DIVERGENCE_SEQ) {
    const marker = document.createElement("span");
    marker.className = "divergence-marker";
    marker.id = "divergence-marker";
    marker.textContent = "◆ divergence";
    marker.hidden = true;
    button.append(marker);
    li.classList.add("is-divergence");
  }

  button.addEventListener("click", () => {
    stopPlaying();
    setCursor(event.seq);
  });
  li.append(button);
  els.eventList.append(li);
  return li;
});

/* ---- state: cursor + compare; everything else is derived ---- */
let cursor = 0;
let compare = false;
let playTimer = null;

function render() {
  const current = cursor === 0 ? null : EVENTS[cursor - 1];

  els.scrub.value = String(cursor);
  els.cursorLabel.textContent = current
    ? "seq " + current.seq + " · " + current.name + " — " +
      cursor + " of " + MAX_CURSOR + " events applied"
    : "Request received — 0 of " + MAX_CURSOR + " events applied";
  els.prev.disabled = cursor === 0;
  els.next.disabled = cursor === MAX_CURSOR;

  eventItems.forEach((li, i) => {
    const seq = i + 1;
    li.classList.toggle("applied", seq <= cursor);
    li.classList.toggle("current", seq === cursor);
    li.classList.toggle("diverged",
      compare && DIVERGENCE_SEQ !== null && seq >= DIVERGENCE_SEQ);
    const button = li.querySelector("button");
    if (seq === cursor) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  });
  const marker = $("divergence-marker");
  if (marker) marker.hidden = !compare;

  /* Event detail */
  if (current) {
    els.eventSummary.textContent =
      "seq " + current.seq + " · " + current.kind + " — " + summarize(current);
    els.eventJson.textContent = pretty(current);
  } else {
    els.eventSummary.textContent =
      "Capsule " + CAPSULE.id + " opened; no events applied yet. " +
      "Integrity head " + CAPSULE.integrity.head_hash.slice(0, 12) + "…";
    els.eventJson.textContent = pretty({
      format: CAPSULE.format,
      id: CAPSULE.id,
      created_at: CAPSULE.created_at,
      integrity: CAPSULE.integrity,
    });
  }

  /* Request panel: constant, it is the capsule input. */
  els.requestSummary.textContent =
    CAPSULE.request.method + " " + CAPSULE.request.path;
  els.requestJson.textContent = pretty({
    method: CAPSULE.request.method,
    path: CAPSULE.request.path,
    headers: CAPSULE.request.headers,
    body: decodeBody(CAPSULE.request.body_b64),
  });

  /* Response panel: only known once the cursor reaches the end. */
  if (cursor < MAX_CURSOR) {
    els.responseSummary.textContent =
      "Pending — scrub to seq " + MAX_CURSOR + " to see the recorded response.";
    els.responseJson.textContent = pretty({ status: "pending" });
  } else {
    els.responseSummary.textContent = "";
    const status = document.createElement("span");
    status.className = "status-bad";
    status.textContent = "Recorded: " + CAPSULE.response.status + " — checkout_failed";
    els.responseSummary.append(status);
    els.responseJson.textContent = pretty({
      status: CAPSULE.response.status,
      headers: CAPSULE.response.headers,
      body: decodeBody(CAPSULE.response.body_b64),
    });
  }

  /* Comparison: replay-vs-recorded for the event under the cursor. */
  els.divergenceBanner.hidden = !compare;
  els.comparisonPanel.hidden = !compare;
  if (compare) {
    if (!current) {
      els.comparisonSummary.textContent =
        "Same request, same capsule inputs. Step forward: seq 1–5 replay " +
        "identically; the first divergence is seq " + DIVERGENCE_SEQ + ".";
      els.comparisonRecorded.textContent = pretty({ request: CAPSULE.request.path });
      els.comparisonReplayed.textContent = pretty({ request: CAPSULE.request.path });
    } else {
      const replayed = REPLAY_EVENTS[cursor - 1];
      const diverged = current.seq >= DIVERGENCE_SEQ;
      els.comparisonSummary.textContent = "";
      const verdict = document.createElement("span");
      verdict.className = diverged ? "verdict-diff" : "verdict-match";
      verdict.textContent = diverged
        ? (current.seq === DIVERGENCE_SEQ
            ? "◆ First divergence — replay departs from the recording here."
            : "Diverged — downstream of the seq " + DIVERGENCE_SEQ + " fix.")
        : "✓ Identical — replay consumed the recorded " + current.kind + " value.";
      els.comparisonSummary.append(verdict);
      els.comparisonRecorded.textContent = pretty({
        seq: current.seq, kind: current.kind, name: current.name, data: current.data,
      });
      els.comparisonReplayed.textContent = pretty({
        seq: replayed.seq, kind: replayed.kind, name: replayed.name, data: replayed.data,
      });
    }
  }
}

function setCursor(next) {
  cursor = Math.min(MAX_CURSOR, Math.max(0, next));
  render();
}

function stopPlaying() {
  if (playTimer !== null) {
    window.clearInterval(playTimer);
    playTimer = null;
  }
  els.playPause.textContent = "▶ Play";
  els.playPause.setAttribute("aria-label", "Play timeline");
  els.playPause.setAttribute("aria-pressed", "false");
}

function startPlaying() {
  if (cursor >= MAX_CURSOR) setCursor(0);
  els.playPause.textContent = "⏸ Pause";
  els.playPause.setAttribute("aria-label", "Pause timeline");
  els.playPause.setAttribute("aria-pressed", "true");
  const stepMs = reducedMotion.matches ? 1800 : 1100;
  playTimer = window.setInterval(() => {
    if (cursor >= MAX_CURSOR) { stopPlaying(); return; }
    setCursor(cursor + 1);
    if (cursor >= MAX_CURSOR) stopPlaying();
  }, stepMs);
}

els.playPause.addEventListener("click", () => {
  if (playTimer === null) startPlaying(); else stopPlaying();
});
els.prev.addEventListener("click", () => { stopPlaying(); setCursor(cursor - 1); });
els.next.addEventListener("click", () => { stopPlaying(); setCursor(cursor + 1); });
els.scrub.addEventListener("input", () => {
  stopPlaying();
  setCursor(Number(els.scrub.value));
});
els.compareToggle.addEventListener("change", () => {
  compare = els.compareToggle.checked;
  render();
});

/* Keyboard: arrows/Home/End anywhere except form fields, where the
   native slider behaviour already steps the cursor. */
document.addEventListener("keydown", (event) => {
  const tag = event.target && event.target.tagName;
  if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
  if (event.key === "ArrowRight") { stopPlaying(); setCursor(cursor + 1); }
  else if (event.key === "ArrowLeft") { stopPlaying(); setCursor(cursor - 1); }
  else if (event.key === "Home") { stopPlaying(); setCursor(0); }
  else if (event.key === "End") { stopPlaying(); setCursor(MAX_CURSOR); }
  else return;
  event.preventDefault();
});

/* Boot: skeleton is already painted; swap it for the app. */
function boot() {
  els.skeleton.hidden = true;
  els.app.hidden = false;
  render();
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => {
    window.setTimeout(boot, reducedMotion.matches ? 60 : 450);
  });
} else {
  window.setTimeout(boot, reducedMotion.matches ? 60 : 450);
}
