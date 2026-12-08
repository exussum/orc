import { get, wire } from "./orc.js";

const acSelections = {};

function acQuery(group, id) {
    return document.querySelectorAll(`.orc-ac-${group}[data-id="${id}"]`);
}

function selectOne(group, id, el) {
    acQuery(group, id).forEach(btn => btn.classList.remove('orc-selected'));
    el.classList.add('orc-selected');
}

function resetGroup(group, id, disabled) {
    acQuery(group, id).forEach(btn => {
        btn.disabled = disabled;
        btn.classList.remove('orc-selected');
    });
}

function setAcOff(id) {
    resetGroup('mode', id, true);
    resetGroup('fan', id, true);
    acQuery('set', id).forEach(btn => { btn.disabled = true; });
    const temp = document.querySelector(`input.orc-ac-ctrl[data-id="${id}"]`);
    if (temp) { temp.disabled = true; temp.classList.remove('orc-selected'); }
}

function startAcWizard(id) {
    acSelections[id] = {};
    resetGroup('mode', id, false);
    resetGroup('fan', id, true);
    acQuery('set', id).forEach(btn => btn.disabled = true);
    const temp = document.querySelector(`input.orc-ac-ctrl[data-id="${id}"]`);
    if (temp) temp.disabled = false;
}

const acGroups = {
    power: {
        onSelect(id, el) {
            if (el.dataset.state === 'off') setAcOff(id);
            else startAcWizard(id);
            get(`/api/device/${el.dataset.kind}/${id}?state=${el.dataset.state}`, el);
        },
    },
    mode: {
        onSelect(id, el) {
            const mode = el.dataset.value;
            acSelections[id] = { ...acSelections[id], mode, fan: undefined };
            const dry = mode === 'dry';
            resetGroup('fan', id, dry);
            acQuery('set', id).forEach(btn => btn.disabled = !dry);
        },
    },
    fan: {
        onSelect(id, el) {
            acSelections[id] = { ...acSelections[id], fan: el.dataset.value };
            acQuery('set', id).forEach(btn => btn.disabled = false);
        },
    },
};

Object.entries(acGroups).forEach(([group, { onSelect }]) => {
    document.querySelectorAll(`.orc-ac-${group}`).forEach(el => {
        el.addEventListener('pointerdown', () => selectOne(group, el.dataset.id, el));
        el.addEventListener('click', () => onSelect(el.dataset.id, el));
    });
});

document.querySelectorAll('.orc-ac-set').forEach(el => {
    el.addEventListener('click', () => {
        const id = el.dataset.id;
        const temp = document.querySelector(`input.orc-ac-ctrl[data-id="${id}"]`)?.value;
        const { fan = "", mode } = acSelections[id] || {};
        get(`/api/device/${el.dataset.kind}/${id}?state=ac:${mode}:${fan}:${temp}`, el);
        ['power', 'fan', 'mode'].forEach(g => acQuery(g, id).forEach(btn => btn.classList.remove('orc-selected')));
    });
});

document.querySelectorAll(".orc-ac-power[data-state='off']").forEach(el => setAcOff(el.dataset.id));

function linkGroup(el, selector) {
    const group = el.closest('.orc-link-group');
    return group.hasAttribute('data-linked') ? group.querySelectorAll(selector) : [el];
}

document.querySelectorAll('.orc-device-slider').forEach(slider => {
    slider.addEventListener('input', () => linkGroup(slider, '.orc-device-slider').forEach(member => { member.value = slider.value; }));
});

function sendDevices(members, state) {
    const devices = [...members].map(el => ({ kind: el.dataset.kind, name: el.dataset.id, state }));
    return fetch('/api/devices', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ devices }),
    }).then(response => response.ok).catch(() => false);
}

wire('.orc-device-slider', 'change', (slider) => {
    const members = linkGroup(slider, '.orc-device-slider');
    members.forEach(member => { member.value = slider.value; });
    sendDevices(members, slider.value);
});

document.querySelectorAll('input.orc-ac-ctrl').forEach(slider => {
    const display = document.querySelector(`.orc-ac-temp[data-id="${slider.dataset.id}"]`);
    if (display) slider.addEventListener('input', () => display.textContent = slider.value);
});

function showToggle(btn, on) {
    btn.toggleAttribute('data-on', on);
    btn.querySelector('use').setAttribute('href', `/static/icons.svg#${btn.dataset.icon}${on ? '' : '-outline'}`);
}

async function setToggle(btn, on) {
    if (await get(`/api/device/${btn.dataset.kind}/${btn.dataset.id}?state=${on ? 'on' : 'off'}`, btn)) showToggle(btn, on);
}

