// Telegram WebApp Tavern Casino Client Entrypoint (v12 • 6-Game Casino + AAA Blackjack FX)

import {
    initBlackjackController,
    loadBlackjackState,
    renderBlackjackUI,
    sendBlackjackAction,
    setBlackjackBet,
    startBlackjackHand,
} from "./js/blackjack.js?v=12";
import {
    cashoutCrash,
    drawCrashCanvas,
    initCrashController,
    loadCrashHistory,
    renderCrashUI,
    setCrashAuto,
    setCrashBet,
    startCrashFlight,
    stopCrashLoops,
} from "./js/crash.js?v=12";
import {
    animatePotCounter,
    haptic,
    showStageBanner,
    spawnFlyingChip,
    spawnWinnerConfetti,
} from "./js/fx.js?v=12";
import {
    createCustomPokerRoom,
    getWalletBalance,
    initHubController,
    loadCasinoProfile,
    loadLeaderboard,
    loadPokerRooms,
    rerenderHubTranslations,
    selectBlindsPreset,
    setLocalWalletBalance,
} from "./js/hub.js?v=12";
import {
    applyStaticTranslations,
    getLang,
    setStatusBadge,
    t,
    toggleLanguage as toggleI18nLanguage,
} from "./js/i18n.js?v=12";
import {
    cashoutMines,
    initMinesController,
    loadMinesState,
    renderMinesUI,
    setMinesBet,
    setMinesCount,
    startMinesGame,
    tapMinesTile,
} from "./js/mines.js?v=12";
import {
    drawPlinkoCanvas,
    dropPlinko,
    initPlinkoController,
    renderPlinkoUI,
    setPlinkoBet,
    setPlinkoRisk,
    stopPlinkoLoop,
} from "./js/plinko.js?v=12";
import {
    closeRaisePanel,
    initRaiseController,
    sendRaise,
    setRaisePreset,
    stepRaise,
    syncRaiseControls,
    toggleRaiseSlider,
    updateRaiseDisplay,
} from "./js/raise.js?v=12";
import {
    clearRouletteBets,
    connectRouletteWs,
    disconnectRouletteWs,
    dismissRouletteOverlay,
    doubleRouletteBets,
    drawWheel,
    initRouletteController,
    loadRouletteHistory,
    placeRouletteOutside,
    rebetRoulette,
    removeRouletteBetByKey,
    rerenderRouletteTranslations,
    setRouletteBetMode,
    setRouletteChip,
    spinRoulette,
    tapRouletteNumber,
    undoRouletteBet,
} from "./js/roulette.js?v=12";
import { syncTurnTimer } from "./js/timer.js?v=12";

const tg = window.Telegram?.WebApp;
if (tg) {
    tg.ready();
    tg.expand();
}

let ws = null;
let currentTable = null;
let myUserId = null;
let chatId = null;
let currentRoomId = null;
let currentView = "hub";
let authFailed = false;
let reconnectTimer = null;
let noticeTimer = null;

let prevState = {
    stage: null,
    pot: 0,
    communityCount: 0,
    myCardsKey: "",
    winnersKey: "",
    wasMyTurn: false,
    seats: {},
};

