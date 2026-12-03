// Shared jsdom setup for the static JS tests. Nothing here starts a browser.
import { JSDOM } from "jsdom";

const PAGE = `<!doctype html><body>
    <div id="orc-progress" class="orc-progress hidden"><div id="orc-progress-bar"></div></div>
    <div id="admin-navbar-collapse" class="hidden"></div>
    <button id="orc-navbar-toggle" aria-expanded="false"></button>
    <button id="runner" class="orc-runner" data-id="Lamp">Lamp</button>
    <button id="queued" class="orc-runner" data-id="Lamp">q</button>
    <div id="test-root"></div>
</body>`;

const dom = new JSDOM(PAGE, { url: "http://localhost/" });
const { window } = dom;
const { document } = window;
window.matchMedia = () => ({ matches: false });
window.resizeTo = () => {};

Object.assign(globalThis, {
    window,
    document: window.document,
    location: window.location,
    Element: window.Element,
    HTMLElement: window.HTMLElement,
    HTMLTemplateElement: window.HTMLTemplateElement,
    alert: () => {},
});

// Replace fetch with a stub that answers from `responses`, keyed by URL path.
export function stubFetch(responses) {
    const calls = [];
    globalThis.fetch = async (url) => {
        calls.push(String(url));
        const hit = responses[String(url)];
        if (!hit) throw new Error(`unexpected fetch ${url}`);
        return { ok: hit.status < 400, status: hit.status, json: async () => hit.body };
    };
    return calls;
}

// Replace only the test area. Elements outside it are wired once at import and must persist.
export function setBody(html) {
    document.getElementById("test-root").innerHTML = html;
}

export { window, document };
