import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

import { stubFetch, setBody, document, window } from "./dom.js";

globalThis.iro = createRequire(import.meta.url)("../../src/orc/static/vendor/iro.min.js");
window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };

setBody(`
    <div class="orc-link-group">
        <button class="orc-colour-swatch" id="ct" data-kind="Light" data-id="CT" data-name="Ct" data-hue="" data-saturation="" data-kelvin="3003"></button>
        <button class="orc-colour-swatch" id="rgb" data-kind="Light" data-id="RGB" data-name="Rgb" data-hue="8" data-saturation="87" data-kelvin=""></button>
    </div>
    <dialog id="orc-colour-dialog"><div id="orc-colour-title"></div><div id="orc-colour-wheel"></div>
        <input type="range" min="2000" max="6500" step="100" value="4000" id="orc-colour-kelvin"/></dialog>`);

// Import after the DOM exists: device.js wires the swatches and the dialog on load.
await import("../../src/orc/static/device.js");

const kelvinSlider = document.getElementById("orc-colour-kelvin");

function kelvinHex(kelvin) {
    const colour = new iro.Color("#ffffff");
    colour.kelvin = kelvin;
    return colour.hexString;
}

function background(el) {
    const probe = document.createElement("div");
    probe.style.background = el.style.background;
    return probe.style.background;
}

function css(hex) {
    const probe = document.createElement("div");
    probe.style.background = hex;
    return probe.style.background;
}

async function changeKelvin(swatch, kelvin) {
    swatch.click();
    kelvinSlider.value = kelvin;
    kelvinSlider.dispatchEvent(new window.Event("input"));
    kelvinSlider.dispatchEvent(new window.Event("change"));
    await new Promise(resolve => setTimeout(resolve, 0));
}

test("ct swatch paints its kelvin", () => {
    assert.equal(background(document.getElementById("ct")), css(kelvinHex(3003)));
});

test("kelvin change survives reopen", async () => {
    const swatch = document.getElementById("rgb");
    stubFetch({ "/api/device/Light/RGB?state=ct:5000": { status: 200, body: {} } });
    await changeKelvin(swatch, 5000);
    kelvinSlider.value = 4000;
    swatch.click();
    assert.equal(kelvinSlider.value, "5000");
    assert.equal(background(swatch), css(kelvinHex(5000)));
});

test("failed kelvin send repaints old colour", async () => {
    const swatch = document.getElementById("ct");
    stubFetch({ "/api/device/Light/CT?state=ct:6000": { status: 500, body: {} } });
    await changeKelvin(swatch, 6000);
    assert.equal(swatch.dataset.kelvin, "3003");
    assert.equal(background(swatch), css(kelvinHex(3003)));
});
