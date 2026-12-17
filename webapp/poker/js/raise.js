// Pro Raise Sheet controls & preset calculations for Poker Mini App (v7)

import { haptic } from "./fx.js?v=7";
import { t } from "./i18n.js?v=7";

let getTableFn = () => null;
let sendMoveFn = () => {};

export function initRaiseController({ getTable, sendMove }) {
    getTableFn = getTable;
    sendMoveFn = sendMove;
}

function getRaisePresetValues() {
    const currentTable = getTableFn();
    if (!currentTable || !currentTable.viewer_actions) return null;
    const va = currentTable.viewer_actions;
    const minR = Math.min(va.min_raise, va.max_raise);
    const maxR = Math.max(va.min_raise, va.max_raise);
    const pot = currentTable.pot || 0;
    const highest = currentTable.highest_bet || currentTable.big_blind || 20;
    const clamp = (v) => Math.min(maxR, Math.max(minR, Math.round(v)));
    return {
        min: minR,
        "2x": clamp(highest * 2),
        half_pot: clamp(highest + Math.floor(pot / 2)),
        pot: clamp(highest + pot),
        allin: maxR,
        minR,
        maxR,
    };
}

export function syncRaiseControls(va, data) {
    const slider = document.getElementById("raise-slider");
    const minR = Math.min(va.min_raise, va.max_raise);
    const maxR = Math.max(va.min_raise, va.max_raise);
    const step = Math.max(1, data.small_blind || 10);

    const prevMin = Number(slider.min);
    const prevMax = Number(slider.max);
    slider.min = minR;
    slider.max = maxR;
    slider.step = step;

    if (
        prevMin !== minR ||
        prevMax !== maxR ||
        Number(slider.value) < minR ||
        Number(slider.value) > maxR
    ) {
        slider.value = minR;
    }

    const minLbl = document.getElementById("raise-min-label");
    const maxLbl = document.getElementById("raise-max-label");
    if (minLbl) minLbl.textContent = `${minR} 🪙`;
    if (maxLbl) maxLbl.textContent = `${maxR} 🪙`;

    const presets = getRaisePresetValues();
    if (presets) {
        const setSub = (id, v) => {
            const el = document.getElementById(id);
            if (el) el.textContent = v;
        };
        setSub("preset-min-val", presets.min);
        setSub("preset-2x-val", presets["2x"]);
        setSub("preset-half-val", presets.half_pot);
        setSub("preset-pot-val", presets.pot);
        setSub("preset-allin-val", presets.allin);
    }

    updateRaiseDisplay();
}

export function toggleRaiseSlider() {
    const panel = document.getElementById("raise-panel");
    const isOpening = panel.classList.contains("hidden");
    panel.classList.toggle("hidden");
    if (isOpening) {
        haptic("select");
        updateRaiseDisplay();
    }
}

export function closeRaisePanel() {
    document.getElementById("raise-panel").classList.add("hidden");
}

export function stepRaise(direction) {
    const slider = document.getElementById("raise-slider");
    const bb = getTableFn()?.big_blind || 20;
    const minR = Number(slider.min);
    const maxR = Number(slider.max);
    const cur = Number(slider.value);
    const next = Math.min(maxR, Math.max(minR, cur + direction * bb));
    if (next !== cur) {
        slider.value = next;
        haptic("select");
        updateRaiseDisplay();
    }
}

export function updateRaiseDisplay() {
    const slider = document.getElementById("raise-slider");
    if (!slider) return;
    const val = Number(slider.value);
    const minR = Number(slider.min);
    const maxR = Number(slider.max);
    const pct = maxR > minR ? ((val - minR) / (maxR - minR)) * 100 : 100;
    slider.style.setProperty("--slider-pct", `${pct.toFixed(1)}%`);

    document.getElementById("raise-val").textContent = val;

    const bb = getTableFn()?.big_blind || 20;
    const bbBadge = document.getElementById("raise-bb-badge");
    if (bbBadge && bb > 0) {
        const ratio = val / bb;
        bbBadge.textContent = `${Number.isInteger(ratio) ? ratio : ratio.toFixed(1)} BB`;
    }

    const decBtn = document.getElementById("btn-raise-dec");
    const incBtn = document.getElementById("btn-raise-inc");
    if (decBtn) decBtn.disabled = val <= minR;
    if (incBtn) incBtn.disabled = val >= maxR;

    const isAllIn = val >= maxR;
    const confirmBtn = document.getElementById("btn-raise-confirm");
    if (confirmBtn) {
        confirmBtn.textContent = isAllIn ? t("btnAllInConfirm", val) : t("btnRaiseConfirm", val);
        confirmBtn.classList.toggle("is-allin", isAllIn);
    }

    const presets = getRaisePresetValues();
    if (presets) {
        document.querySelectorAll(".chip-btn[data-preset]").forEach((btn) => {
            const key = btn.getAttribute("data-preset");
            btn.classList.toggle("active", presets[key] === val);
        });
    }
}

export function setRaisePreset(preset) {
    const presets = getRaisePresetValues();
    if (!presets || presets[preset] === undefined) return;
    const slider = document.getElementById("raise-slider");
    slider.value = presets[preset];
    haptic("select");
    updateRaiseDisplay();
}

export function sendRaise() {
    const val = parseInt(document.getElementById("raise-slider").value, 10);
    haptic("impact", "medium");
    sendMoveFn("raise", val);
    closeRaisePanel();
}
