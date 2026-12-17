// Casino Hub, Shared Wallet + Daily Payday, Leaderboard, and Poker Room Lobby (v8)

import { t } from "./i18n.js?v=13";

let deps = {
    getInitData: () => "",
    getChatId: () => null,
    showNotice: () => {},
    onJoinPokerRoom: () => {},
    onBalanceUpdate: () => {},
};

let currentProfile = null;
let currentLeaderboard = [];
let currentRooms = [];
let paydaySecondsLeft = 0;
let paydayTicker = null;
let selectedBlinds = { sb: 10, bb: 20 };

function escapeHtml(str) {
    return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

function formatHMS(totalSec) {
    const s = Math.max(0, Math.floor(totalSec));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    return [h, m, sec].map((v) => String(v).padStart(2, "0")).join(":");
}

export function initHubController(injected) {
    deps = { ...deps, ...injected };
}

export function getWalletBalance() {
    return currentProfile ? currentProfile.balance : 0;
}

export function setLocalWalletBalance(balance) {
    if (!currentProfile) {
        currentProfile = { balance, starting_min: 1000 };
    } else {
        currentProfile.balance = balance;
    }
    syncWalletBadges(balance);
    deps.onBalanceUpdate(balance);
}

export function syncWalletBadges(balance) {
    const formatted = Number(balance || 0).toLocaleString("ru-RU");
    document.querySelectorAll(".wallet-amount").forEach((el) => {
        el.textContent = formatted;
    });
}

function startPaydayCountdown(seconds) {
    paydaySecondsLeft = Math.max(0, Number(seconds || 0));
    if (paydayTicker) clearInterval(paydayTicker);
    const renderTick = () => {
        const el = document.getElementById("hub-payday-timer");
        if (el) {
            el.textContent = t("paydayCountdown", formatHMS(paydaySecondsLeft));
        }
        const ruleEl = document.getElementById("hub-payday-rule");
        if (ruleEl) {
            ruleEl.textContent = t("paydayRule", currentProfile?.starting_min || 1000);
        }
    };
    renderTick();
    paydayTicker = setInterval(() => {
        if (paydaySecondsLeft > 0) paydaySecondsLeft -= 1;
        renderTick();
    }, 1000);
}

export async function loadCasinoProfile() {
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    if (!initData) return null;

    const qs = new URLSearchParams({ init_data: initData });
    if (chatId) qs.set("chat_id", String(chatId));

    try {
        const resp = await fetch(`/api/casino/profile?${qs.toString()}`);
        if (!resp.ok) return null;
        const data = await resp.json();
        currentProfile = data.profile;
        syncWalletBadges(currentProfile.balance);
        deps.onBalanceUpdate(currentProfile.balance);
        startPaydayCountdown(currentProfile.next_payday_seconds);

        const pokerMeta = document.getElementById("mode-poker-meta");
        if (pokerMeta) {
            pokerMeta.textContent = `${data.poker_rooms_count || 1} • ${data.poker_players_count || 0} 👥`;
        }
        const rlMeta = document.getElementById("mode-roulette-meta");
        if (rlMeta) {
            rlMeta.textContent =
                data.roulette_players_count > 0 ? `${data.roulette_players_count} 👥` : "35:1";
        }

        const profitEl = document.getElementById("hub-my-profit");
        if (profitEl) {
            const p = Number(currentProfile.net_profit || 0);
            profitEl.textContent = `${p >= 0 ? "+" : ""}${p} 🪙`;
            profitEl.className = `hub-stat-val ${p >= 0 ? "pos" : "neg"}`;
        }

        if (currentProfile.payday_granted && currentProfile.payday_amount > 0) {
            deps.showNotice(
                t("paydayToast", currentProfile.payday_amount, currentProfile.starting_min),
                true
            );
        }
        return data;
    } catch (_) {
        return null;
    }
}

export async function loadLeaderboard() {
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    if (!initData) return;

    const qs = new URLSearchParams({ init_data: initData });
    if (chatId) qs.set("chat_id", String(chatId));

    try {
        const resp = await fetch(`/api/casino/leaderboard?${qs.toString()}`);
        if (!resp.ok) return;
        const data = await resp.json();
        currentLeaderboard = data.leaderboard || [];
        renderLeaderboard();
    } catch (_) {}
}

export function renderLeaderboard() {
    const list = document.getElementById("hub-leaderboard-list");
    if (!list) return;

    if (!currentLeaderboard.length) {
        list.innerHTML = `<div class="lb-empty">${escapeHtml(t("leaderboardEmpty"))}</div>`;
        return;
    }

    const medals = { 1: "🥇", 2: "🥈", 3: "🥉" };
    list.innerHTML = currentLeaderboard
        .map((row) => {
            const medal = medals[row.rank] || `#${row.rank}`;
            const profit = Number(row.net_profit || 0);
            const profitStr = `${profit >= 0 ? "+" : ""}${profit}`;
            const profitCls = profit > 0 ? "pos" : profit < 0 ? "neg" : "flat";
            const isMe = currentProfile && row.user_id === currentProfile.user_id;
            return `
                <div class="lb-row ${isMe ? "is-me" : ""}">
                    <div class="lb-rank">${medal}</div>
                    <div class="lb-info">
                        <div class="lb-name">${escapeHtml(row.display_name)}</div>
                        <div class="lb-sub">${escapeHtml(t("lbGames", row.games_played))} · ${escapeHtml(t("lbBalance"))}: ${row.balance} 🪙</div>
                    </div>
                    <div class="lb-profit ${profitCls}">
                        <span class="lb-profit-num">${profitStr} 🪙</span>
                        <span class="lb-profit-lbl">${escapeHtml(t("lbEarned"))}</span>
                    </div>
                </div>
            `;
        })
        .join("");
}

export async function loadPokerRooms() {
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    if (!initData) return;

    const qs = new URLSearchParams({ init_data: initData });
    if (chatId) qs.set("chat_id", String(chatId));

    try {
        const resp = await fetch(`/api/poker/rooms?${qs.toString()}`);
        if (!resp.ok) return;
        const data = await resp.json();
        currentRooms = data.rooms || [];
        renderPokerRooms();
    } catch (_) {}
}

export function renderPokerRooms() {
    const container = document.getElementById("poker-rooms-list");
    if (!container) return;

    if (!currentRooms.length) {
        container.innerHTML = `<div class="lb-empty">${escapeHtml(t("waitingPlayers"))}</div>`;
        return;
    }

    container.innerHTML = currentRooms
        .map((room) => {
            const badge = room.is_main ? t("mainRoomBadge") : t("customRoomBadge");
            const badgeCls = room.is_main ? "main" : "custom";
            const playersLine =
                room.players && room.players.length > 0
                    ? room.players.map(escapeHtml).join(", ")
                    : escapeHtml(t("waitingPlayers"));
            const safeRoomId = escapeHtml(room.room_id).replace(/'/g, "&#39;");
            return `
                <div class="room-card" onclick="joinPokerRoom('${safeRoomId}')">
                    <div class="room-card-top">
                        <div class="room-name-wrap">
                            <span class="room-name">${escapeHtml(room.name)}</span>
                            <span class="room-badge ${badgeCls}">${escapeHtml(badge)}</span>
                        </div>
                        <span class="room-blinds">${room.small_blind}/${room.big_blind}</span>
                    </div>
                    <div class="room-card-bottom">
                        <div class="room-players">${playersLine}</div>
                        <div class="room-meta">
                            <span class="room-seats">${escapeHtml(t("seatsCount", room.seated, room.max_seats))}</span>
                            <span class="room-join-pill">${escapeHtml(t("joinRoomBtn"))} →</span>
                        </div>
                    </div>
                </div>
            `;
        })
        .join("");
}

export function selectBlindsPreset(sb, bb) {
    selectedBlinds = { sb, bb };
    document.querySelectorAll(".blinds-pill").forEach((btn) => {
        const isMatch = Number(btn.dataset.sb) === sb && Number(btn.dataset.bb) === bb;
        btn.classList.toggle("active", isMatch);
    });
}

export async function createCustomPokerRoom() {
    const initData = deps.getInitData();
    const chatId = deps.getChatId();
    const input = document.getElementById("new-room-name");
    const name = input ? input.value.trim() : "";

    try {
        const resp = await fetch("/api/poker/rooms", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": initData,
            },
            body: JSON.stringify({
                chat_id: chatId,
                name,
                small_blind: selectedBlinds.sb,
                big_blind: selectedBlinds.bb,
            }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            deps.showNotice(data.error || t("error"), false);
            return;
        }
        if (input) input.value = "";
        await loadPokerRooms();
        if (data.room?.room_id) {
            deps.onJoinPokerRoom(data.room.room_id, data.room.name);
        }
    } catch (_) {
        deps.showNotice(t("error"), false);
    }
}

export function rerenderHubTranslations() {
    renderLeaderboard();
    renderPokerRooms();
    if (currentProfile) {
        startPaydayCountdown(paydaySecondsLeft);
    }
}
