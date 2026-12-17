// Telegram WebApp Texas Hold'em Client
const tg = window.Telegram?.WebApp;
if (tg) {
    tg.ready();
    tg.expand();
}

let ws = null;
let currentTable = null;
let myUserId = null;
let authFailed = false;
let reconnectTimer = null;

// Parse chat_id from URL query (`?chat_id=...`) or Telegram `start_param` (`chat_...`)
const urlParams = new URLSearchParams(window.location.search);
let chatId = urlParams.get("chat_id");
const startApp = tg?.initDataUnsafe?.start_param || "";
if (!chatId && startApp.startsWith("chat_")) {
    chatId = startApp.replace("chat_", "");
}

const initData = tg?.initData || "";
if (tg?.initDataUnsafe?.user) {
    myUserId = tg.initDataUnsafe.user.id;
}

function setStatusBadge(text, cls) {
    const statusBadge = document.getElementById("connection-status");
    statusBadge.textContent = text;
    statusBadge.className = `status-badge ${cls}`.trim();
}

function initWebSocket() {
    if (authFailed) return;
    if (!initData || !chatId) {
        setStatusBadge("Лише Telegram", "error");
        document.getElementById("action-summary").textContent =
            "Відкрий стіл через кнопку /poker у Telegram!";
        return;
    }

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = window.location.host;
    const wsUrl = `${protocol}//${host}/ws/poker?chat_id=${encodeURIComponent(chatId)}&init_data=${encodeURIComponent(initData)}`;

    setStatusBadge("З'єднання...", "");
    ws = new WebSocket(wsUrl);

    ws.onopen = () => {
        setStatusBadge("Підключено", "connected");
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
                    (msg.message.includes("авторизації") || msg.message.includes("заборонено"))
                ) {
                    authFailed = true;
                    setStatusBadge("Немає доступу", "error");
                }
            }
        } catch (e) {
            console.error("WS Parse error", e);
        }
    };

    ws.onclose = () => {
        if (authFailed) return;
        setStatusBadge("Відключено", "error");
        clearTimeout(reconnectTimer);
        reconnectTimer = setTimeout(initWebSocket, 3000);
    };

    ws.onerror = () => {
        setStatusBadge("Помилка", "error");
    };
}

let noticeTimer = null;
function showNotice(text, isSuccess) {
    const banner = document.getElementById("notice-banner");
    banner.textContent = text;
    banner.style.background = isSuccess ? "#27ae60" : "#c0392b";
    banner.classList.remove("hidden");
    if (tg?.HapticFeedback) {
        tg.HapticFeedback.notificationOccurred(isSuccess ? "success" : "error");
    }
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => {
        banner.classList.add("hidden");
    }, 3500);
}

