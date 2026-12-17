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
        btnRaiseConfirm: (n) => `Рейз ${n} 🪙`,
        btnAllInConfirm: (n) => `🔥 ALL-IN ${n} 🪙`,
        raiseTo: "Рейз до",
        cancel: "Отмена",
        stageLabels: {
            preflop: "ПРЕФЛОП",
            flop: "ФЛОП",
            turn: "ТЁРН",
            river: "РИВЕР",
            showdown: "ШОУДАУН",
            ended: "ИТОГИ",
        },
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
        btnRaiseConfirm: (n) => `Raise ${n} 🪙`,
        btnAllInConfirm: (n) => `🔥 ALL-IN ${n} 🪙`,
        raiseTo: "Raise to",
        cancel: "Cancel",
        stageLabels: {
            preflop: "PREFLOP",
            flop: "FLOP",
            turn: "TURN",
            river: "RIVER",
            showdown: "SHOWDOWN",
            ended: "SHOWDOWN",
        },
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
    setText("raise-title", t("raiseTo"));
    setText("btn-raise-cancel", t("cancel"));
    setText("btn-rebuy", t("btnRebuy"));
    setText("btn-stand", t("btnStand"));

    setStatusBadge(lastStatusKey, lastStatusCls);
    if (currentTable && currentTable.viewer_actions?.is_my_turn) {
        updateRaiseDisplay();
    }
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

// Animation diff state
let prevState = {
    stage: null,
    pot: 0,
    communityCount: 0,
    myCardsKey: "",
    winnersKey: "",
    wasMyTurn: false,
    seats: {},
};
let stageBannerTimer = null;
let potAnimFrame = null;
let turnTimerInterval = null;
let activeTurnDeadlineMs = null;
let activeTurnTotalSec = 45;
let activeTurnSeatIdx = null;
let warnedLowTime = false;

function stopTurnTimerLoop() {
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

    if (
        !warnedLowTime &&
        remSec <= 5 &&
        remSec > 0 &&
        currentTable?.viewer_actions?.is_my_turn
    ) {
        warnedLowTime = true;
        haptic("notify", "warning");
    }
}