function escapeHtml(str) {
    return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

function isRedCard(cardStr) {
    return Boolean(cardStr && (cardStr.includes("♥") || cardStr.includes("♦")));
}

function parseCardParts(cardStr) {
    const s = String(cardStr || "").trim();
    const suits = ["♠", "♥", "♦", "♣"];
    for (const suit of suits) {
        if (s.includes(suit)) {
            return { rank: s.replace(suit, "").trim(), suit };
        }
    }
    return { rank: s, suit: "" };
}

function buildPlayingCardEl(cardStr) {
    const { rank, suit } = parseCardParts(cardStr);
    const el = document.createElement("div");
    el.className = `playing-card ${isRedCard(cardStr) ? "red" : "black"}`;
    el.innerHTML = `
        <div class="card-corner">
            <span class="card-rank">${escapeHtml(rank)}</span>
            <span class="card-suit-sm">${escapeHtml(suit)}</span>
        </div>
        <span class="card-suit-lg">${escapeHtml(suit)}</span>
    `;
    return el;
}

function resolveInitData() {
    if (tg?.initData && tg.initData.length > 0) {
        return tg.initData;
    }
    const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    return hashParams.get("tgWebAppData") || "";
}

function resolveInitialChatId() {
    const urlParams = new URLSearchParams(window.location.search);
    const fromQuery = urlParams.get("chat_id");
    if (fromQuery) return fromQuery;

    const startApp = tg?.initDataUnsafe?.start_param || "";
    const match = startApp.match(
        /(?:poker_|roulette_|blackjack_|mines_|crash_|plinko_|hub_|casino_)?chat_(-?\d+)/
    );
    if (match) {
        return match[1];
    }
    if (tg?.initDataUnsafe?.chat?.id) {
        return String(tg.initDataUnsafe.chat.id);
    }
    return null;
}

function resolveInitialMode() {
    const urlParams = new URLSearchParams(window.location.search);
    const fromQuery = (urlParams.get("mode") || "").toLowerCase();
    if (["roulette", "poker", "blackjack", "mines", "crash", "plinko", "hub"].includes(fromQuery)) {
        return fromQuery;
    }
    const startApp = (tg?.initDataUnsafe?.start_param || "").toLowerCase();
    if (startApp.startsWith("roulette_")) return "roulette";
    if (startApp.startsWith("blackjack_")) return "blackjack";
    if (startApp.startsWith("mines_")) return "mines";
    if (startApp.startsWith("crash_")) return "crash";
    if (startApp.startsWith("plinko_")) return "plinko";
    if (startApp.startsWith("poker_")) return "poker";
    return "hub";
}

function showView(viewName) {
    currentView = viewName;
    const screens = {
        hub: "view-hub",
        poker_lobby: "view-poker-lobby",
        poker_table: "view-poker-table",
        roulette: "view-roulette",
        blackjack: "view-blackjack",
        mines: "view-mines",
        crash: "view-crash",
        plinko: "view-plinko",
    };
    Object.entries(screens).forEach(([key, id]) => {
        const el = document.getElementById(id);
        if (el) el.classList.toggle("hidden", key !== viewName);
    });
}

function disconnectPokerWs() {
    clearTimeout(reconnectTimer);
    if (ws) {
        ws.onclose = null;
        ws.close();
        ws = null;
    }
}

async function openHub() {
    disconnectPokerWs();
    disconnectRouletteWs();
    stopCrashLoops();
    stopPlinkoLoop();
    showView("hub");
    await Promise.all([loadCasinoProfile(), loadLeaderboard()]);
}

async function openPokerLobby() {
    disconnectPokerWs();
    disconnectRouletteWs();
    stopCrashLoops();
    stopPlinkoLoop();
    showView("poker_lobby");
    await Promise.all([loadCasinoProfile(), loadPokerRooms()]);
}

async function openRoulette() {
    disconnectPokerWs();
    stopCrashLoops();
    stopPlinkoLoop();
    showView("roulette");
    await Promise.all([loadCasinoProfile(), loadRouletteHistory()]);
    connectRouletteWs();
    requestAnimationFrame(() => drawWheel());
}

async function openBlackjack() {
    disconnectPokerWs();
    disconnectRouletteWs();
    stopCrashLoops();
    stopPlinkoLoop();
    showView("blackjack");
    await Promise.all([loadCasinoProfile(), loadBlackjackState()]);
}

async function openMines() {
    disconnectPokerWs();
    disconnectRouletteWs();
    stopCrashLoops();
    stopPlinkoLoop();
    showView("mines");
    await Promise.all([loadCasinoProfile(), loadMinesState()]);
}

async function openCrash() {
    disconnectPokerWs();
    disconnectRouletteWs();
    stopPlinkoLoop();
    showView("crash");
    await Promise.all([loadCasinoProfile(), loadCrashHistory()]);
    renderCrashUI();
    requestAnimationFrame(() => drawCrashCanvas());
}

async function openPlinko() {
    disconnectPokerWs();
    disconnectRouletteWs();
    stopCrashLoops();
    showView("plinko");
    await loadCasinoProfile();
    renderPlinkoUI();
    requestAnimationFrame(() => drawPlinkoCanvas());
}

function joinPokerRoom(roomId, roomName) {
    currentRoomId = roomId;
    const brand = document.getElementById("brand-title");
    if (brand && roomName) {
        brand.textContent = roomName;
    }
    prevState = {
        stage: null,
        pot: 0,
        communityCount: 0,
        myCardsKey: "",
        winnersKey: "",
        wasMyTurn: false,
        seats: {},
    };
    showView("poker_table");
    const initData = resolveInitData();
    if (initData) {
        disconnectPokerWs();
        initWebSocket(initData);
    }
}

function leavePokerTableToLobby() {
    openPokerLobby();
}

function refreshPokerRooms() {
    loadPokerRooms();
}

function showNotice(text, isSuccess) {
    const banner = document.getElementById("notice-banner");
    banner.textContent = text;
    banner.style.background = isSuccess ? "rgba(22, 163, 74, 0.94)" : "rgba(225, 29, 72, 0.94)";
    banner.classList.remove("hidden");
    haptic("notify", isSuccess ? "success" : "error");
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => {
        banner.classList.add("hidden");
    }, 3200);
}

