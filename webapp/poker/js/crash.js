// Crash (Tavern Rocket) 60 FPS Canvas Client Module (v12)

import { haptic } from "./fx.js?v=14";
import { t } from "./i18n.js?v=14";

let deps = {
    getInitData: () => "",
    getChatId: () => null,
    getBalance: () => 0,
    setBalance: () => {},
    showNotice: () => {},
    onRoundComplete: () => {},
};

let crashBet = 50;
let autoCashout = null; // null | 1.5 | 2 | 3 | 5 | 10
let crashHistory = [];
let flightState = "idle"; // idle | flying | cashed_out | crashed
let startMultiplier = 0.5;
let growthRate = 0.14;
let flightStartMs = 0;
let currentMult = 0.5;
let finalCrashPoint = null;
let animId = null;
let tickInterval = null;
let cashoutInFlight = false;
let lastReadoutUpdateMs = 0;
let particles = [];
let shockwave = 0;

export function initCrashController(injected) {
    deps = { ...deps, ...injected };
    renderCrashUI();
    drawCrashCanvas();
}

export async function loadCrashHistory() {
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    if (!initData) return;
    const qs = new URLSearchParams({ init_data: initData });
    if (chatId) qs.set("chat_id", String(chatId));
    try {
        const resp = await fetch(`/api/crash/history?${qs.toString()}`);
        if (!resp.ok) return;
        const data = await resp.json();
        crashHistory = data.history || [];
        renderCrashHistory();
    } catch (_) {}
}

export function setCrashBet(val) {
    if (flightState === "flying") return;
    crashBet = Number(val);
    haptic("select");
    document.querySelectorAll(".crash-chip-btn").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.bet) === crashBet);
    });
    renderCrashUI();
}

export function setCrashAuto(val) {
    if (flightState === "flying") return;
    autoCashout = val ? Number(val) : null;
    haptic("select");
    document.querySelectorAll(".crash-auto-btn").forEach((b) => {
        const bVal = b.dataset.auto ? Number(b.dataset.auto) : null;
        b.classList.toggle("active", bVal === autoCashout);
    });
}

export function stopCrashLoops() {
    if (animId) {
        cancelAnimationFrame(animId);
        animId = null;
    }
    if (tickInterval) {
        clearInterval(tickInterval);
        tickInterval = null;
    }
}

export async function startCrashFlight() {
    if (flightState === "flying") return;
    if (crashBet > deps.getBalance()) {
        deps.showNotice(t("rlNoFunds"), false);
        return;
    }

    stopCrashLoops();
    cashoutInFlight = false;
    lastReadoutUpdateMs = 0;
    particles = [];
    shockwave = 0;
    finalCrashPoint = null;
    currentMult = startMultiplier;
    haptic("impact", "medium");

    try {
        const resp = await fetch("/api/crash/start", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({
                chat_id: deps.getChatId(),
                bet: crashBet,
                auto_cashout: autoCashout,
            }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            deps.showNotice(data.error || t("error"), false);
            return;
        }
        if (typeof data.balance === "number") deps.setBalance(data.balance);
        if (Array.isArray(data.history)) {
            crashHistory = data.history;
            renderCrashHistory();
        }
        if (data.finished && data.status === "crashed") {
            triggerCrashExplosion(data.crash_point || startMultiplier, data.balance);
            return;
        }

        startMultiplier = Number(data.start_multiplier || 0.5);
        growthRate = Number(data.growth_rate || 0.14);
        currentMult = startMultiplier;
        flightState = "flying";
        flightStartMs = performance.now();
        renderCrashUI();
        startCrashAnimLoop();
        tickInterval = setInterval(pollCrashTick, 320);
    } catch (_) {
        deps.showNotice(t("error"), false);
    }
}

async function pollCrashTick() {
    if (flightState !== "flying" || cashoutInFlight) return;
    try {
        const resp = await fetch("/api/crash/tick", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({}),
        });
        if (!resp.ok) return;
        const data = await resp.json();
        if (flightState !== "flying") return;

        if (data.finished) {
            if (Array.isArray(data.history)) {
                crashHistory = data.history;
                renderCrashHistory();
            }
            if (data.status === "cashed_out") {
                finishCashoutSuccess(data);
            } else if (data.status === "crashed") {
                triggerCrashExplosion(data.crash_point || currentMult, data.balance);
            }
        }
    } catch (_) {}
}

