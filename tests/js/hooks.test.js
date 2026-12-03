import { test } from "node:test";
import assert from "node:assert/strict";

import { Hooks } from "../../src/orc/static/hooks.js";

test("register rejects an object without onPress", () => {
    assert.throws(() => new Hooks().register({}), TypeError);
});

test("ensure rejects an object without onCommand", () => {
    assert.throws(() => new Hooks().ensure({}), TypeError);
});

test("onPress stops at the first plugin that returns non-true", async () => {
    const hooks = new Hooks();
    const later = [];
    hooks.register({ onPress: () => false });
    hooks.register({ onPress: () => later.push("ran") });
    assert.equal(await hooks.onPress("Lamp"), false);
    assert.deepEqual(later, []);
});

test("onPress returns true when every plugin returns true", async () => {
    const hooks = new Hooks().register({ onPress: () => true });
    assert.equal(await hooks.onPress("Lamp"), true);
});

test("onCommand is false when an ensure hook refuses", async () => {
    const hooks = new Hooks().ensure({ onCommand: () => false });
    assert.equal(await hooks.onCommand("Lamp", null, "/x"), false);
});

test("onCommand is true with no ensure hooks", async () => {
    assert.equal(await new Hooks().onCommand("Lamp", null, "/x"), true);
});
