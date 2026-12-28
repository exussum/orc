import { orcHooks } from "./hooks.js";

export { orcHooks as hooks };

function isInvalidResponse(response) {
    return !response || (response.status >= 400 && response.status < 500);
}

export function hardRefresh() {
    window.location.href = window.location.pathname + "?_=" + Date.now();
}

export function startProgress(seconds) {
    if (!seconds || seconds <= 2) return;
    const container = document.getElementById("orc-progress");
    const bar = document.getElementById("orc-progress-bar");
    container.style.display = "flex";
    bar.style.transition = "none";
    bar.style.width = "0%";
    void bar.offsetWidth;
    bar.style.transition = `width ${seconds}s linear`;
    bar.style.width = "100%";
    return container;
}


export async function get(url, el, onFailure = () => {}) {
    if (!(await orcHooks.onCommand(el?.dataset.name, el, url))) {
        onFailure();
        return false;
    }
    if (el?.dataset.skipDelay) {
        const parsed = new URL(url, location.origin);
        parsed.searchParams.set("skip_delay", "1");
        url = parsed.pathname + parsed.search;
        delete el.dataset.skipDelay;
    }
    if (el) el.disabled = true;
    const container = el ? startProgress(parseFloat(el.dataset.duration || "0")) : null;
    let response = null;

    try {
        response = await fetch(url);
        if (!response.ok) {
            throw Error(`Response status: ${response.status}`);
        }
        return await response.json();
    } catch (error) {
        console.error(error.message);
        if (isInvalidResponse(response)) {
            hardRefresh();
        }
        onFailure();
        return false;
    } finally {
        if (el) el.disabled = false;
        if (container) container.style.display = "none";
    }
}


export async function pauseJob(el) {
    const done = await get(`/api/schedule/${el.dataset.queue}/${el.dataset.id}/pause?paused=${el.checked ? 0 : 1}`, el, () => {
        el.checked = !el.checked;
    });
    const state = el.closest("tr").querySelector(".orc-job-state");
    if (done && state) state.textContent = el.checked ? state.dataset.state : "disabled";
}

function clearQueued(el) {
    el.classList.remove("orc-button-queued");
    el.style.transition = "none";
    el.style.removeProperty("--orc-queued-sweep");
    delete el.dataset.queuedFrom;
    delete el.dataset.queuedUntil;
}

function startQueued(el, { start, until }) {
    const left = new Date(until) - Date.now();
    if (left <= 0) return clearQueued(el);
    el.dataset.queuedFrom = start;
    el.dataset.queuedUntil = until;
    el.classList.add("orc-button-queued");
    el.style.transition = "none";
    el.style.setProperty("--orc-queued-sweep", `${360 - (left / (new Date(until) - new Date(start))) * 342}deg`);
    void el.offsetWidth;
    el.style.transition = `--orc-queued-sweep ${left / 1000}s linear`;
    el.style.setProperty("--orc-queued-sweep", "360deg");
    setTimeout(() => clearQueued(el), left);
}

async function runAction(el) {
    if (el.dataset.queuedUntil) {
        const left = new Date(el.dataset.queuedUntil) - Date.now();
        if (left > (new Date(el.dataset.queuedUntil) - new Date(el.dataset.queuedFrom)) * 0.05) {
            if (await get(`/api/schedule/adhoc/${el.dataset.id}/cancel`)) clearQueued(el);
        }
        return;
    }
    if (!(await orcHooks.onPress(el.dataset.id, el))) return;
    if ("noFunc" in el.dataset) {
        alert(
            `"${el.dataset.id}" does nothing: its plugin has no server action, and no browser hook handled the press.\n\n` +
                `Name a function after the module on its plugin line in config.ccfg, or register a hook for it — orc.hooks.register({ onPress(name) { ... } }).`,
        );
        return;
    }
    const params = new URLSearchParams();
    if (el.dataset.state) params.set("state", el.dataset.state);
    if (el.dataset.device) params.set("device", el.dataset.device);
    const query = params.size ? `?${params}` : "";
    const result = await get(`/api/${el.dataset.type || "run"}/${el.dataset.id}${query}`, el);
    if (result?.queued) startQueued(el, result.queued);
}

export function wire(selector, event, handler) {
    document.querySelectorAll(selector).forEach((el) => el.addEventListener(event, (e) => handler(e.currentTarget, e)));
}

// Clone a <dialog> from a template holder, append it to the page, and wire its close button.
export function dialogFor(templates, templateId, closeId) {
    const dialog = templates.querySelector(`#${templateId}`).content.firstElementChild.cloneNode(true);
    document.body.appendChild(dialog);
    dialog.querySelector(`#${closeId}`).onclick = () => dialog.close();
    return dialog;
}

wire(".orc-config-runner", "click", runAction);
wire(".orc-runner", "click", runAction);

document.querySelectorAll(".orc-button-queued").forEach((el) => startQueued(el, { start: el.dataset.queuedFrom, until: el.dataset.queuedUntil }));

function revealOverflowCarets(root) {
    for (const action of root.querySelectorAll(".orc-log-action.truncate")) {
        if (action.scrollWidth > action.clientWidth) {
            action.parentElement.querySelector(".orc-log-caret")?.classList.remove("invisible");
        }
    }
}

document.addEventListener("click", (e) => {
    const row = e.target.closest("tr");
    if (!row) return;
    if (!row.classList.contains("orc-log-parent")) {
        row.querySelector(".orc-log-action")?.classList.toggle("truncate");
        return;
    }
    const open = row.classList.toggle("orc-log-open");
    const table = row.closest("table");
    const descendants = table.querySelectorAll(`[data-log-parent="${row.dataset.logId}"]`);
    descendants.forEach((r) => r.classList.toggle("hidden", !open));
    if (open) {
        [row, ...descendants].forEach((r) => r.querySelector(".orc-log-action")?.classList.remove("truncate"));
        revealOverflowCarets(table);
    }
});

revealOverflowCarets(document);

document.getElementById("orc-navbar-toggle")?.addEventListener("click", (e) => {
    const menu = document.getElementById("admin-navbar-collapse");
    const open = menu.classList.toggle("hidden");
    e.currentTarget.setAttribute("aria-expanded", String(!open));
});

if (window.matchMedia("(display-mode: standalone)").matches) window.resizeTo(400, 670);

window.addEventListener("pageshow", (e) => {
    if (e.persisted) location.reload();
});
