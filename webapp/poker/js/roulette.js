// Full European Single-Zero (0–36) Roulette with Canvas Wheel Animation & Full Betting Felt (v8)

import { haptic } from "./fx.js?v=14";
import { t } from "./i18n.js?v=14";

const WHEEL_ORDER = [
    0, 32, 15, 19, 4, 21, 2, 25, 17, 34, 6, 27, 13, 36, 11, 30, 8, 23, 10, 5, 24, 16, 33, 1, 20,
    14, 31, 9, 22, 18, 29, 7, 28, 12, 35, 3, 26,
];

const RED_SET = new Set([1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36]);

let deps = {
    getInitData: () => "",
    getChatId: () => null,
    getBalance: () => 0,
    setBalance: () => {},
    showNotice: () => {},
    onSpinComplete: () => {},
};

let selectedChip = 25;
let insideBetMode = "straight"; // straight | split | street | corner
let pendingSplitFirst = null;
let activeBets = []; // [{ key, type, value, label, amount }]
let lastSpinBets = [];
let spinHistory = [];
let isSpinning = false;

// Multiplayer WebSocket & 30s dealer timer state
let rlWs = null;
let rlReconnectTimer = null;
let rlRoomState = null; // { stage, betting_seconds, betting_deadline, players, players_count, ready_count, viewer_is_ready }
let rlDealerTicker = null;
let rlCountdownEndMs = 0;
let rlBettingTotalSec = 30;

// Wheel animation state
let wheelAngle = -Math.PI / 2;
let ballAngle = -Math.PI / 2;
let ballRadiusRatio = 0.88;
let highlightPocketIdx = -1;
let animFrameId = null;

function numColor(n) {
    if (n === 0) return "green";
    return RED_SET.has(n) ? "red" : "black";
}

function areAdjacentOnFelt(a, b) {
    if (a === b) return false;
    const lo = Math.min(a, b);
    const hi = Math.max(a, b);
    if (lo === 0) return hi === 1 || hi === 2 || hi === 3;
    if (hi - lo === 3) return true;
    if (hi - lo === 1 && lo % 3 !== 0) return true;
    return false;
}

function getStreetForNumber(n) {
    if (n === 0) return [0, 1, 2];
    const start = Math.floor((n - 1) / 3) * 3 + 1;
    return [start, start + 1, start + 2];
}

function getCornerForNumber(n) {
    if (n === 0) return [0, 1, 2, 3];
    const row = Math.min(10, Math.floor((n - 1) / 3)); // 0..10 so row+1 <= 11
    const colInRow = (n - 1) % 3; // 0, 1, 2
    const baseCol = colInRow === 2 ? 1 : colInRow; // 0 -> (1,2), 1 or 2 -> (2,3)
    const a = row * 3 + baseCol + 1;
    return [a, a + 1, a + 3, a + 4];
}

export function initRouletteController(injected) {
    deps = { ...deps, ...injected };
    buildNumberGrid();
    drawWheel();
    renderBetUI();
}

export async function loadRouletteHistory() {
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    if (!initData) return;
    const qs = new URLSearchParams({ init_data: initData });
    if (chatId) qs.set("chat_id", String(chatId));
    try {
        const resp = await fetch(`/api/roulette/history?${qs.toString()}`);
        if (!resp.ok) return;
        const data = await resp.json();
        spinHistory = data.history || [];
        renderHistory();
    } catch (_) {}
}

let overlayDismissTimer = null;
let canDismissOverlay = false;

function buildNumberGrid() {
    const grid = document.getElementById("rl-numbers-grid");
    if (!grid) return;

    // 12 rows x 3 columns (1,2,3 ... 34,35,36) — classic European baize with oval badges
    let html = "";
    for (let row = 0; row < 12; row++) {
        for (let col = 1; col <= 3; col++) {
            const num = row * 3 + col;
            const clr = numColor(num);
            html += `<button type="button" class="rl-cell rl-num" data-num="${num}" onclick="rlTapNumber(${num})">
                <span class="rl-num-oval ${clr}">${num}</span>
                <span class="rl-chip-badge hidden" id="rl-chip-straight-${num}"></span>
            </button>`;
        }
    }
    // 3 column 2:1 buttons at the bottom of the 3-column grid
    for (let c = 1; c <= 3; c++) {
        html += `<button type="button" class="rl-cell rl-outside rl-col-btn" data-bet="column:${c}" onclick="rlPlaceOutside('column','${c}','2:1 Col ${c}')">
            <span>2:1</span>
            <span class="rl-chip-badge hidden" id="rl-chip-column-${c}"></span>
        </button>`;
    }
    grid.innerHTML = html;
}

