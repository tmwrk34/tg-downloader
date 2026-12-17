// Telegram WebApp Texas Hold'em Client (v4 • RU/EN)
const tg = window.Telegram?.WebApp;
if (tg) {
    tg.ready();
    tg.expand();
}

const I18N = {
    ru: {
        brand: "Холдем",
        pot: "Банк",
        connecting: "Соединение…",
        online: "Онлайн",
        reconnecting: "Переподкл…",
        noAccess: "Нет доступа",
        tgOnly: "Только Telegram",
        noTable: "Нет стола",
        error: "Ошибка",
        openViaTg: "Открой стол через /poker в Telegram",
        noChat: "Не удалось определить чат",
        waitingPlayers: "Ожидание игроков…",
        tapReady: "Нажми «Готово», чтобы начать раздачу",
        sit: "Сесть",
        readyBadge: "✓ Готов",
        stack: (n) => `Твой стек: ${n} 🪙`,
        btnReady: (r, t) => `✓ Готово (${r}/${t})`,
        btnReadyActive: (r, t) => `Готов ✓ (${r}/${t})`,
        btnRebuy: "+ Ребай",
        btnStand: "Встать",
        btnFold: "Пас",
        btnCheck: "Чек",
        btnCall: (n) => (n ? `Колл ${n}` : "Колл"),
        btnRaise: "Рейз",
        btnRaiseConfirm: "Подтвердить рейз",
    },
    en: {
        brand: "Hold'em",
        pot: "Pot",
        connecting: "Connecting…",
        online: "Online",
        reconnecting: "Reconnecting…",
        noAccess: "No access",
        tgOnly: "Telegram only",
        noTable: "No table",
        error: "Error",
        openViaTg: "Open the table via /poker in Telegram",
        noChat: "Could not resolve chat",
        waitingPlayers: "Waiting for players…",
        tapReady: "Tap «Ready» to start the hand",
        sit: "Sit",
        readyBadge: "✓ Ready",
        stack: (n) => `Your stack: ${n} 🪙`,
        btnReady: (r, t) => `✓ Ready (${r}/${t})`,
        btnReadyActive: (r, t) => `Ready ✓ (${r}/${t})`,
        btnRebuy: "+ Rebuy",
        btnStand: "Stand",
        btnFold: "Fold",
        btnCheck: "Check",
        btnCall: (n) => (n ? `Call ${n}` : "Call"),
        btnRaise: "Raise",
        btnRaiseConfirm: "Confirm raise",
    },
};

let currentLang = (() => {
    try {
        const saved = localStorage.getItem("poker_lang");
        if (saved === "ru" || saved === "en") return saved;
    } catch (_) {}
    return "ru";
})();

let lastStatusKey = "connecting";
let lastStatusCls = "";

function t(key, ...args) {
    const dict = I18N[currentLang] || I18N.ru;
    const val = dict[key];
    return typeof val === "function" ? val(...args) : val ?? key;
}

function applyStaticTranslations() {
    document.documentElement.lang = currentLang;
    const toggleBtn = document.getElementById("lang-toggle");
    if (toggleBtn) toggleBtn.textContent = currentLang.toUpperCase();

    const setText = (id, text) => {
        const el = document.getElementById(id);
        if (el) el.textContent = text;
    };
    setText("brand-title", t("brand"));
    setText("pot-label", t("pot"));
    setText("btn-fold", t("btnFold"));
    setText("btn-check", t("btnCheck"));
    setText("btn-raise", t("btnRaise"));
    setText("btn-raise-confirm", t("btnRaiseConfirm"));
    setText("btn-rebuy", t("btnRebuy"));
    setText("btn-stand", t("btnStand"));

    setStatusBadge(lastStatusKey, lastStatusCls);
}

function toggleLanguage() {
    currentLang = currentLang === "ru" ? "en" : "ru";
    try {
        localStorage.setItem("poker_lang", currentLang);
    } catch (_) {}
    applyStaticTranslations();
    if (currentTable) {
        renderTableState(currentTable);
    }
}

let ws = null;
let currentTable = null;
let myUserId = null;
let chatId = null;
let authFailed = false;
let reconnectTimer = null;

function resolveInitData() {
    if (tg?.initData && tg.initData.length > 0) {
        return tg.initData;
    }
    // Fallback: Telegram Desktop / Web sometimes passes tgWebAppData in URL hash
    const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    return hashParams.get("tgWebAppData") || "";
}

