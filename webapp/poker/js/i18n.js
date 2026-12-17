// RU / EN localization dictionary & UI helpers for Poker Mini App (v7)

export const I18N = {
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
        btnReady: (r, tot) => `✓ Готово (${r}/${tot})`,
        btnReadyActive: (r, tot) => `Готов ✓ (${r}/${tot})`,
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
        btnReady: (r, tot) => `✓ Ready (${r}/${tot})`,
        btnReadyActive: (r, tot) => `Ready ✓ (${r}/${tot})`,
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

export function getLang() {
    return currentLang;
}

export function t(key, ...args) {
    const dict = I18N[currentLang] || I18N.ru;
    const val = dict[key];
    return typeof val === "function" ? val(...args) : val ?? key;
}

export function setStatusBadge(keyOrText, cls) {
    lastStatusKey = keyOrText;
    lastStatusCls = cls || "";
    const pill = document.getElementById("connection-status");
    if (!pill) return;
    const label = pill.querySelector(".conn-label");
    const dict = I18N[currentLang] || I18N.ru;
    const text = dict[keyOrText] || keyOrText;
    if (label) label.textContent = text;
    pill.className = `conn-pill ${lastStatusCls}`.trim();
}

export function applyStaticTranslations(onAfterApply) {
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
    if (typeof onAfterApply === "function") {
        onAfterApply();
    }
}

export function toggleLanguage(onAfterToggle) {
    currentLang = currentLang === "ru" ? "en" : "ru";
    try {
        localStorage.setItem("poker_lang", currentLang);
    } catch (_) {}
    applyStaticTranslations(onAfterToggle);
}