document.querySelectorAll('.orc-device-toggle').forEach(btn => {
    btn.addEventListener('click', () => {
        const on = !btn.hasAttribute('data-on');
        linkGroup(btn, '.orc-device-toggle').forEach(member => setToggle(member, on));
    });
});

const colourDialog = document.getElementById('orc-colour-dialog');
const colourWheel = new iro.ColorPicker('#orc-colour-wheel', { width: 200, color: '#ffffff', layout: [{ component: iro.ui.Wheel }] });
const kelvinSlider = document.getElementById('orc-colour-kelvin');
let colourTarget = null;

// A swatch's data-* is the light's last known colour: hue and saturation in RGB mode, kelvin in CT mode.
function swatchColour({ hue, saturation, kelvin }) {
    const colour = new iro.Color('#ffffff');
    if (hue && saturation) colour.hsv = { h: hue * 3.6, s: +saturation, v: 100 };
    else if (kelvin) colour.kelvin = +kelvin;
    else return null;
    return colour;
}

function paintSwatch(swatch) {
    swatch.style.background = swatchColour(swatch.dataset)?.hexString ?? '';
}

function previewColour(hex) {
    linkGroup(colourTarget, '.orc-colour-swatch').forEach(swatch => { swatch.style.background = hex; });
}

function sendColour(state, fields) {
    const swatches = linkGroup(colourTarget, '.orc-colour-swatch');
    sendDevices(swatches, state).then(ok => {
        swatches.forEach(swatch => {
            if (ok) Object.assign(swatch.dataset, fields);
            paintSwatch(swatch);
        });
    });
}

document.querySelectorAll('.orc-colour-swatch').forEach(swatch => {
    paintSwatch(swatch);
    swatch.addEventListener('click', () => {
        colourTarget = swatch;
        document.getElementById('orc-colour-title').textContent = swatch.dataset.name;
        colourWheel.color.hsv = swatchColour(swatch.dataset)?.hsv ?? { h: 0, s: 0, v: 100 };
        kelvinSlider.value = swatch.dataset.kelvin || 4000;
        colourDialog.showModal();
    });
});

colourWheel.on('input:end', (color) => {
    const hue = Math.round(color.hue / 3.6), saturation = Math.round(color.saturation);
    previewColour(color.hexString);
    sendColour(`hue:${hue}:${saturation}`, { hue, saturation, kelvin: '' });
});

kelvinSlider.addEventListener('input', () => {
    colourWheel.color.kelvin = +kelvinSlider.value;
    previewColour(colourWheel.color.hexString);
});

kelvinSlider.addEventListener('change', () => sendColour(`ct:${kelvinSlider.value}`, { hue: '', saturation: '', kelvin: kelvinSlider.value }));

document.querySelectorAll('.orc-link').forEach(button => {
    button.addEventListener('click', () => {
        const group = button.closest('.orc-link-group');
        const linked = button.getAttribute('aria-pressed') !== 'true';
        button.setAttribute('aria-pressed', linked);
        button.querySelector('use').setAttribute('href', `/static/icons.svg#lock-${linked ? 'closed' : 'open'}`);
        group.toggleAttribute('data-linked', linked);
        group.querySelectorAll('.orc-link-follower').forEach(follower => follower.classList.toggle('hidden', linked));
    });
});

const sliderTip = document.createElement('div');
sliderTip.className = 'fixed z-50 -translate-x-1/2 -translate-y-full px-1.5 py-0.5 text-xs rounded bg-black/80 text-white pointer-events-none hidden';
document.body.appendChild(sliderTip);

function showSliderTip(slider) {
    const rect = slider.getBoundingClientRect();
    const min = +slider.min || 0, max = +slider.max || 100;
    const pct = (slider.value - min) / (max - min);
    const thumb = 16;
    sliderTip.textContent = slider.value;
    sliderTip.style.left = `${rect.left + thumb / 2 + pct * (rect.width - thumb)}px`;
    sliderTip.style.top = `${rect.top - 6}px`;
    sliderTip.classList.remove('hidden');
}

document.querySelectorAll('input[type="range"]').forEach(slider => {
    slider.addEventListener('input', () => showSliderTip(slider));
    ['change', 'pointerup', 'blur'].forEach(ev => slider.addEventListener(ev, () => sliderTip.classList.add('hidden')));
});

function markScrollEdges(box) {
    const max = box.scrollWidth - box.clientWidth;
    box.toggleAttribute('data-more-left', box.scrollLeft > 1);
    box.toggleAttribute('data-more-right', box.scrollLeft < max - 1);
}

document.querySelectorAll('.orc-device-box').forEach(box => {
    box.addEventListener('scroll', () => markScrollEdges(box));
    new ResizeObserver(() => markScrollEdges(box)).observe(box);
});