function initWebSocket(initData) {
    if (authFailed || currentView !== "poker_table") return;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = window.location.host;
    const params = new URLSearchParams({
        chat_id: String(chatId),
        init_data: initData,
    });
    if (currentRoomId) {
        params.set("room_id", currentRoomId);
    }
    const wsUrl = `${protocol}//${host}/ws/poker?${params.toString()}`;

    setStatusBadge("connecting", "");
    ws = new WebSocket(wsUrl);

    ws.onopen = () => {
        setStatusBadge("online", "connected");
    };

    ws.onmessage = (event) => {
        try {
            const msg = JSON.parse(event.data);
            if (msg.type === "state") {
                renderTableState(msg.data);
            } else if (msg.type === "notify") {
                showNotice(msg.message, Boolean(msg.success));
            } else if (msg.type === "error") {
                showNotice(msg.message, false);
                if (
                    msg.message &&
                    (msg.message.includes("авторизации") ||
                        msg.message.includes("запрещ") ||
                        msg.message.includes("авторизації") ||
                        msg.message.includes("заборонено"))
                ) {
                    authFailed = true;
                    setStatusBadge("noAccess", "error");
                }
            }
        } catch (e) {
            console.error("WS Parse error", e);
        }
    };

    ws.onclose = () => {
        if (authFailed) return;
        setStatusBadge("reconnecting", "error");
        clearTimeout(reconnectTimer);
        reconnectTimer = setTimeout(() => initWebSocket(initData), 3000);
    };

    ws.onerror = () => {
        setStatusBadge("error", "error");
    };
}

