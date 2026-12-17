// Visual FX & Telegram Haptic Feedback helpers for Poker Mini App (v7)

import { t } from "./i18n.js?v=7";

let stageBannerTimer = null;
let potAnimFrame = null;

export function haptic(type, style = "light") {
    const tg = window.Telegram?.WebApp;
    try {
        if (!tg?.HapticFeedback) return;
        if (type === "impact") tg.HapticFeedback.impactOccurred(style);
        else if (type === "notify") tg.HapticFeedback.notificationOccurred(style);
        else if (type === "select") tg.HapticFeedback.selectionChanged();
    } catch (_) {}
}

function getRelativeCenter(el, container) {
    if (!el || !container) return null;
    const r = el.getBoundingClientRect();
    const c = container.getBoundingClientRect();
    return {
        x: r.left - c.left + r.width / 2,
        y: r.top - c.top + r.height / 2,
    };
}

export function spawnFlyingChip(fromEl, toEl, delayMs = 0) {
    const fx = document.getElementById("fx-layer");
    if (!fx || !fromEl || !toEl) return;
    const start = getRelativeCenter(fromEl, fx);
    const end = getRelativeCenter(toEl, fx);
    if (!start || !end) return;

    setTimeout(() => {
        const chip = document.createElement("div");
        chip.className = "flying-chip";
        chip.style.left = `${start.x}px`;
        chip.style.top = `${start.y}px`;
        fx.appendChild(chip);

        requestAnimationFrame(() => {
            requestAnimationFrame(() => {
                chip.style.left = `${end.x}px`;
                chip.style.top = `${end.y}px`;
                chip.style.transform = "translate(-50%, -50%) scale(0.72)";
            });
        });
        setTimeout(() => {
            chip.style.opacity = "0";
            setTimeout(() => chip.remove(), 220);
        }, 440);
    }, delayMs);
}

export function spawnWinnerConfetti(targetEl) {
    const fx = document.getElementById("fx-layer");
    if (!fx || !targetEl) return;
    const center = getRelativeCenter(targetEl, fx);
    if (!center) return;

    const colors = ["#fbbf24", "#fde68a", "#22c55e", "#f97316", "#ffffff"];
    for (let i = 0; i < 18; i++) {
        const dot = document.createElement("div");
        dot.className = "confetti-dot";
        dot.style.left = `${center.x}px`;
        dot.style.top = `${center.y}px`;
        dot.style.background = colors[i % colors.length];
        fx.appendChild(dot);

        const angle = (Math.PI * 2 * i) / 18 + (Math.random() - 0.5) * 0.35;
        const dist = 36 + Math.random() * 58;
        const dx = Math.cos(angle) * dist;
        const dy = Math.sin(angle) * dist - 14;
        const rot = Math.round((Math.random() - 0.5) * 320);

        requestAnimationFrame(() => {
            requestAnimationFrame(() => {
                dot.style.transform = `translate(calc(-50% + ${dx}px), calc(-50% + ${dy}px)) rotate(${rot}deg) scale(0.35)`;
                dot.style.opacity = "0";
            });
        });
        setTimeout(() => dot.remove(), 1000);
    }
}

export function showStageBanner(stage) {
    const banner = document.getElementById("stage-banner");
    const labels = t("stageLabels");
    const label = labels && labels[stage];
    if (!banner || !label) return;
    banner.textContent = label;
    banner.classList.remove("hidden");
    banner.style.animation = "none";
    void banner.offsetWidth;
    banner.style.animation = "";
    clearTimeout(stageBannerTimer);
    stageBannerTimer = setTimeout(() => banner.classList.add("hidden"), 1550);
}

export function animatePotCounter(fromVal, toVal) {
    const el = document.getElementById("pot-amount");
    const pill = document.getElementById("pot-pill");
    if (!el) return;
    if (potAnimFrame) cancelAnimationFrame(potAnimFrame);

    if (fromVal === toVal || toVal === 0) {
        el.textContent = toVal;
        return;
    }

    if (pill && toVal > fromVal) {
        pill.classList.remove("pot-bump");
        void pill.offsetWidth;
        pill.classList.add("pot-bump");
    }

    const startTime = performance.now();
    const duration = 260;
    const step = (now) => {
        const progress = Math.min(1, (now - startTime) / duration);
        const eased = 1 - Math.pow(1 - progress, 3);
        el.textContent = Math.round(fromVal + (toVal - fromVal) * eased);
        if (progress < 1) {
            potAnimFrame = requestAnimationFrame(step);
        }
    };
    potAnimFrame = requestAnimationFrame(step);
}