function resolveInitialChatId() {
    const urlParams = new URLSearchParams(window.location.search);
    const fromQuery = urlParams.get("chat_id");
    if (fromQuery) return fromQuery;

    const startApp = tg?.initDataUnsafe?.start_param || "";
    if (startApp.startsWith("chat_")) {
        return startApp.replace("chat_", "");
    }
    if (tg?.initDataUnsafe?.chat?.id) {
        return String(tg.initDataUnsafe.chat.id);
    }
    return null;
}

function setStatusBadge(keyOrText, cls) {
    lastStatusKey = keyOrText;
    lastStatusCls = cls || "";
    const pill = document.getElementById("connection-status");
    const label = pill.querySelector(".conn-label");
    const dict = I18N[currentLang] || I18N.ru;
    const text = dict[keyOrText] || keyOrText;
    if (label) label.textContent = text;
    pill.className = `conn-pill ${lastStatusCls}`.trim();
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

async function bootstrap() {
    applyStaticTranslations();
    const initData = resolveInitData();
    if (tg?.initDataUnsafe?.user) {
        myUserId = tg.initDataUnsafe.user.id;
    }

    if (!initData) {
        setStatusBadge("tgOnly", "error");
        document.getElementById("action-summary").textContent = t("openViaTg");
        return;
    }

    chatId = resolveInitialChatId();

    // Fetch allowed tables from backend so opening from Bot Menu Button auto-joins the group table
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
                tables.forEach((t) => {
                    const opt = document.createElement("option");
                    opt.value = String(t.chat_id);
                    opt.textContent = t.seated > 0 ? `${t.label} (${t.seated})` : t.label;
                    if (String(t.chat_id) === String(chatId)) opt.selected = true;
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
        document.getElementById("action-summary").textContent = t("noChat");
        return;
    }

    initWebSocket(initData);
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

function initWebSocket(initData) {
    if (authFailed) return;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = window.location.host;
    const wsUrl = `${protocol}//${host}/ws/poker?chat_id=${encodeURIComponent(chatId)}&init_data=${encodeURIComponent(initData)}`;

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

let noticeTimer = null;
function showNotice(text, isSuccess) {
    const banner = document.getElementById("notice-banner");
    banner.textContent = text;
    banner.style.background = isSuccess ? "rgba(22, 163, 74, 0.94)" : "rgba(225, 29, 72, 0.94)";
    banner.classList.remove("hidden");
    if (tg?.HapticFeedback) {
        tg.HapticFeedback.notificationOccurred(isSuccess ? "success" : "error");
    }
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => {
        banner.classList.add("hidden");
    }, 3200);
}

function renderTableState(data) {
    currentTable = data;

    // 1. Header blinds, pot & action feed
    if (data.small_blind && data.big_blind) {
        document.getElementById("blind-info").textContent =
            `${data.small_blind} / ${data.big_blind}`;
    }
    document.getElementById("pot-amount").textContent = data.pot ?? 0;
    document.getElementById("action-summary").textContent = data.last_action || t("tapReady");

    // 2. Community Cards
    const ccContainer = document.getElementById("community-cards");
    ccContainer.innerHTML = "";
    const community = data.community_cards || [];
    for (let i = 0; i < 5; i++) {
        const cardStr = community[i];
        if (cardStr) {
            ccContainer.appendChild(buildPlayingCardEl(cardStr));
        } else {
            const slot = document.createElement("div");
            slot.className = "card-slot empty";
            ccContainer.appendChild(slot);
        }
    }

    // 3. Winner user IDs for showdown highlight
    const winnerIds = new Set((data.winners || []).map((w) => w.user_id));

    // 4. Render 6 Seats
    let iAmSeated = false;
    let myChips = 0;
    let myHoleCards = null;
    let myReady = false;
    let readyCount = 0;
    let eligibleCount = 0;
    const isLobbyStage = data.stage === "waiting" || data.stage === "ended";
    const bigBlind = data.big_blind || 20;

    (data.seats || []).forEach((seat, idx) => {
        const seatElem = document.getElementById(`seat-${idx}`);
        if (!seatElem) return;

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

        const classes = ["seat", `seat-pos-${idx}`];
        if (isTurn) classes.push("active-turn");
        if (isFolded) classes.push("folded");
        if (isWinner) classes.push("winner");
        if (isMe) classes.push("is-me");
        seatElem.className = classes.join(" ");

        const dealerBadge = isDealer ? '<span class="dealer-chip">D</span>' : "";
        const readyBadge =
            isLobbyStage && seat.is_ready
                ? `<div class="seat-ready-badge">${escapeHtml(t("readyBadge"))}</div>`
                : "";
        const betPill =
            seat.current_bet > 0
                ? `<div class="seat-bet">${isAllIn ? "ALL-IN " : ""}${seat.current_bet}</div>`
                : isAllIn
                ? '<div class="seat-bet">ALL-IN</div>'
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
                ${readyBadge}
                ${betPill}
                ${miniCardsHtml}
            </div>
        `;

        if (isMe) {
            iAmSeated = true;
            myChips = seat.chips;
            myHoleCards = seat.hole_cards;
            myReady = Boolean(seat.is_ready);
        }
    });

    // 5. Render My Hole Cards, Hand Rank & Stack
    const myCardsContainer = document.getElementById("my-cards");
    myCardsContainer.innerHTML = "";
    if (Array.isArray(myHoleCards) && myHoleCards.length === 2) {
        myHoleCards.forEach((c) => myCardsContainer.appendChild(buildPlayingCardEl(c)));
    } else {
        myCardsContainer.innerHTML =
            '<div class="playing-card card-back"></div><div class="playing-card card-back"></div>';
    }

    const rankBadge = document.getElementById("hand-rank-badge");
    const handRankText =
        currentLang === "en"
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

    // 6. Action Buttons (My turn vs Lobby)
    const turnActions = document.getElementById("turn-actions");
    const lobbyActions = document.getElementById("lobby-actions");
    const va = data.viewer_actions;

    if (va && va.is_my_turn) {
        turnActions.classList.remove("hidden");
        lobbyActions.classList.add("hidden");

        document.getElementById("btn-check").classList.toggle("hidden", !va.can_check);
        document.getElementById("btn-call").classList.toggle("hidden", !va.can_call);
        if (va.can_call) {
            document.getElementById("btn-call").textContent = t("btnCall", va.call_amount);
        }
        document.getElementById("btn-raise").classList.toggle("hidden", !va.can_raise);

        const slider = document.getElementById("raise-slider");
        const minR = Math.min(va.min_raise, va.max_raise);
        const maxR = Math.max(va.min_raise, va.max_raise);
        slider.min = minR;
        slider.max = maxR;
        slider.value = minR;
        updateRaiseDisplay();

        if (tg?.HapticFeedback) {
            tg.HapticFeedback.impactOccurred("medium");
        }
    } else {
        turnActions.classList.add("hidden");
        document.getElementById("raise-panel").classList.add("hidden");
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
}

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

function handleSeatClick(seatIndex) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ action: "sit", seat: seatIndex }));
}

function sendAction(move, amount = null) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ action: "bet_action", move, amount }));
}

function toggleRaiseSlider() {
    document.getElementById("raise-panel").classList.toggle("hidden");
}

function updateRaiseDisplay() {
    const val = document.getElementById("raise-slider").value;
    document.getElementById("raise-val").textContent = val;
}

function setRaisePreset(preset) {
    if (!currentTable || !currentTable.viewer_actions) return;
    const va = currentTable.viewer_actions;
    const slider = document.getElementById("raise-slider");
    const minR = Math.min(va.min_raise, va.max_raise);
    const maxR = Math.max(va.min_raise, va.max_raise);

    if (preset === "min") {
        slider.value = minR;
    } else if (preset === "half_pot") {
        slider.value = Math.min(maxR, Math.max(minR, Math.floor((currentTable.pot || 0) / 2)));
    } else if (preset === "pot") {
        slider.value = Math.min(maxR, Math.max(minR, currentTable.pot || minR));
    } else if (preset === "allin") {
        slider.value = maxR;
    }
    updateRaiseDisplay();
}

function sendRaise() {
    const val = parseInt(document.getElementById("raise-slider").value, 10);
    sendAction("raise", val);
    document.getElementById("raise-panel").classList.add("hidden");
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

window.addEventListener("DOMContentLoaded", bootstrap);