function renderTableState(data) {
    currentTable = data;
    if (typeof data.wallet_balance === "number") {
        setLocalWalletBalance(data.wallet_balance);
    }
    if (data.room_name) {
        const brand = document.getElementById("brand-title");
        if (brand) brand.textContent = data.room_name;
    }
    const potPillEl = document.getElementById("pot-pill");

    if (data.small_blind && data.big_blind) {
        document.getElementById("blind-info").textContent =
            `${data.small_blind} / ${data.big_blind}`;
    }
    const newPot = data.pot ?? 0;
    animatePotCounter(prevState.pot, newPot);
    document.getElementById("action-summary").textContent = data.last_action || t("tapReady");

    if (
        prevState.stage !== null &&
        data.stage !== prevState.stage &&
        data.stage !== "waiting"
    ) {
        showStageBanner(data.stage);
        if (data.stage === "flop" || data.stage === "turn" || data.stage === "river") {
            haptic("impact", "light");
        }
    }

    const ccContainer = document.getElementById("community-cards");
    ccContainer.innerHTML = "";
    const community = data.community_cards || [];
    for (let i = 0; i < 5; i++) {
        const cardStr = community[i];
        if (cardStr) {
            const cardEl = buildPlayingCardEl(cardStr);
            if (i >= prevState.communityCount) {
                cardEl.classList.add("card-deal-in");
                cardEl.style.animationDelay = `${(i - prevState.communityCount) * 85}ms`;
            }
            ccContainer.appendChild(cardEl);
        } else {
            const slot = document.createElement("div");
            slot.className = "card-slot empty";
            ccContainer.appendChild(slot);
        }
    }

    const winners = data.winners || [];
    const winnerIds = new Set(winners.map((w) => w.user_id));
    const winnersKey = winners.map((w) => `${w.user_id}:${w.amount_won}`).join("|");
    const winnerBanner = document.getElementById("winner-banner");
    if (winnerBanner) {
        if (winners.length > 0 && (data.stage === "ended" || data.stage === "showdown")) {
            winnerBanner.textContent = winners
                .map((w) => `🏆 ${w.display_name} +${w.amount_won} 🪙`)
                .join("  •  ");
            winnerBanner.classList.remove("hidden");
        } else {
            winnerBanner.classList.add("hidden");
        }
    }

    let iAmSeated = false;
    let myChips = 0;
    let myHoleCards = null;
    let myReady = false;
    let readyCount = 0;
    let eligibleCount = 0;
    const isLobbyStage = data.stage === "waiting" || data.stage === "ended";
    const bigBlind = data.big_blind || 20;
    const nextSeatsMap = {};
    const newlyWinningSeatElems = [];

    (data.seats || []).forEach((seat, idx) => {
        const seatElem = document.getElementById(`seat-${idx}`);
        if (!seatElem) return;
        const prevSeat = prevState.seats[idx];

        if (!seat) {
            seatElem.className = `seat seat-pos-${idx} empty`;
            seatElem.innerHTML = `
                <div class="seat-empty-pill">
                    <span class="seat-empty-plus">+</span>
                    <span>${escapeHtml(t("sit"))}</span>
                </div>
            `;
            return;
        }

        nextSeatsMap[idx] = {
            user_id: seat.user_id,
            current_bet: seat.current_bet,
            is_ready: Boolean(seat.is_ready),
            status: seat.status,
        };

        if (seat.chips >= bigBlind) {
            eligibleCount += 1;
            if (seat.is_ready) readyCount += 1;
        }

        const isTurn = data.current_turn_seat === idx;
        const isDealer = data.dealer_seat === idx;
        const isWinner = winnerIds.has(seat.user_id);
        const isFolded = seat.status === "folded";
        const isAllIn = seat.status === "all_in";
        const isMe = seat.user_id === myUserId;

        const justJoined = !prevSeat || prevSeat.user_id !== seat.user_id;
        const justReadied = prevSeat && !prevSeat.is_ready && seat.is_ready;
        const betIncreased = prevSeat && seat.current_bet > prevSeat.current_bet;
        const justAllIn = prevSeat && prevSeat.status !== "all_in" && isAllIn;

        const classes = ["seat", `seat-pos-${idx}`];
        if (isTurn) classes.push("active-turn");
        if (isFolded) classes.push("folded");
        if (isAllIn) classes.push("all-in");
        if (isWinner) classes.push("winner");
        if (isMe) classes.push("is-me");
        if (justJoined && prevState.stage !== null) classes.push("seat-join-in");
        seatElem.className = classes.join(" ");

        const dealerBadge = isDealer ? '<span class="dealer-chip">D</span>' : "";
        const readyBadge =
            isLobbyStage && seat.is_ready
                ? `<div class="seat-ready-badge ${justReadied ? "seat-ready-pop" : ""}">${escapeHtml(t("readyBadge"))}</div>`
                : "";
        const betPopCls = betIncreased ? " bet-pop" : "";
        const betPill =
            seat.current_bet > 0
                ? `<div class="seat-bet${betPopCls}">${isAllIn ? "ALL-IN " : ""}${seat.current_bet}</div>`
                : isAllIn
                ? `<div class="seat-bet${betPopCls}">ALL-IN</div>`
                : "";

        let miniCardsHtml = "";
        if (!isMe && Array.isArray(seat.hole_cards) && seat.hole_cards.length === 2) {
            const c0 = seat.hole_cards[0];
            const c1 = seat.hole_cards[1];
            miniCardsHtml = `
                <div class="seat-mini-cards">
                    <span class="mini-card ${isRedCard(c0) ? "red" : "black"}">${escapeHtml(c0)}</span>
                    <span class="mini-card ${isRedCard(c1) ? "red" : "black"}">${escapeHtml(c1)}</span>
                </div>
            `;
        }

        const timerRowHtml =
            isTurn && data.turn_seconds_left !== null && data.turn_seconds_left !== undefined
                ? `
                <div class="seat-timer-row">
                    <div class="seat-timer-track">
                        <div id="seat-timer-fill-${idx}" class="seat-timer-fill"></div>
                    </div>
                    <span id="seat-timer-text-${idx}" class="seat-timer-text">${data.turn_seconds_left}s</span>
                </div>
                `
                : "";

        seatElem.innerHTML = `
            <div class="seat-pod">
                ${dealerBadge}
                <div class="seat-header">
                    <div class="seat-avatar">${escapeHtml(seat.display_name.charAt(0).toUpperCase())}</div>
                    <div class="seat-info">
                        <div class="seat-name">${escapeHtml(seat.display_name)}</div>
                        <div class="seat-chips">${seat.chips} 🪙</div>
                    </div>
                </div>
                ${timerRowHtml}
                ${readyBadge}
                ${betPill}
                ${miniCardsHtml}
            </div>
        `;

        if (betIncreased && potPillEl) {
            spawnFlyingChip(seatElem, potPillEl, 0);
        }
        if (justAllIn) {
            haptic("impact", "heavy");
            if (potPillEl) {
                spawnFlyingChip(seatElem, potPillEl, 0);
                spawnFlyingChip(seatElem, potPillEl, 90);
                spawnFlyingChip(seatElem, potPillEl, 180);
            }
        }
        if (isWinner && winnersKey && winnersKey !== prevState.winnersKey) {
            newlyWinningSeatElems.push(seatElem);
        }

        if (isMe) {
            iAmSeated = true;
            myChips = seat.chips;
            myHoleCards = seat.hole_cards;
            myReady = Boolean(seat.is_ready);
        }
    });

    if (newlyWinningSeatElems.length > 0) {
        haptic("notify", "success");
        newlyWinningSeatElems.forEach((seatEl) => {
            if (potPillEl) {
                spawnFlyingChip(potPillEl, seatEl, 0);
                spawnFlyingChip(potPillEl, seatEl, 110);
                spawnFlyingChip(potPillEl, seatEl, 220);
            }
            spawnWinnerConfetti(seatEl);
        });
    }

    const myCardsContainer = document.getElementById("my-cards");
    const myCardsKey = Array.isArray(myHoleCards) ? myHoleCards.join(",") : "";
    const freshHoleDeal = Boolean(myCardsKey && myCardsKey !== prevState.myCardsKey);
    myCardsContainer.innerHTML = "";
    if (Array.isArray(myHoleCards) && myHoleCards.length === 2) {
        myHoleCards.forEach((c, idx) => {
            const cardEl = buildPlayingCardEl(c);
            if (freshHoleDeal) {
                cardEl.classList.add("card-deal-in");
                cardEl.style.animationDelay = `${idx * 90}ms`;
            }
            myCardsContainer.appendChild(cardEl);
        });
        if (freshHoleDeal) haptic("impact", "light");
    } else {
        myCardsContainer.innerHTML =
            '<div class="playing-card card-back"></div><div class="playing-card card-back"></div>';
    }

    const rankBadge = document.getElementById("hand-rank-badge");
    const handRankText =
        getLang() === "en"
            ? data.viewer_hand_rank_en || data.viewer_hand_rank
            : data.viewer_hand_rank_ru || data.viewer_hand_rank;
    if (handRankText) {
        rankBadge.textContent = handRankText;
        rankBadge.classList.remove("hidden");
    } else {
        rankBadge.classList.add("hidden");
    }

    const stackLabel = document.getElementById("my-stack-label");
    if (iAmSeated) {
        stackLabel.textContent = t("stack", myChips);
        stackLabel.classList.remove("hidden");
    } else {
        stackLabel.classList.add("hidden");
    }

    const turnActions = document.getElementById("turn-actions");
    const lobbyActions = document.getElementById("lobby-actions");
    const va = data.viewer_actions;
    const isMyTurn = Boolean(va && va.is_my_turn);

    if (isMyTurn) {
        turnActions.classList.remove("hidden");
        lobbyActions.classList.add("hidden");

        if (!prevState.wasMyTurn) {
            turnActions.classList.remove("dock-slide-up");
            void turnActions.offsetWidth;
            turnActions.classList.add("dock-slide-up");
            haptic("impact", "medium");
        }

        document.getElementById("btn-check").classList.toggle("hidden", !va.can_check);
        document.getElementById("btn-call").classList.toggle("hidden", !va.can_call);
        if (va.can_call) {
            document.getElementById("btn-call").textContent = t("btnCall", va.call_amount);
        }
        document.getElementById("btn-raise").classList.toggle("hidden", !va.can_raise);

        syncRaiseControls(va, data);
    } else {
        turnActions.classList.add("hidden");
        closeRaisePanel();
        lobbyActions.classList.remove("hidden");

        const readyBtn = document.getElementById("btn-ready");
        if (readyBtn) {
            const showReady = isLobbyStage && iAmSeated && myChips >= bigBlind;
            readyBtn.classList.toggle("hidden", !showReady);
            if (showReady) {
                const target = Math.max(2, eligibleCount);
                readyBtn.textContent = myReady
                    ? t("btnReadyActive", readyCount, target)
                    : t("btnReady", readyCount, target);
                readyBtn.classList.toggle("is-ready", myReady);
            }
        }

        document.getElementById("btn-stand").classList.toggle("hidden", !iAmSeated);
        document.getElementById("btn-rebuy").classList.toggle("hidden", !(iAmSeated && myChips === 0));
    }

    syncTurnTimer(data, () => Boolean(currentTable?.viewer_actions?.is_my_turn));
    prevState = {
        stage: data.stage,
        pot: newPot,
        communityCount: community.length,
        myCardsKey,
        winnersKey,
        wasMyTurn: isMyTurn,
        seats: nextSeatsMap,
    };
}