export function dismissRouletteOverlay() {
    if (!canDismissOverlay) return;
    clearTimeout(overlayDismissTimer);
    const overlay = document.getElementById("rl-spin-overlay");
    if (overlay) overlay.classList.add("hidden");
    canDismissOverlay = false;
    drawWheel();
}

export function setRouletteChip(val) {
    selectedChip = Number(val);
    haptic("select");
    document.querySelectorAll(".rl-chip-btn").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.chip) === selectedChip);
    });
}

export function setRouletteBetMode(mode) {
    insideBetMode = mode;
    pendingSplitFirst = null;
    haptic("select");
    document.querySelectorAll(".rl-mode-pill").forEach((b) => {
        b.classList.toggle("active", b.dataset.mode === mode);
    });
    updateSplitHint();
}

function updateSplitHint() {
    const hint = document.getElementById("rl-split-hint");
    if (!hint) return;
    if (insideBetMode === "split" && pendingSplitFirst !== null) {
        hint.textContent = t("rlSplitHint", pendingSplitFirst);
        hint.classList.remove("hidden");
    } else {
        hint.classList.add("hidden");
    }
    document.querySelectorAll(".rl-num").forEach((el) => {
        const n = Number(el.dataset.num);
        el.classList.toggle("split-selected", pendingSplitFirst === n);
        el.classList.toggle(
            "split-neighbor",
            pendingSplitFirst !== null && areAdjacentOnFelt(pendingSplitFirst, n)
        );
    });
}

function totalWagered() {
    return activeBets.reduce((sum, b) => sum + b.amount, 0);
}

