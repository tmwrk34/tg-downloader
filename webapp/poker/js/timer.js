// Live per-seat turn countdown timer for Poker Mini App (v7)

import { haptic } from "./fx.js?v=7";

let turnTimerInterval = null;
let activeTurnDeadlineMs = null;
let activeTurnTotalSec = 45;
let activeTurnSeatIdx = null;
let warnedLowTime = false;
let isMyTurnProvider = () => false;

export function stopTurnTimerLoop() {
    if (turnTimerInterval) {
        clearInterval(turnTimerInterval);
        turnTimerInterval = null;
    }
    activeTurnDeadlineMs = null;
    activeTurnSeatIdx = null;
    warnedLowTime = false;
}

function updateTurnTimerUI() {
    if (activeTurnSeatIdx === null || activeTurnDeadlineMs === null) return;
    const fill = document.getElementById(`seat-timer-fill-${activeTurnSeatIdx}`);
    const txt = document.getElementById(`seat-timer-text-${activeTurnSeatIdx}`);
    if (!fill || !txt) return;

    const remMs = Math.max(0, activeTurnDeadlineMs - Date.now());
    const remSec = Math.ceil(remMs / 1000);
    const pct = Math.max(0, Math.min(100, (remMs / (activeTurnTotalSec * 1000)) * 100));

    fill.style.width = `${pct.toFixed(1)}%`;
    txt.textContent = `${remSec}s`;

    const isDanger = remSec <= 8;
    const isWarn = !isDanger && remSec <= 15;
    fill.classList.toggle("warn", isWarn);
    fill.classList.toggle("danger", isDanger);
    txt.classList.toggle("danger", isDanger);

    if (!warnedLowTime && remSec <= 5 && remSec > 0 && isMyTurnProvider()) {
        warnedLowTime = true;
        haptic("notify", "warning");
    }
}

export function syncTurnTimer(data, checkIsMyTurn) {
    if (typeof checkIsMyTurn === "function") {
        isMyTurnProvider = checkIsMyTurn;
    }
    const seatIdx = data.current_turn_seat;
    const secLeft = data.turn_seconds_left;
    const totalSec = data.turn_timeout_seconds || 45;

    if (seatIdx === null || seatIdx === undefined || secLeft === null || secLeft === undefined) {
        stopTurnTimerLoop();
        return;
    }

    const seatChanged = seatIdx !== activeTurnSeatIdx;
    activeTurnSeatIdx = seatIdx;
    activeTurnTotalSec = totalSec;
    activeTurnDeadlineMs = Date.now() + Math.max(0, secLeft) * 1000;
    if (seatChanged) {
        warnedLowTime = false;
    }

    updateTurnTimerUI();
    if (!turnTimerInterval) {
        turnTimerInterval = setInterval(updateTurnTimerUI, 200);
    }
}