function syncTurnTimer(data) {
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

function haptic(type, style = "light") {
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

function spawnFlyingChip(fromEl, toEl, delayMs = 0) {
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

function spawnWinnerConfetti(targetEl) {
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

function showStageBanner(stage) {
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

function animatePotCounter(fromVal, toVal) {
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
    const potPillEl = document.getElementById("pot-pill");

    // 1. Header blinds, pot & action feed
    if (data.small_blind && data.big_blind) {
        document.getElementById("blind-info").textContent =
            `${data.small_blind} / ${data.big_blind}`;
    }
    const newPot = data.pot ?? 0;
    animatePotCounter(prevState.pot, newPot);
    document.getElementById("action-summary").textContent = data.last_action || t("tapReady");

    // Stage transition flash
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

    // 2. Community Cards (animate only newly dealt cards)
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

    // 3. Winner user IDs & celebration banner
    const winners = data.winners || [];
    const winnerIds = new Set(winners.map((w) => w.user_id));
    const winnersKey = winners.map((w) => `${w.user_id}:${w.amount_won}`).join("|");
    const winnerBanner = document.getElementById("winner-banner");
    if (winnerBanner) {
        if (winners.length > 0 && (data.stage === "ended" || data.stage === "showdown")) {
            const summary = winners
                .map((w) => `🏆 ${w.display_name} +${w.amount_won} 🪙`)
                .join("  •  ");
            winnerBanner.textContent = summary;
            winnerBanner.classList.remove("hidden");
        } else {
            winnerBanner.classList.add("hidden");
        }
    }

    // 4. Render 6 Seats + track animations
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

    // Winner celebration FX (chips flying from pot -> winner + confetti)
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

    // 5. Render My Hole Cards (animate when freshly dealt), Hand Rank & Stack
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

    // Commit animation diff snapshot & sync live countdown timer
    syncTurnTimer(data);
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

function getRaisePresetValues() {
    if (!currentTable || !currentTable.viewer_actions) return null;
    const va = currentTable.viewer_actions;
    const minR = Math.min(va.min_raise, va.max_raise);
    const maxR = Math.max(va.min_raise, va.max_raise);
    const pot = currentTable.pot || 0;
    const highest = currentTable.highest_bet || currentTable.big_blind || 20;
    const clamp = (v) => Math.min(maxR, Math.max(minR, Math.round(v)));
    return {
        min: minR,
        "2x": clamp(highest * 2),
        half_pot: clamp(highest + Math.floor(pot / 2)),
        pot: clamp(highest + pot),
        allin: maxR,
        minR,
        maxR,
    };
}

function syncRaiseControls(va, data) {
    const slider = document.getElementById("raise-slider");
    const minR = Math.min(va.min_raise, va.max_raise);
    const maxR = Math.max(va.min_raise, va.max_raise);
    const step = Math.max(1, data.small_blind || 10);

    const prevMin = Number(slider.min);
    const prevMax = Number(slider.max);
    slider.min = minR;
    slider.max = maxR;
    slider.step = step;

    if (prevMin !== minR || prevMax !== maxR || Number(slider.value) < minR || Number(slider.value) > maxR) {
        slider.value = minR;
    }

    const minLbl = document.getElementById("raise-min-label");
    const maxLbl = document.getElementById("raise-max-label");
    if (minLbl) minLbl.textContent = `${minR} 🪙`;
    if (maxLbl) maxLbl.textContent = `${maxR} 🪙`;

    const presets = getRaisePresetValues();
    if (presets) {
        const setSub = (id, v) => {
            const el = document.getElementById(id);
            if (el) el.textContent = v;
        };
        setSub("preset-min-val", presets.min);
        setSub("preset-2x-val", presets["2x"]);
        setSub("preset-half-val", presets.half_pot);
        setSub("preset-pot-val", presets.pot);
        setSub("preset-allin-val", presets.allin);
    }

    updateRaiseDisplay();
}

function toggleRaiseSlider() {
    const panel = document.getElementById("raise-panel");
    const isOpening = panel.classList.contains("hidden");
    panel.classList.toggle("hidden");
    if (isOpening) {
        haptic("select");
        updateRaiseDisplay();
    }
}

function closeRaisePanel() {
    document.getElementById("raise-panel").classList.add("hidden");
}

function stepRaise(direction) {
    const slider = document.getElementById("raise-slider");
    const bb = currentTable?.big_blind || 20;
    const minR = Number(slider.min);
    const maxR = Number(slider.max);
    const cur = Number(slider.value);
    const next = Math.min(maxR, Math.max(minR, cur + direction * bb));
    if (next !== cur) {
        slider.value = next;
        haptic("select");
        updateRaiseDisplay();
    }
}

function updateRaiseDisplay() {
    const slider = document.getElementById("raise-slider");
    if (!slider) return;
    const val = Number(slider.value);
    const minR = Number(slider.min);
    const maxR = Number(slider.max);
    const pct = maxR > minR ? ((val - minR) / (maxR - minR)) * 100 : 100;
    slider.style.setProperty("--slider-pct", `${pct.toFixed(1)}%`);

    document.getElementById("raise-val").textContent = val;

    const bb = currentTable?.big_blind || 20;
    const bbBadge = document.getElementById("raise-bb-badge");
    if (bbBadge && bb > 0) {
        const ratio = val / bb;
        bbBadge.textContent = `${Number.isInteger(ratio) ? ratio : ratio.toFixed(1)} BB`;
    }

    const decBtn = document.getElementById("btn-raise-dec");
    const incBtn = document.getElementById("btn-raise-inc");
    if (decBtn) decBtn.disabled = val <= minR;
    if (incBtn) incBtn.disabled = val >= maxR;

    const isAllIn = val >= maxR;
    const confirmBtn = document.getElementById("btn-raise-confirm");
    if (confirmBtn) {
        confirmBtn.textContent = isAllIn ? t("btnAllInConfirm", val) : t("btnRaiseConfirm", val);
        confirmBtn.classList.toggle("is-allin", isAllIn);
    }

    const presets = getRaisePresetValues();
    if (presets) {
        document.querySelectorAll(".chip-btn[data-preset]").forEach((btn) => {
            const key = btn.getAttribute("data-preset");
            btn.classList.toggle("active", presets[key] === val);
        });
    }
}

function setRaisePreset(preset) {
    const presets = getRaisePresetValues();
    if (!presets || presets[preset] === undefined) return;
    const slider = document.getElementById("raise-slider");
    slider.value = presets[preset];
    haptic("select");
    updateRaiseDisplay();
}

function sendRaise() {
    const val = parseInt(document.getElementById("raise-slider").value, 10);
    haptic("impact", "medium");
    sendAction("raise", val);
    closeRaisePanel();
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