function escapeHtml(str) {
    return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

function sendRlWs(payload) {
    if (rlWs && rlWs.readyState === WebSocket.OPEN) {
        rlWs.send(JSON.stringify(payload));
        return true;
    }
    return false;
}

function syncBetsToServer() {
    sendRlWs({
        action: "set_bets",
        bets: activeBets.map((b) => ({
            type: b.type,
            value: b.value,
            amount: b.amount,
        })),
    });
}

export function connectRouletteWs() {
    disconnectRouletteWs();
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    if (!initData || !chatId) return;

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const params = new URLSearchParams({
        chat_id: String(chatId),
        init_data: initData,
    });
    rlWs = new WebSocket(`${protocol}//${window.location.host}/ws/roulette?${params.toString()}`);

    rlWs.onmessage = (event) => {
        try {
            const msg = JSON.parse(event.data);
            if (msg.type === "state") {
                handleRoomState(msg.data);
            } else if (msg.type === "spin") {
                handleMultiplayerSpin(msg.data);
            } else if (msg.type === "notify") {
                deps.showNotice(msg.message, Boolean(msg.success));
            }
        } catch (_) {}
    };

    rlWs.onclose = () => {
        if (!rlWs) return;
        clearTimeout(rlReconnectTimer);
        rlReconnectTimer = setTimeout(() => {
            const view = document.getElementById("view-roulette");
            if (view && !view.classList.contains("hidden")) {
                connectRouletteWs();
            }
        }, 3000);
    };
}

export function disconnectRouletteWs() {
    clearTimeout(rlReconnectTimer);
    if (rlDealerTicker) {
        clearInterval(rlDealerTicker);
        rlDealerTicker = null;
    }
    if (rlWs) {
        rlWs.onclose = null;
        rlWs.close();
        rlWs = null;
    }
}

function handleRoomState(state) {
    rlRoomState = state;
    if (typeof state.wallet_balance === "number" && !isSpinning) {
        deps.setBalance(state.wallet_balance);
    }
    if (Array.isArray(state.history)) {
        spinHistory = state.history;
        renderHistory();
    }

    rlBettingTotalSec = Number(state.betting_seconds || 30);
    if (state.stage === "betting" && state.betting_remaining > 0) {
        rlCountdownEndMs = Date.now() + state.betting_remaining * 1000;
        startDealerTicker();
    } else {
        stopDealerTicker();
    }

    renderDealerBar();
    renderPlayersStrip();
    renderBetUI();
}

function startDealerTicker() {
    if (rlDealerTicker) clearInterval(rlDealerTicker);
    renderDealerBar();
    rlDealerTicker = setInterval(renderDealerBar, 250);
}

function stopDealerTicker() {
    if (rlDealerTicker) {
        clearInterval(rlDealerTicker);
        rlDealerTicker = null;
    }
}

function renderDealerBar() {
    const statusEl = document.getElementById("rl-dealer-status");
    const pillEl = document.getElementById("rl-timer-pill");
    const trackEl = document.getElementById("rl-timer-track");
    const fillEl = document.getElementById("rl-timer-fill");
    if (!statusEl) return;

    const stage = isSpinning ? "spinning" : rlRoomState?.stage || "waiting";

    if (stage === "spinning") {
        statusEl.textContent = t("rlDealerClosed");
        if (pillEl) pillEl.classList.add("hidden");
        if (trackEl) trackEl.classList.add("hidden");
        return;
    }

    if (stage === "betting") {
        const remMs = Math.max(0, rlCountdownEndMs - Date.now());
        const remSec = Math.ceil(remMs / 1000);
        const pct = Math.max(0, Math.min(100, (remMs / (rlBettingTotalSec * 1000)) * 100));
        statusEl.textContent = t("rlDealerBetting", remSec);
        if (pillEl) {
            pillEl.textContent = `${remSec}s`;
            pillEl.classList.remove("hidden");
            pillEl.classList.toggle("urgent", remSec <= 5);
        }
        if (trackEl) trackEl.classList.remove("hidden");
        if (fillEl) {
            fillEl.style.width = `${pct}%`;
            fillEl.classList.toggle("urgent", remSec <= 5);
        }
        return;
    }

    statusEl.textContent = t("rlDealerWaiting");
    if (pillEl) pillEl.classList.add("hidden");
    if (trackEl) trackEl.classList.add("hidden");
}

function renderPlayersStrip() {
    const strip = document.getElementById("rl-players-strip");
    if (!strip) return;
    const players = rlRoomState?.players || [];
    if (players.length === 0) {
        strip.classList.add("hidden");
        return;
    }
    strip.classList.remove("hidden");
    strip.innerHTML = players
        .map((p) => {
            const ready = p.is_ready ? " ✓" : "";
            const betStr = p.total_bet > 0 ? ` · ${p.total_bet} 🪙` : "";
            return `<span class="rl-player-chip ${p.is_ready ? "ready" : ""}">${escapeHtml(p.display_name)}${betStr}${ready}</span>`;
        })
        .join("");
}

function addBet(type, value, label) {
    if (isSpinning) return;
    const balance = deps.getBalance();
    if (totalWagered() + selectedChip > balance) {
        deps.showNotice(t("rlNoFunds"), false);
        return;
    }
    const key = `${type}:${value}`;
    const existing = activeBets.find((b) => b.key === key);
    if (existing) {
        existing.amount += selectedChip;
    } else {
        activeBets.push({ key, type, value, label, amount: selectedChip });
    }
    haptic("impact", "light");
    renderBetUI();
    syncBetsToServer();
}

export function tapRouletteNumber(num) {
    if (isSpinning) return;
    if (insideBetMode === "straight") {
        addBet("straight", String(num), `#${num}`);
        return;
    }
    if (insideBetMode === "split") {
        if (pendingSplitFirst === null) {
            pendingSplitFirst = num;
            haptic("select");
            updateSplitHint();
            return;
        }
        if (areAdjacentOnFelt(pendingSplitFirst, num)) {
            const pair = [pendingSplitFirst, num].sort((a, b) => a - b);
            pendingSplitFirst = null;
            updateSplitHint();
            addBet("split", pair.join(","), `Split ${pair.join("/")}`);
        } else {
            pendingSplitFirst = num;
            haptic("select");
            updateSplitHint();
        }
        return;
    }
    if (insideBetMode === "street") {
        const nums = getStreetForNumber(num);
        addBet("street", nums.join(","), `Street ${nums[0]}-${nums[2]}`);
        return;
    }
    if (insideBetMode === "corner") {
        const nums = getCornerForNumber(num);
        addBet("corner", nums.join(","), `Corner ${nums.join("/")}`);
    }
}

export function placeRouletteOutside(type, value, label) {
    pendingSplitFirst = null;
    updateSplitHint();
    addBet(type, value, label);
}

export function undoRouletteBet() {
    if (isSpinning || !activeBets.length) return;
    activeBets.pop();
    haptic("select");
    renderBetUI();
    syncBetsToServer();
}

export function clearRouletteBets() {
    if (isSpinning) return;
    activeBets = [];
    pendingSplitFirst = null;
    updateSplitHint();
    haptic("select");
    renderBetUI();
    syncBetsToServer();
}

export function rebetRoulette() {
    if (isSpinning || !lastSpinBets.length) return;
    const needed = lastSpinBets.reduce((s, b) => s + b.amount, 0);
    if (needed > deps.getBalance()) {
        deps.showNotice(t("rlNoFunds"), false);
        return;
    }
    activeBets = lastSpinBets.map((b) => ({ ...b }));
    haptic("impact", "light");
    renderBetUI();
    syncBetsToServer();
}

export function doubleRouletteBets() {
    if (isSpinning || !activeBets.length) return;
    const doubled = totalWagered() * 2;
    if (doubled > deps.getBalance()) {
        deps.showNotice(t("rlNoFunds"), false);
        return;
    }
    activeBets.forEach((b) => {
        b.amount *= 2;
    });
    haptic("impact", "medium");
    renderBetUI();
    syncBetsToServer();
}

export function removeRouletteBetByKey(key) {
    if (isSpinning) return;
    activeBets = activeBets.filter((b) => b.key !== key);
    renderBetUI();
    syncBetsToServer();
}

function renderBetUI() {
    // Reset all chip badges on cells
    document.querySelectorAll(".rl-chip-badge").forEach((el) => {
        el.textContent = "";
        el.classList.add("hidden");
    });

    for (const bet of activeBets) {
        const safeId = `rl-chip-${bet.type}-${bet.value}`;
        const badge = document.getElementById(safeId);
        if (badge) {
            badge.textContent = bet.amount >= 1000 ? `${(bet.amount / 1000).toFixed(1)}k` : String(bet.amount);
            badge.classList.remove("hidden");
        }
    }

    // Active bets strip (especially helpful for Split / Street / Corner bets)
    const strip = document.getElementById("rl-active-bets");
    if (strip) {
        if (!activeBets.length) {
            strip.classList.add("hidden");
            strip.innerHTML = "";
        } else {
            strip.classList.remove("hidden");
            strip.innerHTML = activeBets
                .map(
                    (b) =>
                        `<button type="button" class="rl-bet-pill" onclick="rlRemoveBet('${b.key}')">${b.label}: <b>${b.amount}</b> ✕</button>`
                )
                .join("");
        }
    }

    const totalEl = document.getElementById("rl-total-amount");
    if (totalEl) totalEl.textContent = String(totalWagered());

    const spinBtn = document.getElementById("rl-spin-btn");
    if (spinBtn) {
        const playersCount = rlRoomState?.players_count || 1;
        const readyCount = rlRoomState?.ready_count || 0;
        const tableHasBets = (rlRoomState?.total_table_bet || 0) > 0 || activeBets.length > 0;
        if (isSpinning) {
            spinBtn.disabled = true;
            spinBtn.textContent = t("rlSpinning");
        } else if (playersCount >= 2) {
            spinBtn.disabled = !tableHasBets;
            spinBtn.textContent = rlRoomState?.viewer_is_ready
                ? t("rlReadyActiveBtn", readyCount, playersCount)
                : t("rlReadyBtn", readyCount, playersCount);
        } else {
            spinBtn.disabled = activeBets.length === 0;
            spinBtn.textContent = `🎡 ${t("rlSpin")}`;
        }
    }
}

export function renderHistory() {
    const strip = document.getElementById("rl-history");
    if (!strip) return;
    if (!spinHistory.length) {
        strip.innerHTML = `<span class="rl-hist-empty">${t("rlHistoryEmpty")}</span>`;
        return;
    }
    strip.innerHTML = spinHistory
        .slice(0, 14)
        .map((item) => `<span class="rl-hist-pill ${item.color}">${item.number}</span>`)
        .join("");
}

async function handleMultiplayerSpin(result) {
    if (isSpinning) return;
    isSpinning = true;
    stopDealerTicker();
    highlightPocketIdx = -1;

    if (activeBets.length > 0) {
        lastSpinBets = activeBets.map((b) => ({ ...b }));
    }
    const myBet = Number(result.my_bet || 0);
    if (myBet > 0) {
        deps.setBalance(Math.max(0, deps.getBalance() - myBet));
    }

    renderDealerBar();
    renderBetUI();
    haptic("impact", "heavy");

    canDismissOverlay = false;
    clearTimeout(overlayDismissTimer);
    const overlay = document.getElementById("rl-spin-overlay");
    const resultBadge = document.getElementById("rl-result-badge");
    const outcomeEl = document.getElementById("rl-overlay-outcome");
    const tableResEl = document.getElementById("rl-overlay-table-results");
    if (resultBadge) resultBadge.classList.add("hidden");
    if (outcomeEl) outcomeEl.classList.add("hidden");
    if (tableResEl) tableResEl.classList.add("hidden");
    if (overlay) overlay.classList.remove("hidden");

    await animateWheelToNumber(result.winning_number);

    isSpinning = false;
    if (typeof result.balance === "number") {
        deps.setBalance(result.balance);
    }
    spinHistory = result.history || spinHistory;
    renderHistory();
    showResultBadge(result.winning_number, result.color);

    const myPayout = Number(result.my_payout || 0);
    const myNet = Number(result.my_net_delta || 0);
    if (myBet === 0) {
        if (outcomeEl) {
            outcomeEl.textContent = t("rlSpectatorOutcome", result.winning_number);
            outcomeEl.className = "rl-overlay-outcome";
        }
    } else if (myPayout > 0) {
        if (outcomeEl) {
            outcomeEl.textContent = t("rlWinToast", result.winning_number, myPayout, myNet);
            outcomeEl.className = "rl-overlay-outcome win";
        }
        const fxLayer = document.getElementById("rl-fx-layer");
        if (fxLayer) spawnRouletteConfetti(fxLayer);
        haptic("notify", "success");
    } else {
        if (outcomeEl) {
            outcomeEl.textContent = t("rlLoseToast", result.winning_number, myBet);
            outcomeEl.className = "rl-overlay-outcome lose";
        }
        haptic("notify", "warning");
    }

    // Show table-wide player results if multiple players participated
    const tableResults = result.table_results || [];
    if (tableResEl && tableResults.length > 0) {
        tableResEl.innerHTML = tableResults
            .map((r) => {
                const sign = r.net_delta >= 0 ? "+" : "";
                const cls = r.net_delta > 0 ? "pos" : r.net_delta < 0 ? "neg" : "";
                return `<span class="rl-tr-item ${cls}">${escapeHtml(r.display_name)}: ${sign}${r.net_delta} 🪙</span>`;
            })
            .join("");
        tableResEl.classList.remove("hidden");
    }

    activeBets = [];
    renderDealerBar();
    renderBetUI();
    deps.onSpinComplete();

    canDismissOverlay = true;
    overlayDismissTimer = setTimeout(() => {
        dismissRouletteOverlay();
    }, 1900);
}

export async function spinRoulette() {
    if (isSpinning) return;
    const playersCount = rlRoomState?.players_count || 1;

    // Prefer live multiplayer WebSocket when connected
    if (rlWs && rlWs.readyState === WebSocket.OPEN) {
        if (playersCount >= 2) {
            sendRlWs({ action: "toggle_ready" });
            haptic("select");
            return;
        }
        if (!activeBets.length) {
            deps.showNotice(t("rlNoBets"), false);
            return;
        }
        syncBetsToServer();
        sendRlWs({ action: "spin_now" });
        return;
    }

    // REST fallback if WS is momentarily unavailable
    if (!activeBets.length) {
        deps.showNotice(t("rlNoBets"), false);
        return;
    }

    const total = totalWagered();
    if (total > deps.getBalance()) {
        deps.showNotice(t("rlNoFunds"), false);
        return;
    }

    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    const payloadBets = activeBets.map((b) => ({
        type: b.type,
        value: b.value,
        amount: b.amount,
    }));

    try {
        const resp = await fetch("/api/roulette/spin", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": initData,
            },
            body: JSON.stringify({ chat_id: chatId, bets: payloadBets }),
        });
        const result = await resp.json();
        if (!resp.ok) {
            deps.showNotice(result.error || t("error"), false);
            return;
        }
        await handleMultiplayerSpin({
            ...result,
            my_bet: result.total_bet,
            my_payout: result.total_payout,
            my_net_delta: result.net_delta,
            table_results: [],
        });
    } catch (_) {
        deps.showNotice(t("error"), false);
    }
}