export async function cashoutCrash() {
    if (flightState !== "flying" || cashoutInFlight) return;
    cashoutInFlight = true;
    const requested = currentMult;
    // Immediately stop polling ticks so they cannot race with the user's cashout
    if (tickInterval) {
        clearInterval(tickInterval);
        tickInterval = null;
    }
    const cashBtn = document.getElementById("crash-cashout-btn");
    if (cashBtn) cashBtn.disabled = true;
    haptic("impact", "heavy");

    try {
        const resp = await fetch("/api/crash/cashout", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({ multiplier: requested }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            cashoutInFlight = false;
            if (cashBtn) cashBtn.disabled = false;
            deps.showNotice(data.error || t("error"), false);
            return;
        }
        if (Array.isArray(data.history)) {
            crashHistory = data.history;
            renderCrashHistory();
        }
        if (data.status === "cashed_out") {
            finishCashoutSuccess(data);
        } else {
            triggerCrashExplosion(data.crash_point || currentMult, data.balance);
        }
    } catch (_) {
        cashoutInFlight = false;
        if (cashBtn) cashBtn.disabled = false;
        deps.showNotice(t("error"), false);
    }
}

function finishCashoutSuccess(data) {
    stopCrashLoops();
    flightState = "cashed_out";
    currentMult = Number(data.cashed_multiplier || currentMult);
    finalCrashPoint = data.crash_point;
    if (typeof data.balance === "number") deps.setBalance(data.balance);
    haptic("notify", "success");
    deps.showNotice(t("crashWin", data.payout, currentMult), true);
    deps.onRoundComplete();
    renderCrashUI();
    drawCrashCanvas();
}

function triggerCrashExplosion(crashPt, newBalance) {
    stopCrashLoops();
    flightState = "crashed";
    currentMult = Number(crashPt);
    finalCrashPoint = Number(crashPt);
    if (typeof newBalance === "number") deps.setBalance(newBalance);
    haptic("notify", "error");
    deps.showNotice(t("crashBoom", currentMult, crashBet), false);
    deps.onRoundComplete();
    renderCrashUI();

    // Explosion particle burst animation
    shockwave = 1;
    for (let i = 0; i < 34; i++) {
        const a = Math.random() * Math.PI * 2;
        const sp = 1.5 + Math.random() * 5.2;
        particles.push({
            x: 0.78,
            y: 0.25,
            vx: Math.cos(a) * sp,
            vy: Math.sin(a) * sp,
            life: 1.0,
            color: i % 3 === 0 ? "#fde047" : i % 2 === 0 ? "#f97316" : "#ef4444",
            size: 2.5 + Math.random() * 3.5,
        });
    }

    let frames = 0;
    const boomStep = () => {
        frames++;
        shockwave += 3.5;
        particles.forEach((p) => {
            p.x += p.vx * 0.004;
            p.y += p.vy * 0.004;
            p.life -= 0.028;
        });
        particles = particles.filter((p) => p.life > 0);
        drawCrashCanvas();
        if (frames < 42) {
            animId = requestAnimationFrame(boomStep);
        }
    };
    animId = requestAnimationFrame(boomStep);
}

function startCrashAnimLoop() {
    const step = (now) => {
        if (flightState !== "flying") return;
        const elapsed = Math.max(0, (now - flightStartMs) / 1000);
        currentMult = Math.round(startMultiplier * Math.exp(growthRate * elapsed) * 100) / 100;

        // Auto-trigger cashout request as soon as visual hits autoCashout
        if (autoCashout && currentMult >= autoCashout) {
            cashoutCrash();
            return;
        }

        // Rocket exhaust sparks
        if (Math.random() < 0.75) {
            particles.push({
                x: 0.78,
                y: 0.25,
                vx: -2.2 - Math.random() * 2.5,
                vy: 1.2 + Math.random() * 2.2,
                life: 0.9,
                color: Math.random() < 0.5 ? "#fde047" : "#f97316",
                size: 2 + Math.random() * 2.5,
            });
        }
        particles.forEach((p) => {
            p.x += p.vx * 0.003;
            p.y += p.vy * 0.003;
            p.life -= 0.045;
        });
        particles = particles.filter((p) => p.life > 0);

        updateLiveReadout();
        drawCrashCanvas();
        animId = requestAnimationFrame(step);
    };
    animId = requestAnimationFrame(step);
}

function updateLiveReadout(force = false) {
    const now = performance.now();
    if (!force && now - lastReadoutUpdateMs < 90) return;
    lastReadoutUpdateMs = now;

    const multEl = document.getElementById("crash-mult-readout");
    const cashValEl = document.getElementById("crash-cashout-val");
    if (multEl) {
        multEl.textContent = `${currentMult.toFixed(2)}×`;
        const tier =
            currentMult >= 5 ? "mega" : currentMult >= 2 ? "hot" : currentMult < 1 ? "sub" : "";
        multEl.className = `crash-mult-readout ${flightState} ${tier}`.trim();
    }
    if (cashValEl && flightState === "flying") {
        const pot = Math.round(crashBet * currentMult);
        cashValEl.textContent = t("crashCashoutBtn", pot, currentMult);
    }
}

export function drawCrashCanvas() {
    const canvas = document.getElementById("crash-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth || 320;
    const h = canvas.clientHeight || 205;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
    }

    ctx.save();
    ctx.scale(dpr, dpr);

    // Dynamic sky gradient shifting with multiplier
    const bg = ctx.createLinearGradient(0, 0, 0, h);
    if (flightState === "crashed") {
        bg.addColorStop(0, "#3b0a14");
        bg.addColorStop(1, "#0d0f14");
    } else if (currentMult >= 5) {
        bg.addColorStop(0, "#3d2508");
        bg.addColorStop(1, "#0b1118");
    } else if (currentMult >= 2) {
        bg.addColorStop(0, "#0b3626");
        bg.addColorStop(1, "#0b1017");
    } else {
        bg.addColorStop(0, "#10192b");
        bg.addColorStop(1, "#090c12");
    }
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);

    // Subtle grid lines
    ctx.strokeStyle = "rgba(255, 255, 255, 0.05)";
    ctx.lineWidth = 1;
    for (let i = 1; i <= 4; i++) {
        const y = (h / 5) * i;
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(w, y);
        ctx.stroke();
    }

    // Exponential curve from bottom-left to rocket tip (starts at 0.50x)
    const progress =
        flightState === "idle"
            ? 0
            : Math.min(
                  1,
                  Math.log(Math.max(1, currentMult / startMultiplier)) / Math.log(12) + 0.12
              );
    const endX = 24 + (w - 64) * Math.min(0.86, progress);
    const endY = h - 22 - (h - 58) * Math.min(0.86, progress);

    if (flightState !== "idle") {
        // Glowing area fill under curve
        const areaGrad = ctx.createLinearGradient(0, endY, 0, h);
        if (flightState === "crashed") {
            areaGrad.addColorStop(0, "rgba(239, 68, 68, 0.35)");
            areaGrad.addColorStop(1, "rgba(239, 68, 68, 0.0)");
        } else {
            areaGrad.addColorStop(0, "rgba(226, 184, 87, 0.36)");
            areaGrad.addColorStop(1, "rgba(34, 197, 94, 0.0)");
        }
        ctx.beginPath();
        ctx.moveTo(24, h - 22);
        ctx.quadraticCurveTo(24 + (endX - 24) * 0.62, h - 24, endX, endY);
        ctx.lineTo(endX, h - 22);
        ctx.closePath();
        ctx.fillStyle = areaGrad;
        ctx.fill();

        // Main neon trajectory stroke
        ctx.beginPath();
        ctx.moveTo(24, h - 22);
        ctx.quadraticCurveTo(24 + (endX - 24) * 0.62, h - 24, endX, endY);
        ctx.lineWidth = 3.5;
        ctx.strokeStyle =
            flightState === "crashed"
                ? "#f43f5e"
                : currentMult >= 3
                  ? "#fde047"
                  : currentMult >= 1
                    ? "#4ade80"
                    : "#38bdf8";
        ctx.shadowColor = ctx.strokeStyle;
        ctx.shadowBlur = 12;
        ctx.stroke();
        ctx.shadowBlur = 0;

        // Particles
        for (const p of particles) {
            ctx.globalAlpha = Math.max(0, p.life);
            ctx.fillStyle = p.color;
            ctx.beginPath();
            ctx.arc(endX + (p.x - 0.78) * w, endY + (p.y - 0.25) * h, p.size, 0, Math.PI * 2);
            ctx.fill();
        }
        ctx.globalAlpha = 1;

        if (flightState === "crashed" && shockwave > 0) {
            ctx.beginPath();
            ctx.arc(endX, endY, shockwave, 0, Math.PI * 2);
            ctx.strokeStyle = `rgba(244, 63, 94, ${Math.max(0, 1 - shockwave / 120)})`;
            ctx.lineWidth = 3;
            ctx.stroke();
        }

        // Rocket tip icon
        ctx.font = "22px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(flightState === "crashed" ? "💥" : "🚀", endX, endY);
    }

    ctx.restore();
}

