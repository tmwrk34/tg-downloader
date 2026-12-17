// Blackjack (21) Mini-App Client Module (v11)

import { haptic } from "./fx.js?v=11";
import { t } from "./i18n.js?v=11";

let deps = {
    getInitData: () => "",
    getChatId: () => null,
    getBalance: () => 0,
    setBalance: () => {},
    showNotice: () => {},
    onRoundComplete: () => {},
};

let bjBet = 50;
let bjSession = null;
let bjBusy = false;

function parseCard(cardStr) {
    const s = String(cardStr || "").trim();
    if (s === "??") return { hidden: true };
    const suits = ["♠", "♥", "♦", "♣"];
    for (const suit of suits) {
        if (s.includes(suit)) {
            return {
                hidden: false,
                rank: s.replace(suit, "").trim(),
                suit,
                red: suit === "♥" || suit === "♦",
            };
        }
    }
    return { hidden: false, rank: s, suit: "", red: false };
}

function renderCardHtml(cardStr, idx) {
    const c = parseCard(cardStr);
    if (c.hidden) {
        return `<div class="playing-card card-back bj-card-in" style="animation-delay:${idx * 70}ms"></div>`;
    }
    return `
        <div class="playing-card ${c.red ? "red" : "black"} bj-card-in" style="animation-delay:${idx * 70}ms">
            <div class="card-corner">
                <span class="card-rank">${c.rank}</span>
                <span class="card-suit-sm">${c.suit}</span>
            </div>
            <span class="card-suit-lg">${c.suit}</span>
        </div>
    `;
}

export function initBlackjackController(injected) {
    deps = { ...deps, ...injected };
    renderBlackjackUI();
}

export async function loadBlackjackState() {
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    if (!initData) return;
    const qs = new URLSearchParams({ init_data: initData });
    if (chatId) qs.set("chat_id", String(chatId));
    try {
        const resp = await fetch(`/api/blackjack/state?${qs.toString()}`);
        if (!resp.ok) return;
        const data = await resp.json();
        if (typeof data.balance === "number") deps.setBalance(data.balance);
        bjSession = data.session || null;
        renderBlackjackUI();
    } catch (_) {}
}

export function setBlackjackBet(val) {
    if (bjSession && !bjSession.finished) return;
    bjBet = Number(val);
    haptic("select");
    document.querySelectorAll(".bj-chip-btn").forEach((btn) => {
        btn.classList.toggle("active", Number(btn.dataset.bet) === bjBet);
    });
    renderBlackjackUI();
}

export async function startBlackjackHand() {
    if (bjBusy) return;
    if (bjBet > deps.getBalance()) {
        deps.showNotice(t("rlNoFunds"), false);
        return;
    }
    bjBusy = true;
    renderBlackjackUI();
    haptic("impact", "medium");

    try {
        const resp = await fetch("/api/blackjack/start", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({ chat_id: deps.getChatId(), bet: bjBet }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            deps.showNotice(data.error || t("error"), false);
            return;
        }
        bjSession = data;
        if (typeof data.balance === "number") deps.setBalance(data.balance);
        if (data.finished) handleFinishedFeedback(data);
    } catch (_) {
        deps.showNotice(t("error"), false);
    } finally {
        bjBusy = false;
        renderBlackjackUI();
    }
}

export async function sendBlackjackAction(action) {
    if (bjBusy || !bjSession || bjSession.finished) return;
    bjBusy = true;
    renderBlackjackUI();
    haptic("impact", action === "double" ? "heavy" : "light");

    try {
        const resp = await fetch("/api/blackjack/action", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({ action }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            deps.showNotice(data.error || t("error"), false);
            return;
        }
        bjSession = data;
        if (typeof data.balance === "number") deps.setBalance(data.balance);
        if (data.finished) handleFinishedFeedback(data);
    } catch (_) {
        deps.showNotice(t("error"), false);
    } finally {
        bjBusy = false;
        renderBlackjackUI();
    }
}

function handleFinishedFeedback(data) {
    deps.onRoundComplete();
    if (data.status === "blackjack") {
        haptic("notify", "success");
    } else if (data.status === "win") {
        haptic("notify", "success");
    } else if (data.status === "push") {
        haptic("notify", "warning");
    } else {
        haptic("notify", "error");
    }
}

export function renderBlackjackUI() {
    const dealerCardsEl = document.getElementById("bj-dealer-cards");
    const playerCardsEl = document.getElementById("bj-player-cards");
    const dealerScoreEl = document.getElementById("bj-dealer-score");
    const playerScoreEl = document.getElementById("bj-player-score");
    const bannerEl = document.getElementById("bj-result-banner");
    const playBar = document.getElementById("bj-play-actions");
    const betBar = document.getElementById("bj-bet-controls");
    const dealBtn = document.getElementById("bj-deal-btn");
    const doubleBtn = document.getElementById("bj-btn-double");

    if (!dealerCardsEl || !playerCardsEl) return;

    if (!bjSession) {
        dealerCardsEl.innerHTML = `<div class="card-slot empty"></div><div class="card-slot empty"></div>`;
        playerCardsEl.innerHTML = `<div class="card-slot empty"></div><div class="card-slot empty"></div>`;
        if (dealerScoreEl) dealerScoreEl.textContent = "—";
        if (playerScoreEl) playerScoreEl.textContent = "—";
        if (bannerEl) bannerEl.classList.add("hidden");
        if (playBar) playBar.classList.add("hidden");
        if (betBar) betBar.classList.remove("hidden");
        if (dealBtn) {
            dealBtn.disabled = bjBusy;
            dealBtn.textContent = `🃏 ${t("bjDeal", bjBet)}`;
        }
        return;
    }

    dealerCardsEl.innerHTML = bjSession.dealer_cards.map((c, i) => renderCardHtml(c, i)).join("");
    playerCardsEl.innerHTML = bjSession.player_cards.map((c, i) => renderCardHtml(c, i)).join("");

    if (dealerScoreEl) {
        dealerScoreEl.textContent = bjSession.finished
            ? String(bjSession.dealer_total)
            : `${bjSession.dealer_total}+?`;
    }
    if (playerScoreEl) {
        playerScoreEl.textContent = String(bjSession.player_total);
    }

    if (bjSession.finished) {
        if (playBar) playBar.classList.add("hidden");
        if (betBar) betBar.classList.remove("hidden");
        if (dealBtn) {
            dealBtn.disabled = bjBusy;
            dealBtn.textContent = `🃏 ${t("bjDeal", bjBet)}`;
        }
        if (bannerEl) {
            const st = bjSession.status;
            const cls =
                st === "blackjack" || st === "win"
                    ? "win"
                    : st === "push"
                      ? "push"
                      : "lose";
            const msgMap = {
                blackjack: t("bjResBlackjack", bjSession.payout),
                win: t("bjResWin", bjSession.payout),
                push: t("bjResPush", bjSession.bet),
                bust: t("bjResBust", bjSession.bet),
                lose: t("bjResLose", bjSession.bet),
            };
            bannerEl.textContent = msgMap[st] || st;
            bannerEl.className = `bj-result-banner ${cls}`;
        }
    } else {
        if (bannerEl) bannerEl.classList.add("hidden");
        if (playBar) playBar.classList.remove("hidden");
        if (betBar) betBar.classList.add("hidden");
        if (doubleBtn) {
            doubleBtn.disabled = bjBusy || !bjSession.can_double || bjSession.bet > deps.getBalance();
        }
    }
}