function showResultBadge(num, color) {
    const badge = document.getElementById("rl-result-badge");
    if (!badge) return;
    const label = color === "green" ? t("rlZero") : color === "red" ? t("rlRed") : t("rlBlack");
    badge.className = `rl-result-badge ${color}`;
    badge.innerHTML = `<span class="rl-res-num">${num}</span><span class="rl-res-lbl">${label}</span>`;
}

function spawnRouletteConfetti(layer) {
    const colors = ["#e2b857", "#22c55e", "#f59e0b", "#fcfbf7", "#e11d48"];
    for (let i = 0; i < 24; i++) {
        const piece = document.createElement("div");
        piece.className = "confetti-piece";
        const angle = (Math.PI * 2 * i) / 24 + (Math.random() - 0.5) * 0.25;
        const dist = 45 + Math.random() * 85;
        piece.style.setProperty("--cx", `${Math.cos(angle) * dist}px`);
        piece.style.setProperty("--cy", `${Math.sin(angle) * dist - 12}px`);
        piece.style.setProperty("--cr", `${(Math.random() - 0.5) * 600}deg`);
        piece.style.background = colors[i % colors.length];
        piece.style.left = "50%";
        piece.style.top = "50%";
        layer.appendChild(piece);
        setTimeout(() => piece.remove(), 1100);
    }
}