function sendAction(move, amount = null) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ action: "bet_action", move, amount }));
}

function handleTableSwitch(newChatId) {
    if (!newChatId || String(newChatId) === String(chatId)) return;
    chatId = String(newChatId);
    authFailed = false;
    clearTimeout(reconnectTimer);
    if (ws) {
        ws.onclose = null;
        ws.close();
    }
    initWebSocket(resolveInitData());
}

function handleSeatClick(seatIndex) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ action: "sit", seat: seatIndex }));
}

function sendToggleReady() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ action: "toggle_ready" }));
}

function sendStartHand() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ action: "start_hand" }));
}

function sendStand() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ action: "stand" }));
}

function sendRebuy() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ action: "rebuy" }));
}

function toggleLanguage() {
    toggleI18nLanguage(() => {
        rerenderHubTranslations();
        rerenderRouletteTranslations();
        renderBlackjackUI();
        renderMinesUI();
        renderCrashUI();
        renderPlinkoUI();
        if (currentTable?.viewer_actions?.is_my_turn) updateRaiseDisplay();
        if (currentTable) renderTableState(currentTable);
    });
}

async function bootstrap() {
    initHubController({
        getInitData: resolveInitData,
        getChatId: () => chatId,
        showNotice,
        onJoinPokerRoom: (roomId, roomName) => joinPokerRoom(roomId, roomName),
    });
    initRouletteController({
        getInitData: resolveInitData,
        getChatId: () => chatId,
        getBalance: getWalletBalance,
        setBalance: setLocalWalletBalance,
        showNotice,
        onSpinComplete: () => loadLeaderboard(),
    });
    initBlackjackController({
        getInitData: resolveInitData,
        getChatId: () => chatId,
        getBalance: getWalletBalance,
        setBalance: setLocalWalletBalance,
        showNotice,
        onRoundComplete: () => loadLeaderboard(),
    });
    initMinesController({
        getInitData: resolveInitData,
        getChatId: () => chatId,
        getBalance: getWalletBalance,
        setBalance: setLocalWalletBalance,
        showNotice,
        onRoundComplete: () => loadLeaderboard(),
    });
    initCrashController({
        getInitData: resolveInitData,
        getChatId: () => chatId,
        getBalance: getWalletBalance,
        setBalance: setLocalWalletBalance,
        showNotice,
        onRoundComplete: () => loadLeaderboard(),
    });
    initPlinkoController({
        getInitData: resolveInitData,
        getChatId: () => chatId,
        getBalance: getWalletBalance,
        setBalance: setLocalWalletBalance,
        showNotice,
        onDropComplete: () => loadLeaderboard(),
    });

    applyStaticTranslations(() => {
        rerenderHubTranslations();
        rerenderRouletteTranslations();
        renderBlackjackUI();
        renderMinesUI();
        renderCrashUI();
        renderPlinkoUI();
        if (currentTable?.viewer_actions?.is_my_turn) updateRaiseDisplay();
    });

    const initData = resolveInitData();
    if (tg?.initDataUnsafe?.user) {
        myUserId = tg.initDataUnsafe.user.id;
    }

    if (!initData) {
        setStatusBadge("tgOnly", "error");
        showNotice(t("openViaTg"), false);
        return;
    }

    chatId = resolveInitialChatId();

    try {
        const resp = await fetch(`/api/tables?init_data=${encodeURIComponent(initData)}`);
        if (resp.ok) {
            const info = await resp.json();
            if (!myUserId && info.user_id) {
                myUserId = info.user_id;
            }
            if (!chatId && info.default_chat_id) {
                chatId = String(info.default_chat_id);
            }
            const tables = info.tables || [];
            const select = document.getElementById("table-select");
            if (tables.length > 1 && select) {
                select.innerHTML = "";
                tables.forEach((tbl) => {
                    const opt = document.createElement("option");
                    opt.value = String(tbl.chat_id);
                    opt.textContent = tbl.seated > 0 ? `${tbl.label} (${tbl.seated})` : tbl.label;
                    if (String(tbl.chat_id) === String(chatId)) opt.selected = true;
                    select.appendChild(opt);
                });
                select.classList.remove("hidden");
            }
        }
    } catch (e) {
        console.warn("Could not fetch table list:", e);
    }

    if (!chatId && myUserId) {
        chatId = String(myUserId);
    }

    if (!chatId) {
        setStatusBadge("noTable", "error");
        showNotice(t("noChat"), false);
        return;
    }

    const mode = resolveInitialMode();
    if (mode === "roulette") {
        await openRoulette();
    } else if (mode === "blackjack") {
        await openBlackjack();
    } else if (mode === "mines") {
        await openMines();
    } else if (mode === "crash") {
        await openCrash();
    } else if (mode === "plinko") {
        await openPlinko();
    } else if (mode === "poker") {
        await openPokerLobby();
    } else {
        await openHub();
    }
}