export function renderCrashHistory() {
    const strip = document.getElementById("crash-history");
    if (!strip) return;
    if (!crashHistory.length) {
        strip.innerHTML = `<span class="rl-hist-empty">${t("rlHistoryEmpty")}</span>`;
        return;
    }
    strip.innerHTML = crashHistory
        .slice(0, 12)
        .map((m) => {
            const cls = m >= 5 ? "mega" : m >= 2 ? "good" : "low";
            return `<span class="crash-hist-pill ${cls}">${Number(m).toFixed(2)}×</span>`;
        })
        .join("");
}

export function renderCrashUI() {
    const setupBar = document.getElementById("crash-setup-controls");
    const flyBar = document.getElementById("crash-fly-controls");
    const launchBtn = document.getElementById("crash-launch-btn");
    const subEl = document.getElementById("crash-sub-readout");

    const flying = flightState === "flying";
    if (setupBar) setupBar.classList.toggle("hidden", flying);
    if (flyBar) flyBar.classList.toggle("hidden", !flying);
    const cashBtn = document.getElementById("crash-cashout-btn");
    if (cashBtn) cashBtn.disabled = !flying || cashoutInFlight;
    if (launchBtn) {
        launchBtn.textContent = `🚀 ${t("crashLaunchBtn", crashBet)}`;
    }
    if (subEl) {
        if (flightState === "crashed") {
            subEl.textContent = t("crashStatusBoom", finalCrashPoint || currentMult);
        } else if (flightState === "cashed_out") {
            subEl.textContent = t("crashStatusWon", currentMult, finalCrashPoint || currentMult);
        } else if (flightState === "flying") {
            subEl.textContent = t("crashStatusFlying");
        } else {
            subEl.textContent = t("crashStatusIdle");
        }
    }
    updateLiveReadout(true);
    renderCrashHistory();
}