function animateWheelToNumber(targetNumber) {
    return new Promise((resolve) => {
        if (animFrameId) cancelAnimationFrame(animFrameId);

        const pocketIdx = WHEEL_ORDER.indexOf(targetNumber);
        const sliceAngle = (Math.PI * 2) / WHEEL_ORDER.length;

        const startWheel = wheelAngle;
        const startBall = ballAngle;
        const wheelSpins = 4 + Math.random() * 1.4;
        const endWheel = startWheel + wheelSpins * Math.PI * 2;

        // Exact pocket center angle at end of spin
        const targetPocketWorldAngle = endWheel + (pocketIdx + 0.5) * sliceAngle;

        // Ball spins counter-clockwise ~7 full turns and lands precisely in targetPocketWorldAngle
        const rawDelta = targetPocketWorldAngle - startBall;
        const normalizedDelta = ((rawDelta % (Math.PI * 2)) - Math.PI * 2) % (Math.PI * 2);
        const ballSpins = 6;
        const endBall = startBall + normalizedDelta - ballSpins * Math.PI * 2;

        const duration = 4300;
        const t0 = performance.now();

        const step = (now) => {
            const p = Math.min(1, (now - t0) / duration);
            // Smooth quartic ease-out for wheel & cubic for ball
            const easeWheel = 1 - Math.pow(1 - p, 3.4);
            const easeBall = 1 - Math.pow(1 - p, 3.0);

            wheelAngle = startWheel + (endWheel - startWheel) * easeWheel;
            ballAngle = startBall + (endBall - startBall) * easeBall;

            // Ball stays on outer wood track until p = 0.62, then spirals into pocket (0.64) with tiny bounce
            if (p < 0.62) {
                ballRadiusRatio = 0.87;
            } else if (p < 0.88) {
                const dropP = (p - 0.62) / 0.26;
                const easeDrop = dropP * dropP * (3 - 2 * dropP);
                ballRadiusRatio = 0.87 - easeDrop * 0.22;
            } else {
                const bounceP = (p - 0.88) / 0.12;
                const bounce = Math.sin(bounceP * Math.PI * 2) * (1 - bounceP) * 0.035;
                ballRadiusRatio = 0.65 + bounce;
            }

            if (p >= 0.92) {
                highlightPocketIdx = pocketIdx;
            }

            drawWheel();

            if (p < 1) {
                animFrameId = requestAnimationFrame(step);
            } else {
                highlightPocketIdx = pocketIdx;
                ballRadiusRatio = 0.65;
                drawWheel();
                resolve();
            }
        };

        animFrameId = requestAnimationFrame(step);
    });
}

