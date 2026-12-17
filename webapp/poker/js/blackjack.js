// Blackjack (21) Mini-App Client Module (v12 • AAA 3D Flip, Shoe Deal, Flying Chips & Suspense Reveal)

import { haptic } from "./fx.js?v=13";
import { t } from "./i18n.js?v=13";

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

function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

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

function computePartialTotal(cards) {
    let total = 0;
    let aces = 0;
    for (const raw of cards) {
        const c = parseCard(raw);
        if (c.hidden) continue;
        if (c.rank === "J" || c.rank === "Q" || c.rank === "K") total += 10;
        else if (c.rank === "A") {
            total += 11;
            aces += 1;
        } else {
            total += Number(c.rank) || 0;
        }
    }
    while (total > 21 && aces > 0) {
        total -= 10;
        aces -= 1;
    }
    return total;
}

function createFrontFaceHtml(c) {
    return `
        <div class="playing-card ${c.red ? "red" : "black"} bj-face-front">
            <div class="card-corner">
                <span class="card-rank">${c.rank}</span>
                <span class="card-suit-sm">${c.suit}</span>
            </div>
            <span class="card-suit-lg">${c.suit}</span>
            <div class="bj-card-shine"></div>
        </div>
    `;
}

function create3DCardEl(cardStr, { faceDown = false, fromShoe = true } = {}) {
    const wrap = document.createElement("div");
    wrap.className = `bj-card-3d ${faceDown ? "is-flipped" : ""} ${fromShoe ? "bj-from-shoe" : ""}`;
    const c = parseCard(cardStr);
    const frontHtml = c.hidden
        ? `<div class="playing-card black bj-face-front"></div>`
        : createFrontFaceHtml(c);
    wrap.innerHTML = `
        <div class="bj-card-inner">
            ${frontHtml}
            <div class="playing-card card-back bj-face-back"></div>
        </div>
    `;
    return wrap;
}

function pulseScorePill(el, value, { isBust = false, is21 = false } = {}) {
    if (!el) return;
    el.textContent = String(value);
    el.classList.remove("score-pop", "is-21", "is-bust");
    void el.offsetWidth;
    el.classList.add("score-pop");
    if (isBust) el.classList.add("is-bust");
    else if (is21) el.classList.add("is-21");
}

function animateChipToPot(amount, isDouble = false) {
    const fxLayer = document.getElementById("bj-fx-layer");
    const potChip = document.getElementById("bj-bet-chip");
    if (fxLayer) {
        const chip = document.createElement("div");
        chip.className = "bj-fly-chip";
        chip.textContent = `${amount}`;
        fxLayer.appendChild(chip);
        setTimeout(() => chip.remove(), 520);
    }
    if (potChip) {
        potChip.textContent = `${isDouble ? amount * 2 : amount} 🪙`;
        potChip.classList.remove("hidden", "chip-land");
        void potChip.offsetWidth;
        potChip.classList.add("chip-land");
    }
}

function spawnBlackjackConfetti(isNatural) {
    const fxLayer = document.getElementById("bj-fx-layer");
    if (!fxLayer) return;
    const count = isNatural ? 34 : 22;
    const colors = ["#fde047", "#e2b857", "#22c55e", "#fcfbf7", "#f59e0b"];
    for (let i = 0; i < count; i++) {
        const p = document.createElement("div");
        p.className = "confetti-piece";
        const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.25;
        const dist = 50 + Math.random() * 115;
        p.style.setProperty("--cx", `${Math.cos(angle) * dist}px`);
        p.style.setProperty("--cy", `${Math.sin(angle) * dist - 18}px`);
        p.style.setProperty("--cr", `${(Math.random() - 0.5) * 720}deg`);
        p.style.background = colors[i % colors.length];
        p.style.left = "50%";
        p.style.top = "52%";
        fxLayer.appendChild(p);
        setTimeout(() => p.remove(), 1200);
    }
}

function spawnFloatingPayout(text, isWin) {
    const fxLayer = document.getElementById("bj-fx-layer");
    if (!fxLayer) return;
    const el = document.createElement("div");
    el.className = `bj-float-payout ${isWin ? "win" : "lose"}`;
    el.textContent = text;
    fxLayer.appendChild(el);
    setTimeout(() => el.remove(), 1450);
}

function pulseFeltEffect(kind) {
    const felt = document.getElementById("bj-felt");
    if (!felt) return;
    felt.classList.remove("felt-win-glow", "felt-lose-shake");
    void felt.offsetWidth;
    if (kind === "win") felt.classList.add("felt-win-glow");
    else if (kind === "lose") felt.classList.add("felt-lose-shake");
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
    const bannerEl = document.getElementById("bj-result-banner");
    if (bannerEl) bannerEl.classList.add("hidden");
    const betBar = document.getElementById("bj-bet-controls");
    if (betBar) betBar.classList.add("hidden");
    animateChipToPot(bjBet, false);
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
            bjBusy = false;
            renderBlackjackUI();
            return;
        }

        bjSession = data;
        // Visually deduct bet immediately before animating deal
        if (!data.finished && typeof data.balance === "number") {
            deps.setBalance(data.balance);
        } else {
            deps.setBalance(Math.max(0, deps.getBalance() - bjBet));
        }

        await animateInitialDeal(data);

        if (data.finished) {
            // Flip dealer hole card for natural Blackjack / dealer Blackjack
            await animateDealerReveal(data, 2);
            if (typeof data.balance === "number") deps.setBalance(data.balance);
            finishRoundPresentation(data);
        }
    } catch (_) {
        deps.showNotice(t("error"), false);
    } finally {
        bjBusy = false;
        syncControlsOnly();
    }
}