initRaiseController({
    getTable: () => currentTable,
    sendMove: sendAction,
});

// Expose inline HTML handlers for <script type="module">
Object.assign(window, {
    toggleLanguage,
    openHub,
    openPokerLobby,
    openRoulette,
    openBlackjack,
    openMines,
    openCrash,
    openPlinko,
    joinPokerRoom,
    leavePokerTableToLobby,
    refreshPokerRooms,
    selectBlindsPreset,
    createCustomPokerRoom,
    handleTableSwitch,
    handleSeatClick,
    sendAction,
    toggleRaiseSlider,
    closeRaisePanel,
    stepRaise,
    updateRaiseDisplay,
    setRaisePreset,
    sendRaise,
    sendToggleReady,
    sendStartHand,
    sendStand,
    sendRebuy,
    rlSelectChip: setRouletteChip,
    rlSetMode: setRouletteBetMode,
    rlTapNumber: tapRouletteNumber,
    rlPlaceOutside: placeRouletteOutside,
    rlUndo: undoRouletteBet,
    rlClear: clearRouletteBets,
    rlRebet: rebetRoulette,
    rlDouble: doubleRouletteBets,
    rlRemoveBet: removeRouletteBetByKey,
    rlSpin: spinRoulette,
    rlDismissOverlay: dismissRouletteOverlay,
    bjSetBet: setBlackjackBet,
    bjStart: startBlackjackHand,
    bjAction: sendBlackjackAction,
    minesSetBet: setMinesBet,
    minesSetCount: setMinesCount,
    minesStart: startMinesGame,
    minesTapTile: tapMinesTile,
    minesCashout: cashoutMines,
    crashSetBet: setCrashBet,
    crashSetAuto: setCrashAuto,
    crashStart: startCrashFlight,
    crashCashout: cashoutCrash,
    plinkoSetBet: setPlinkoBet,
    plinkoSetRisk: setPlinkoRisk,
    plinkoDrop: dropPlinko,
});

window.addEventListener("DOMContentLoaded", bootstrap);