export function drawWheel() {
    const bigCanvas = document.getElementById("rl-wheel-canvas");
    const miniCanvas = document.getElementById("rl-mini-wheel-canvas");
    if (bigCanvas && bigCanvas.offsetParent !== null) {
        renderWheelOnCanvas(bigCanvas, true);
    }
    if (miniCanvas && miniCanvas.offsetParent !== null) {
        renderWheelOnCanvas(miniCanvas, false);
    }
}

function renderWheelOnCanvas(canvas, showNumbers) {
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cssSize = canvas.clientWidth || (showNumbers ? 290 : 84);
    if (canvas.width !== Math.round(cssSize * dpr)) {
        canvas.width = Math.round(cssSize * dpr);
        canvas.height = Math.round(cssSize * dpr);
    }

    ctx.save();
    ctx.scale(dpr, dpr);
    const cx = cssSize / 2;
    const cy = cssSize / 2;
    const R = cssSize / 2 - 4;
    ctx.clearRect(0, 0, cssSize, cssSize);

    // 1. Outer mahogany wooden rim
    const rimGrad = ctx.createRadialGradient(cx, cy, R * 0.72, cx, cy, R);
    rimGrad.addColorStop(0, "#4a2e1b");
    rimGrad.addColorStop(0.65, "#2b190f");
    rimGrad.addColorStop(1, "#1a0f08");
    ctx.beginPath();
    ctx.arc(cx, cy, R, 0, Math.PI * 2);
    ctx.fillStyle = rimGrad;
    ctx.fill();
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = "#d9a441";
    ctx.stroke();

    // Brass deflectors (8 diamond studs on ball track)
    for (let i = 0; i < 8; i++) {
        const a = (i * Math.PI) / 4;
        const dx = cx + Math.cos(a) * (R * 0.89);
        const dy = cy + Math.sin(a) * (R * 0.89);
        ctx.beginPath();
        ctx.arc(dx, dy, 2.3, 0, Math.PI * 2);
        ctx.fillStyle = "#e2b857";
        ctx.fill();
    }

    // 2. Rotating wheel pockets
    const outerPocketR = R * 0.81;
    const innerPocketR = R * 0.56;
    const sliceAngle = (Math.PI * 2) / WHEEL_ORDER.length;

    for (let i = 0; i < WHEEL_ORDER.length; i++) {
        const num = WHEEL_ORDER[i];
        const a0 = wheelAngle + i * sliceAngle;
        const a1 = a0 + sliceAngle;
        const clr = numColor(num);

        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(a0) * innerPocketR, cy + Math.sin(a0) * innerPocketR);
        ctx.arc(cx, cy, outerPocketR, a0, a1);
        ctx.arc(cx, cy, innerPocketR, a1, a0, true);
        ctx.closePath();

        if (i === highlightPocketIdx) {
            ctx.fillStyle = clr === "green" ? "#16a34a" : clr === "red" ? "#ef4444" : "#374151";
        } else {
            ctx.fillStyle = clr === "green" ? "#0f7a44" : clr === "red" ? "#b91c2c" : "#151921";
        }
        ctx.fill();

        // Gold fret divider
        ctx.lineWidth = i === highlightPocketIdx ? 1.8 : 0.85;
        ctx.strokeStyle = i === highlightPocketIdx ? "#fde047" : "rgba(226, 184, 87, 0.72)";
        ctx.stroke();

        // Pocket number (rendered on full-size spotlight wheel)
        if (showNumbers) {
            const midA = a0 + sliceAngle / 2;
            const textR = (outerPocketR + innerPocketR) / 2 + 2;
            ctx.save();
            ctx.translate(cx + Math.cos(midA) * textR, cy + Math.sin(midA) * textR);
            ctx.rotate(midA + Math.PI / 2);
            ctx.fillStyle = i === highlightPocketIdx ? "#fef08a" : "#f8fafc";
            ctx.font = `700 ${Math.max(8, Math.round(R * 0.088))}px -apple-system, sans-serif`;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(String(num), 0, 0);
            ctx.restore();
        }
    }

    // 3. Inner emerald cone & rotating brass turret
    const coneGrad = ctx.createRadialGradient(cx, cy, 4, cx, cy, innerPocketR);
    coneGrad.addColorStop(0, "#1c6b46");
    coneGrad.addColorStop(1, "#092c1c");
    ctx.beginPath();
    ctx.arc(cx, cy, innerPocketR, 0, Math.PI * 2);
    ctx.fillStyle = coneGrad;
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#e2b857";
    ctx.stroke();

    // 4 brass turret spokes rotating with wheel
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(wheelAngle);
    for (let s = 0; s < 4; s++) {
        const sa = (s * Math.PI) / 2;
        ctx.beginPath();
        ctx.moveTo(0, 0);
        ctx.lineTo(Math.cos(sa) * (innerPocketR * 0.62), Math.sin(sa) * (innerPocketR * 0.62));
        ctx.lineWidth = 3;
        ctx.strokeStyle = "#e2b857";
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(
            Math.cos(sa) * (innerPocketR * 0.62),
            Math.sin(sa) * (innerPocketR * 0.62),
            3.5,
            0,
            Math.PI * 2
        );
        ctx.fillStyle = "#fde68a";
        ctx.fill();
    }
    ctx.restore();

    // Center brass cap
    const capGrad = ctx.createRadialGradient(cx - 3, cy - 3, 2, cx, cy, innerPocketR * 0.28);
    capGrad.addColorStop(0, "#fef3c7");
    capGrad.addColorStop(0.6, "#d9a441");
    capGrad.addColorStop(1, "#7c5818");
    ctx.beginPath();
    ctx.arc(cx, cy, innerPocketR * 0.26, 0, Math.PI * 2);
    ctx.fillStyle = capGrad;
    ctx.fill();

    // 4. Ivory roulette ball
    const bx = cx + Math.cos(ballAngle) * (R * ballRadiusRatio);
    const by = cy + Math.sin(ballAngle) * (R * ballRadiusRatio);
    const ballR = Math.max(4.5, R * 0.048);

    ctx.beginPath();
    ctx.arc(bx + 1.5, by + 2, ballR, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(0,0,0,0.45)";
    ctx.fill();

    const ballGrad = ctx.createRadialGradient(bx - 1.5, by - 1.5, 1, bx, by, ballR);
    ballGrad.addColorStop(0, "#ffffff");
    ballGrad.addColorStop(0.65, "#f1f5f9");
    ballGrad.addColorStop(1, "#94a3b8");
    ctx.beginPath();
    ctx.arc(bx, by, ballR, 0, Math.PI * 2);
    ctx.fillStyle = ballGrad;
    ctx.fill();

    ctx.restore();
}

export function rerenderRouletteTranslations() {
    renderDealerBar();
    renderPlayersStrip();
    renderBetUI();
    renderHistory();
    updateSplitHint();
}