async function animateInitialDeal(data) {
    const dealerEl = document.getElementById("bj-dealer-cards");
    const playerEl = document.getElementById("bj-player-cards");
    const dealerScoreEl = document.getElementById("bj-dealer-score");
    const playerScoreEl = document.getElementById("bj-player-score");
    if (!dealerEl || !playerEl) return;

    dealerEl.innerHTML = "";
    playerEl.innerHTML = "";
    if (dealerScoreEl) dealerScoreEl.textContent = "—";
    if (playerScoreEl) playerScoreEl.textContent = "—";

    const pCards = data.player_cards || [];
    const dCards = data.dealer_cards || [];

    // Authentic alternating casino deal: P1 -> D1 -> P2 -> D2 (face-down)
    if (pCards[0]) {
        playerEl.appendChild(create3DCardEl(pCards[0], { fromShoe: true }));
        haptic("impact", "light");
        pulseScorePill(playerScoreEl, computePartialTotal([pCards[0]]));
        await sleep(230);
    }
    if (dCards[0]) {
        dealerEl.appendChild(create3DCardEl(dCards[0], { fromShoe: true }));
        haptic("impact", "light");
        pulseScorePill(dealerScoreEl, `${computePartialTotal([dCards[0]])}`);
        await sleep(230);
    }
    if (pCards[1]) {
        playerEl.appendChild(create3DCardEl(pCards[1], { fromShoe: true }));
        haptic("impact", "light");
        const pt = computePartialTotal(pCards.slice(0, 2));
        pulseScorePill(playerScoreEl, pt, { is21: pt === 21 });
        await sleep(230);
    }
    if (dCards[1]) {
        // Always deal 2nd dealer card face-down initially so it can 3D-flip on reveal!
        const hole = create3DCardEl(dCards[1], { faceDown: true, fromShoe: true });
        hole.id = "bj-dealer-hole";
        dealerEl.appendChild(hole);
        haptic("impact", "light");
        pulseScorePill(dealerScoreEl, `${computePartialTotal([dCards[0]])}+?`);
        await sleep(240);
    }
}

async function animateDealerReveal(data, prevDealerShownCount) {
    const dealerEl = document.getElementById("bj-dealer-cards");
    const dealerScoreEl = document.getElementById("bj-dealer-score");
    if (!dealerEl) return;

    const dCards = data.dealer_cards || [];
    const hole = document.getElementById("bj-dealer-hole");

    // 1. Replace hole card front face with actual revealed 2nd card and flip in 3D!
    if (hole && dCards[1]) {
        const c = parseCard(dCards[1]);
        const front = hole.querySelector(".bj-face-front");
        if (front && !c.hidden) {
            front.outerHTML = createFrontFaceHtml(c);
        }
        await sleep(60);
        hole.classList.remove("is-flipped");
        haptic("impact", "medium");
        const t2 = computePartialTotal(dCards.slice(0, 2));
        pulseScorePill(dealerScoreEl, t2, { is21: t2 === 21, isBust: t2 > 21 });
        await sleep(500);
    }

    // 2. Deal each additional dealer card one by one with real suspense!
    const startIdx = Math.max(2, prevDealerShownCount);
    for (let i = startIdx; i < dCards.length; i++) {
        dealerEl.appendChild(create3DCardEl(dCards[i], { fromShoe: true }));
        haptic("impact", "light");
        const partial = computePartialTotal(dCards.slice(0, i + 1));
        pulseScorePill(dealerScoreEl, partial, { is21: partial === 21, isBust: partial > 21 });
        await sleep(440);
    }
}

export async function sendBlackjackAction(action) {
    if (bjBusy || !bjSession || bjSession.finished) return;
    bjBusy = true;
    const prevPlayerLen = bjSession.player_cards.length;
    const prevBet = bjSession.bet;
    syncControlsOnly();

    if (action === "double") {
        animateChipToPot(prevBet, true);
    }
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
            bjBusy = false;
            syncControlsOnly();
            return;
        }

        bjSession = data;
        const playerEl = document.getElementById("bj-player-cards");
        const playerScoreEl = document.getElementById("bj-player-score");

        // Animate any newly drawn player card flying out of the shoe
        for (let i = prevPlayerLen; i < data.player_cards.length; i++) {
            if (playerEl) {
                playerEl.appendChild(create3DCardEl(data.player_cards[i], { fromShoe: true }));
            }
            const pt = computePartialTotal(data.player_cards.slice(0, i + 1));
            pulseScorePill(playerScoreEl, pt, { is21: pt === 21, isBust: pt > 21 });
            haptic("impact", "light");
            await sleep(340);
        }

        if (data.finished) {
            await animateDealerReveal(data, 2);
            if (typeof data.balance === "number") deps.setBalance(data.balance);
            finishRoundPresentation(data);
        } else if (typeof data.balance === "number") {
            deps.setBalance(data.balance);
        }
    } catch (_) {
        deps.showNotice(t("error"), false);
    } finally {
        bjBusy = false;
        syncControlsOnly();
    }
}

