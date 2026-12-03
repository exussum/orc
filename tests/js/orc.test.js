import { test } from "node:test";
import assert from "node:assert/strict";

import { stubFetch, setBody, document } from "./dom.js";

// Import after the DOM exists: orc.js wires listeners on load.
const orc = await import("../../src/orc/static/orc.js");

test("get returns parsed json on success", async () => {
    stubFetch({ "/api/x": { status: 200, body: { ok: true } } });
    assert.deepEqual(await orc.get("/api/x"), { ok: true });
});

test("get calls onFailure and returns false on a 500", async () => {
    stubFetch({ "/api/x": { status: 500, body: {} } });
    let failed = false;
    assert.equal(await orc.get("/api/x", null, () => (failed = true)), false);
    assert.equal(failed, true);
});

test("get disables the element while the request runs", async () => {
    setBody('<button id="b"></button>');
    const button = document.getElementById("b");
    let during;
    globalThis.fetch = async () => {
        during = button.disabled;
        return { ok: true, status: 200, json: async () => ({}) };
    };
    await orc.get("/api/x", button);
    assert.equal(during, true);
    assert.equal(button.disabled, false);
});

test("dialogFor clones the template and wires close", () => {
    setBody(`<div id="holder"><template id="tpl"><dialog id="d"><button id="x">x</button></dialog></template></div>`);
    const templates = document.getElementById("holder");
    const dialog = orc.dialogFor(templates, "tpl", "x");
    assert.equal(dialog.id, "d");
    assert.ok(document.body.contains(dialog));
    dialog.close = () => (dialog.closed = true);
    dialog.querySelector("#x").click();
    assert.equal(dialog.closed, true);
});

test("wire attaches the handler to every match", () => {
    setBody('<span class="w"></span><span class="w"></span>');
    const seen = [];
    orc.wire(".w", "click", (el) => seen.push(el));
    for (const el of document.querySelectorAll(".w")) el.click();
    assert.equal(seen.length, 2);
});

test("pauseJob reverts the checkbox when the request fails", async () => {
    setBody(`<table><tr><td><input id="c" type="checkbox" data-queue="q" data-id="7"></td><td class="orc-job-state" data-state="on">on</td></tr></table>`);
    stubFetch({ "/api/schedule/q/7/pause?paused=1": { status: 500, body: {} } });
    const box = document.getElementById("c");
    await orc.pauseJob(box);
    assert.equal(box.checked, true);
});

test("runner button calls its run endpoint", async () => {
    const calls = stubFetch({ "/api/run/Lamp": { status: 200, body: {} } });
    document.getElementById("runner").click();
    await new Promise((r) => setTimeout(r, 0));
    assert.deepEqual(calls, ["/api/run/Lamp"]);
});

test("queued runner press cancels when the job is still waiting", async () => {
    const future = new Date(Date.now() + 60_000).toISOString();
    const past = new Date(Date.now() - 120_000).toISOString();
    const el = document.getElementById("queued");
    el.dataset.queuedFrom = past;
    el.dataset.queuedUntil = future;
    const calls = stubFetch({ "/api/schedule/adhoc/Lamp/cancel": { status: 200, body: {} } });
    el.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.deepEqual(calls, ["/api/schedule/adhoc/Lamp/cancel"]);
    delete el.dataset.queuedFrom;
    delete el.dataset.queuedUntil;
});

test("log parent row toggles its children", () => {
    setBody(`<table><tr class="orc-log-parent" data-log-id="1"><td><span class="orc-log-action"></span></td></tr>
        <tr data-log-parent="1" class="hidden"><td><span class="orc-log-action"></span></td></tr></table>`);
    const parent = document.querySelector(".orc-log-parent");
    const child = document.querySelector("[data-log-parent]");
    parent.querySelector("td").click();
    assert.equal(parent.classList.contains("orc-log-open"), true);
    assert.equal(child.classList.contains("hidden"), false);
});

test("navbar toggle flips the menu and aria-expanded", () => {
    document.getElementById("orc-navbar-toggle").click();
    assert.equal(document.getElementById("admin-navbar-collapse").classList.contains("hidden"), false);
    assert.equal(document.getElementById("orc-navbar-toggle").getAttribute("aria-expanded"), "true");
});