function renderTableState(data) {
    currentTable = data;

    // 1. Header blinds, pot & action summary
    if (data.small_blind && data.big_blind) {
        document.getElementById("blind-info").textContent =
            `Блайнди: ${data.small_blind}/${data.big_blind}`;
    }
    document.getElementById("pot-amount").textContent = data.pot ?? 0;
    document.getElementById("action-summary").textContent = data.last_action || "Очікування гравців...";

    // 2. Community Cards
    const ccContainer = document.getElementById("community-cards");
    ccContainer.innerHTML = "";
    const community = data.community_cards || [];
    for (let i = 0; i < 5; i++) {
        const cardStr = community[i];
        const slot = document.createElement("div");
        if (cardStr) {
            slot.className = `card-slot ${isRedCard(cardStr) ? "red" : "black"}`;
            slot.textContent = cardStr;
        } else {
            slot.className = "card-slot empty";
        }
        ccContainer.appendChild(slot);
    }

    // 3. Winner user IDs for showdown highlight
    const winnerIds = new Set((data.winners || []).map((w) => w.user_id));

    // 4. Render 6 Seats
    let iAmSeated = false;
    let myChips = 0;
    let myHoleCards = null;

    (data.seats || []).forEach((seat, idx) => {
        const seatElem = document.getElementById(`seat-${idx}`);
        if (!seatElem) return;

        if (!seat) {
            seatElem.className = `seat seat-pos-${idx} empty`;
            seatElem.innerHTML = `
                <div class="seat-avatar">🪑</div>
                <div class="seat-name">Вільне місце</div>
                <div class="seat-chips"></div>
            `;
            return;
        }

        const isTurn = data.current_turn_seat === idx;
        const isDealer = data.dealer_seat === idx;
        const isWinner = winnerIds.has(seat.user_id);
        const isFolded = seat.status === "folded";
        const isAllIn = seat.status === "all_in";
        const isMe = seat.user_id === myUserId;

        const classes = [`seat`, `seat-pos-${idx}`];
        if (isTurn) classes.push("active-turn");
        if (isFolded) classes.push("folded");
        if (isWinner) classes.push("winner");
        if (isMe) classes.push("is-me");
        seatElem.className = classes.join(" ");

        const dealerBadge = isDealer ? '<span class="dealer-chip">D</span>' : "";
        const betPill =
            seat.current_bet > 0
                ? `<div class="seat-bet">${isAllIn ? "ALL-IN " : ""}${seat.current_bet} 🪙</div>`
                : isAllIn
                ? '<div class="seat-bet">ALL-IN</div>'
                : "";

        // Showdown opponent hole cards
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
            <div class="seat-avatar-wrap">
                <div class="seat-avatar">${escapeHtml(seat.display_name.charAt(0).toUpperCase())}</div>
                ${dealerBadge}
            </div>
            <div class="seat-name">${escapeHtml(seat.display_name)}</div>
            <div class="seat-chips">${seat.chips} 🪙</div>
            ${betPill}
            ${miniCardsHtml}
        `;

        if (isMe) {
            iAmSeated = true;
            myChips = seat.chips;
            myHoleCards = seat.hole_cards;
        }
    });

    // 5. Render My Hole Cards & Hand Rank Badge
    const myCardsContainer = document.getElementById("my-cards");
    myCardsContainer.innerHTML = "";
    if (Array.isArray(myHoleCards) && myHoleCards.length === 2) {
        myHoleCards.forEach((c) => {
            const cardElem = document.createElement("div");
            cardElem.className = `my-card ${isRedCard(c) ? "red" : "black"}`;
            cardElem.textContent = c;
            myCardsContainer.appendChild(cardElem);
        });
    } else {
        myCardsContainer.innerHTML =
            '<div class="card-placeholder">🂠</div><div class="card-placeholder">🂠</div>';
    }

    const rankBadge = document.getElementById("hand-rank-badge");
    if (data.viewer_hand_rank) {
        rankBadge.textContent = data.viewer_hand_rank;
        rankBadge.classList.remove("hidden");
    } else {
        rankBadge.classList.add("hidden");
    }

    // 6. Action Buttons (My turn vs Lobby)
    const turnActions = document.getElementById("turn-actions");
    const lobbyActions = document.getElementById("lobby-actions");
    const va = data.viewer_actions;

    if (va && va.is_my_turn) {
        turnActions.classList.remove("hidden");
        lobbyActions.classList.add("hidden");

        document.getElementById("btn-check").style.display = va.can_check ? "inline-block" : "none";
        document.getElementById("btn-call").style.display = va.can_call ? "inline-block" : "none";
        if (va.can_call) {
            document.getElementById("btn-call").textContent = `Колл ${va.call_amount}`;
        }
        document.getElementById("btn-raise").style.display = va.can_raise ? "inline-block" : "none";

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

        const btnStand = document.getElementById("btn-stand");
        btnStand.style.display = iAmSeated ? "inline-block" : "none";

        const btnRebuy = document.getElementById("btn-rebuy");
        if (iAmSeated && myChips === 0) {
            btnRebuy.classList.remove("hidden");
        } else {
            btnRebuy.classList.add("hidden");
        }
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

window.addEventListener("DOMContentLoaded", initWebSocket);
