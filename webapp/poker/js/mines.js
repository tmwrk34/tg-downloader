// Mines (5x5 Grid) Mini-App Client Module (v11)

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

let minesBet = 50;
let minesCount = 3;
let minesSession = null;
let minesBusy = false;

export function initMinesController(injected) {
    deps = { ...deps, ...injected };
    buildMinesGrid();
    renderMinesUI();
}

function buildMinesGrid() {
    const grid = document.getElementById("mines-grid");
    if (!grid) return;
    let html = "";
    for (let i = 0; i < 25; i++) {
        html += `<button type="button" class="mine-tile" id="mine-tile-${i}" onclick="minesTapTile(${i})">
            <span class="mine-tile-icon"></span>
        </button>`;
    }
    grid.innerHTML = html;
}

export async function loadMinesState() {
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    if (!initData) return;
    const qs = new URLSearchParams({ init_data: initData });
    if (chatId) qs.set("chat_id", String(chatId));
    try {
        const resp = await fetch(`/api/mines/state?${qs.toString()}`);
        if (!resp.ok) return;
        const data = await resp.json();
        if (typeof data.balance === "number") deps.setBalance(data.balance);
        minesSession = data.session || null;
        renderMinesUI();
    } catch (_) {}
}

export function setMinesBet(val) {
    if (minesSession && !minesSession.finished) return;
    minesBet = Number(val);
    haptic("select");
    document.querySelectorAll(".mines-chip-btn").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.bet) === minesBet);
    });
    renderMinesUI();
}

export function setMinesCount(val) {
    if (minesSession && !minesSession.finished) return;
    minesCount = Number(val);
    haptic("select");
    document.querySelectorAll(".mines-cnt-btn").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.mines) === minesCount);
    });
    renderMinesUI();
}

export async function startMinesGame() {
    if (minesBusy) return;
    if (minesBet > deps.getBalance()) {
        deps.showNotice(t("rlNoFunds"), false);
        return;
    }
    minesBusy = true;
    renderMinesUI();
    haptic("impact", "medium");

    try {
        const resp = await fetch("/api/mines/start", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({
                chat_id: deps.getChatId(),
                bet: minesBet,
                mines_count: minesCount,
            }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            deps.showNotice(data.error || t("error"), false);
            return;
        }
        minesSession = data;
        if (typeof data.balance === "number") deps.setBalance(data.balance);
    } catch (_) {
        deps.showNotice(t("error"), false);
    } finally {
        minesBusy = false;
        renderMinesUI();
    }
}

export async function tapMinesTile(idx) {
    if (minesBusy || !minesSession || minesSession.finished) return;
    if (minesSession.revealed.includes(idx)) return;

    minesBusy = true;
    try {
        const resp = await fetch("/api/mines/reveal", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({ tile: idx }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            deps.showNotice(data.error || t("error"), false);
            return;
        }
        minesSession = data;
        if (typeof data.balance === "number") deps.setBalance(data.balance);

        if (data.status === "exploded") {
            haptic("notify", "error");
            deps.showNotice(t("minesBoom", data.bet), false);
            deps.onRoundComplete();
        } else if (data.status === "cleared") {
            haptic("notify", "success");
            deps.showNotice(t("minesWin", data.payout, data.multiplier), true);
            deps.onRoundComplete();
        } else {
            haptic("impact", "light");
        }
    } catch (_) {
        deps.showNotice(t("error"), false);
    } finally {
        minesBusy = false;
        renderMinesUI();
    }
}

export async function cashoutMines() {
    if (minesBusy || !minesSession || minesSession.finished || !minesSession.revealed.length) {
        return;
    }
    minesBusy = true;
    renderMinesUI();
    haptic("notify", "success");

    try {
        const resp = await fetch("/api/mines/cashout", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({}),
        });
        const data = await resp.json();
        if (!resp.ok) {
            deps.showNotice(data.error || t("error"), false);
            return;
        }
        minesSession = data;
        if (typeof data.balance === "number") deps.setBalance(data.balance);
        deps.showNotice(t("minesWin", data.payout, data.multiplier), true);
        deps.onRoundComplete();
    } catch (_) {
        deps.showNotice(t("error"), false);
    } finally {
        minesBusy = false;
        renderMinesUI();
    }
}

export function renderMinesUI() {
    const multEl = document.getElementById("mines-mult-cur");
    const nextEl = document.getElementById("mines-mult-next");
    const setupBar = document.getElementById("mines-setup-controls");
    const playBar = document.getElementById("mines-play-controls");
    const startBtn = document.getElementById("mines-start-btn");
    const cashoutBtn = document.getElementById("mines-cashout-btn");

    const playing = Boolean(minesSession && !minesSession.finished);
    const revealedSet = new Set(minesSession?.revealed || []);
    const minesSet = new Set(minesSession?.mines || []);
    const hitMine = minesSession?.hit_mine;

    for (let i = 0; i < 25; i++) {
        const el = document.getElementById(`mine-tile-${i}`);
        if (!el) continue;
        const icon = el.querySelector(".mine-tile-icon");
        el.className = "mine-tile";

        if (hitMine === i) {
            el.classList.add("exploded");
            if (icon) icon.textContent = "💥";
        } else if (revealedSet.has(i)) {
            el.classList.add("safe");
            if (icon) icon.textContent = "💎";
        } else if (minesSession?.finished && minesSet.has(i)) {
            el.classList.add("mine-revealed");
            if (icon) icon.textContent = "💣";
        } else if (minesSession?.finished) {
            el.classList.add("dim-safe");
            if (icon) icon.textContent = "💎";
        } else {
            if (icon) icon.textContent = "";
        }
        el.disabled = !playing || revealedSet.has(i) || minesBusy;
    }

    if (multEl) {
        multEl.textContent = minesSession ? `${minesSession.multiplier.toFixed(2)}×` : "1.00×";
    }
    if (nextEl) {
        nextEl.textContent = minesSession
            ? `${minesSession.next_multiplier.toFixed(2)}×`
            : "—";
    }

    if (playing) {
        if (setupBar) setupBar.classList.add("hidden");
        if (playBar) playBar.classList.remove("hidden");
        if (cashoutBtn) {
            const canCash = minesSession.revealed.length > 0 && !minesBusy;
            cashoutBtn.disabled = !canCash;
            cashoutBtn.textContent = canCash
                ? t("minesCashout", minesSession.cashout_amount, minesSession.multiplier)
                : t("minesPickTile");
        }
    } else {
        if (setupBar) setupBar.classList.remove("hidden");
        if (playBar) playBar.classList.add("hidden");
        if (startBtn) {
            startBtn.disabled = minesBusy;
            startBtn.textContent = `💣 ${t("minesStart", minesBet, minesCount)}`;
        }
    }
}