function finishRoundPresentation(data) {
    deps.onRoundComplete();
    const bannerEl = document.getElementById("bj-result-banner");
    const st = data.status;
    const isWin = st === "blackjack" || st === "win";
    const isPush = st === "push";

    if (isWin) {
        haptic("notify", "success");
        pulseFeltEffect("win");
        spawnBlackjackConfetti(st === "blackjack");
        spawnFloatingPayout(`+${data.payout} 🪙`, true);
    } else if (isPush) {
        haptic("notify", "warning");
    } else {
        haptic("notify", "error");
        pulseFeltEffect("lose");
        spawnFloatingPayout(`−${data.bet} 🪙`, false);
    }

    if (bannerEl) {
        const cls = isWin ? "win" : isPush ? "push" : "lose";
        const msgMap = {
            blackjack: t("bjResBlackjack", data.payout),
            win: t("bjResWin", data.payout),
            push: t("bjResPush", data.bet),
            bust: t("bjResBust", data.bet),
            lose: t("bjResLose", data.bet),
        };
        bannerEl.textContent = msgMap[st] || st;
        bannerEl.className = `bj-result-banner ${cls}`;
    }
}

function syncControlsOnly() {
    const playBar = document.getElementById("bj-play-actions");
    const betBar = document.getElementById("bj-bet-controls");
    const dealBtn = document.getElementById("bj-deal-btn");
    const hitBtn = document.getElementById("bj-btn-hit");
    const standBtn = document.getElementById("bj-btn-stand");
    const doubleBtn = document.getElementById("bj-btn-double");

    const playing = Boolean(bjSession && !bjSession.finished);
    if (playBar) playBar.classList.toggle("hidden", !playing);
    if (betBar) betBar.classList.toggle("hidden", playing);

    if (dealBtn) {
        dealBtn.disabled = bjBusy;
        dealBtn.textContent = `🃏 ${t("bjDeal", bjBet)}`;
    }
    if (hitBtn) hitBtn.disabled = bjBusy;
    if (standBtn) standBtn.disabled = bjBusy;
    if (doubleBtn) {
        doubleBtn.disabled =
            bjBusy || !bjSession?.can_double || (bjSession?.bet || 0) > deps.getBalance();
    }
}

export function renderBlackjackUI() {
    const dealerCardsEl = document.getElementById("bj-dealer-cards");
    const playerCardsEl = document.getElementById("bj-player-cards");
    const dealerScoreEl = document.getElementById("bj-dealer-score");
    const playerScoreEl = document.getElementById("bj-player-score");
    const bannerEl = document.getElementById("bj-result-banner");
    const potChip = document.getElementById("bj-bet-chip");

    if (!dealerCardsEl || !playerCardsEl) return;

    if (!bjSession) {
        dealerCardsEl.innerHTML = `<div class="card-slot empty"></div><div class="card-slot empty"></div>`;
        playerCardsEl.innerHTML = `<div class="card-slot empty"></div><div class="card-slot empty"></div>`;
        if (dealerScoreEl) dealerScoreEl.textContent = "—";
        if (playerScoreEl) playerScoreEl.textContent = "—";
        if (bannerEl) bannerEl.classList.add("hidden");
        if (potChip) potChip.classList.add("hidden");
        syncControlsOnly();
        return;
    }

    dealerCardsEl.innerHTML = "";
    bjSession.dealer_cards.forEach((c, idx) => {
        const isHole = !bjSession.finished && idx === 1;
        const el = create3DCardEl(c, { faceDown: isHole, fromShoe: false });
        if (isHole) el.id = "bj-dealer-hole";
        dealerCardsEl.appendChild(el);
    });

    playerCardsEl.innerHTML = "";
    bjSession.player_cards.forEach((c) => {
        playerCardsEl.appendChild(create3DCardEl(c, { faceDown: false, fromShoe: false }));
    });

    if (dealerScoreEl) {
        dealerScoreEl.textContent = bjSession.finished
            ? String(bjSession.dealer_total)
            : `${bjSession.dealer_total}+?`;
    }
    if (playerScoreEl) {
        playerScoreEl.textContent = String(bjSession.player_total);
    }
    if (potChip) {
        potChip.textContent = `${bjSession.bet} 🪙`;
        potChip.classList.remove("hidden");
    }
    syncControlsOnly();
}
