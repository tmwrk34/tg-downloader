// RU / EN localization dictionary & UI helpers for Tavern Casino Mini App (v8)

export const I18N = {
    ru: {
        brand: "Холдем",
        casinoBrand: "Казино Таверны",
        pokerLobbyBrand: "Покер • Комнаты",
        rouletteBrand: "Европейская рулетка",
        backToHub: "← Хаб",
        backToLobby: "← Столы",
        pot: "Банк",
        connecting: "Соединение…",
        online: "Онлайн",
        reconnecting: "Переподкл…",
        noAccess: "Нет доступа",
        tgOnly: "Только Telegram",
        noTable: "Нет стола",
        error: "Ошибка",
        openViaTg: "Открой казино через /games или /poker в Telegram",
        noChat: "Не удалось определить чат",
        waitingPlayers: "Ожидание игроков…",
        tapReady: "Нажми «Готово», чтобы начать раздачу",
        sit: "Сесть",
        readyBadge: "✓ Готов",
        stack: (n) => `Стек: ${n} 🪙`,
        walletLabel: "Баланс",
        paydayCountdown: (tStr) => `Пейдей через ${tStr}`,
        paydayRule: (min) => `Если < ${min} 🪙 — пополнение раз в день`,
        paydayToast: (amt, min) => `🎁 Ежедневный пейдей! +${amt} 🪙 (баланс ${min} 🪙)`,
        chooseMode: "Выберите игру",
        modePokerTitle: "Техасский Холдем",
        modePokerDesc: "6-max столы, отдельные комнаты, блайнды и таймер",
        modeRouletteTitle: "Европейская Рулетка",
        modeRouletteDesc: "0–36 • Прямые 35:1, сплит, стрит, каре, дюжины",
        modeBlackjackTitle: "Блекджек 21",
        modeBlackjackDesc: "Против дилера • 3:2 за Blackjack, удвоение 2×",
        modeMinesTitle: "Мины 5×5",
        modeMinesDesc: "Открывай алмазы 💎, расти множитель и забирай куш",
        modeCrashTitle: "Краш Ракета",
        modeCrashDesc: "Множитель до 100× • Успей забрать до взрыва!",
        modePlinkoTitle: "Плинко 55×",
        modePlinkoDesc: "12 рядов пинов • Физика шариков и выбор риска",
        crashBrand: "Краш Ракета",
        crashAutoLabel: "Автовывод",
        crashAutoOff: "Выкл",
        crashLaunchBtn: (bet) => `Запуск (${bet} 🪙)`,
        crashCashoutBtn: (pot, mult) => `💰 Забрать ${pot} 🪙 (${mult.toFixed(2)}×)`,
        crashWin: (pay, m) => `🚀 Успели на ${m.toFixed(2)}×! Выплата ${pay} 🪙`,
        crashBoom: (m, bet) => `💥 Ракета взорвалась на ${m.toFixed(2)}× · −${bet} 🪙`,
        crashStatusIdle: "Нажми «Запуск» — забери куш до взрыва!",
        crashStatusFlying: "Ракета набирает высоту…",
        crashStatusBoom: (m) => `💥 CRASHED @ ${Number(m).toFixed(2)}×`,
        crashStatusWon: (m, cp) => `✅ Забрали @ ${Number(m).toFixed(2)}× (взрыв: ${Number(cp).toFixed(2)}×)`,
        plinkoBrand: "Плинко",
        plinkoRiskLabel: "Риск",
        plinkoRiskLow: "Низкий",
        plinkoRiskMed: "Средний",
        plinkoRiskHigh: "Высокий",
        plinkoDropBtn: (bet) => `Бросить шар (${bet} 🪙)`,
        bjBrand: "Блекджек 21",
        bjDealer: "Дилер",
        bjPlayer: "Вы",
        bjHit: "Ещё карту",
        bjStand: "Хватит",
        bjDouble: "2× Удвоить",
        bjDeal: (bet) => `Раздать (${bet} 🪙)`,
        bjResBlackjack: (pay) => `🔥 BLACKJACK 3:2! Выплата +${pay} 🪙`,
        bjResWin: (pay) => `🎉 Победа! Выплата ${pay} 🪙`,
        bjResPush: (bet) => `🤝 Ничья — ставка ${bet} 🪙 возвращена`,
        bjResBust: (bet) => `💥 Перебор (>21) · −${bet} 🪙`,
        bjResLose: (bet) => `Дилер выиграл · −${bet} 🪙`,
        minesBrand: "Мины 5×5",
        minesCountLabel: "Мины",
        minesCurrentMult: "Текущий",
        minesNextMult: "Следующий",
        minesStart: (bet, m) => `Старт (${bet} 🪙 · ${m} мин)`,
        minesPickTile: "Выберите клетку на поле…",
        minesCashout: (amt, mult) => `💎 Забрать ${amt} 🪙 (${mult.toFixed(2)}×)`,
        minesWin: (amt, mult) => `💎 Забрали ${amt} 🪙 (${mult.toFixed(2)}×)!`,
        minesBoom: (bet) => `💥 Бум! Мина · −${bet} 🪙`,
        playBtn: "Играть →",
        leaderboardTitle: "🏆 Рейтинг игроков",
        leaderboardEmpty: "Пока нет сыгранных партий — стань первым!",
        lbEarned: "Заработано",
        lbBalance: "Баланс",
        lbGames: (n) => `${n} игр`,
        pokerRoomsTitle: "Выберите стол",
        createRoomTitle: "Создать отдельный стол",
        roomNamePlaceholder: "Название стола (напр. VIP 1 на 1)",
        createRoomBtn: "＋ Создать и войти",
        joinRoomBtn: "Войти",
        mainRoomBadge: "Основной",
        customRoomBadge: "Отдельный",
        seatsCount: (s, m) => `${s}/${m} мест`,
        // Roulette
        rlBetModeStraight: "Число 35:1",
        rlBetModeSplit: "Сплит 17:1",
        rlBetModeStreet: "Стрит 11:1",
        rlBetModeCorner: "Каре 8:1",
        rlSplitHint: (n) => `Выбрано ${n} — тапни соседнее число для сплита`,
        rlTotalBet: "Ставка",
        rlSpin: "КРУТИТЬ",
        rlSpinning: "КРУТИТСЯ…",
        rlUndo: "Отмена",
        rlClear: "Сброс",
        rlRebet: "Повтор",
        rlDouble: "2×",
        rlZero: "ЗЕРО",
        rlRed: "КРАСНОЕ",
        rlBlack: "ЧЁРНОЕ",
        rlEven: "ЧЁТ",
        rlOdd: "НЕЧЁТ",
        rlWinToast: (num, pay, net) =>
            `🎉 Выпало ${num}! Выплата ${pay} 🪙 (${net >= 0 ? "+" : ""}${net})`,
        rlLoseToast: (num, bet) => `Выпало ${num}. Ставка −${bet} 🪙`,
        rlNoBets: "Поставьте хотя бы одну фишку на стол",
        rlNoFunds: "Недостаточно кредитов! Дождитесь ежедневного пейдея",
        rlHistoryEmpty: "История спинов пуста",
        rlDealerWaiting: "🎩 Дилер ждёт ставок…",
        rlDealerBetting: (sec) => `🎩 Приём ставок · ${sec}с`,
        rlDealerClosed: "🔒 Ставки закрыты! Шарик в игре…",
        rlReadyBtn: (r, n) => `✓ Готов (${r}/${n})`,
        rlReadyActiveBtn: (r, n) => `Готов ✓ (${r}/${n})`,
        rlSpectatorOutcome: (num) => `Выпало ${num} (вы не ставили в этом раунде)`,
        // Poker actions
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
        casinoBrand: "Tavern Casino",
        pokerLobbyBrand: "Poker • Rooms",
        rouletteBrand: "European Roulette",
        backToHub: "← Hub",
        backToLobby: "← Rooms",
        pot: "Pot",
        connecting: "Connecting…",
        online: "Online",
        reconnecting: "Reconnecting…",
        noAccess: "No access",
        tgOnly: "Telegram only",
        noTable: "No table",
        error: "Error",
        openViaTg: "Open Casino via /games or /poker in Telegram",
        noChat: "Could not resolve chat",
        waitingPlayers: "Waiting for players…",
        tapReady: "Tap «Ready» to start the hand",
        sit: "Sit",
        readyBadge: "✓ Ready",
        stack: (n) => `Stack: ${n} 🪙`,
        walletLabel: "Balance",
        paydayCountdown: (tStr) => `Payday in ${tStr}`,
        paydayRule: (min) => `If < ${min} 🪙 — daily top-up`,
        paydayToast: (amt, min) => `🎁 Daily Payday! +${amt} 🪙 (balance ${min} 🪙)`,
        chooseMode: "Choose a Game",
        modePokerTitle: "Texas Hold'em",
        modePokerDesc: "6-max tables, separate rooms, blinds & turn timer",
        modeRouletteTitle: "European Roulette",
        modeRouletteDesc: "0–36 • Straight 35:1, Split, Street, Corner, Dozens",
        modeBlackjackTitle: "Blackjack 21",
        modeBlackjackDesc: "Beat the dealer • 3:2 Blackjack, Hit, Stand, Double",
        modeMinesTitle: "Mines 5×5",
        modeMinesDesc: "Reveal diamonds 💎, build multiplier & cash out",
        modeCrashTitle: "Crash Rocket",
        modeCrashDesc: "Up to 100× curve • Cash out before explosion!",
        modePlinkoTitle: "Plinko 55×",
        modePlinkoDesc: "12-row pyramid • Live physics ball drops & risk",
        crashBrand: "Crash Rocket",
        crashAutoLabel: "Auto Cashout",
        crashAutoOff: "Off",
        crashLaunchBtn: (bet) => `Launch (${bet} 🪙)`,
        crashCashoutBtn: (pot, mult) => `💰 Cash Out ${pot} 🪙 (${mult.toFixed(2)}×)`,
        crashWin: (pay, m) => `🚀 Cashed out at ${m.toFixed(2)}×! Paid ${pay} 🪙`,
        crashBoom: (m, bet) => `💥 Crashed at ${m.toFixed(2)}× · −${bet} 🪙`,
        crashStatusIdle: "Press Launch — cash out before the crash!",
        crashStatusFlying: "Rocket climbing…",
        crashStatusBoom: (m) => `💥 CRASHED @ ${Number(m).toFixed(2)}×`,
        crashStatusWon: (m, cp) => `✅ Cashed @ ${Number(m).toFixed(2)}× (crash: ${Number(cp).toFixed(2)}×)`,
        plinkoBrand: "Plinko",
        plinkoRiskLabel: "Risk",
        plinkoRiskLow: "Low",
        plinkoRiskMed: "Medium",
        plinkoRiskHigh: "High",
        plinkoDropBtn: (bet) => `Drop Ball (${bet} 🪙)`,
        bjBrand: "Blackjack 21",
        bjDealer: "Dealer",
        bjPlayer: "You",
        bjHit: "Hit",
        bjStand: "Stand",
        bjDouble: "2× Double",
        bjDeal: (bet) => `Deal (${bet} 🪙)`,
        bjResBlackjack: (pay) => `🔥 BLACKJACK 3:2! Paid ${pay} 🪙`,
        bjResWin: (pay) => `🎉 You win! Paid ${pay} 🪙`,
        bjResPush: (bet) => `🤝 Push — ${bet} 🪙 returned`,
        bjResBust: (bet) => `💥 Bust (>21) · −${bet} 🪙`,
        bjResLose: (bet) => `Dealer wins · −${bet} 🪙`,
        minesBrand: "Mines 5×5",
        minesCountLabel: "Mines",
        minesCurrentMult: "Current",
        minesNextMult: "Next",
        minesStart: (bet, m) => `Start (${bet} 🪙 · ${m} mines)`,
        minesPickTile: "Tap a tile to reveal…",
        minesCashout: (amt, mult) => `💎 Cash Out ${amt} 🪙 (${mult.toFixed(2)}×)`,
        minesWin: (amt, mult) => `💎 Cashed out ${amt} 🪙 (${mult.toFixed(2)}×)!`,
        minesBoom: (bet) => `💥 Boom! Hit a mine · −${bet} 🪙`,
        playBtn: "Play →",
        leaderboardTitle: "🏆 Leaderboard",
        leaderboardEmpty: "No games played yet — be the first!",
        lbEarned: "Earned",
        lbBalance: "Balance",
        lbGames: (n) => `${n} games`,
        pokerRoomsTitle: "Select a Table",
        createRoomTitle: "Create Separate Table",
        roomNamePlaceholder: "Table name (e.g. VIP 1v1)",
        createRoomBtn: "＋ Create & Join",
        joinRoomBtn: "Join",
        mainRoomBadge: "Main",
        customRoomBadge: "Private",
        seatsCount: (s, m) => `${s}/${m} seats`,
        // Roulette
        rlBetModeStraight: "Straight 35:1",
        rlBetModeSplit: "Split 17:1",
        rlBetModeStreet: "Street 11:1",
        rlBetModeCorner: "Corner 8:1",
        rlSplitHint: (n) => `Selected ${n} — tap an adjacent number for Split`,
        rlTotalBet: "Bet",
        rlSpin: "SPIN",
        rlSpinning: "SPINNING…",
        rlUndo: "Undo",
        rlClear: "Clear",
        rlRebet: "Rebet",
        rlDouble: "2×",
        rlZero: "ZERO",
        rlRed: "RED",
        rlBlack: "BLACK",
        rlEven: "EVEN",
        rlOdd: "ODD",
        rlWinToast: (num, pay, net) =>
            `🎉 Landed on ${num}! Paid ${pay} 🪙 (${net >= 0 ? "+" : ""}${net})`,
        rlLoseToast: (num, bet) => `Landed on ${num}. Bet −${bet} 🪙`,
        rlNoBets: "Place at least one chip on the table",
        rlNoFunds: "Not enough credits! Wait for daily payday",
        rlHistoryEmpty: "No spins yet",
        rlDealerWaiting: "🎩 Dealer waiting for bets…",
        rlDealerBetting: (sec) => `🎩 Betting open · ${sec}s`,
        rlDealerClosed: "🔒 No more bets! Ball in play…",
        rlReadyBtn: (r, n) => `✓ Ready (${r}/${n})`,
        rlReadyActiveBtn: (r, n) => `Ready ✓ (${r}/${n})`,
        rlSpectatorOutcome: (num) => `Landed on ${num} (no bet placed this round)`,
        // Poker actions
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
    document.querySelectorAll(".lang-toggle").forEach((btn) => {
        btn.textContent = currentLang.toUpperCase();
    });

    const setText = (id, text) => {
        const el = document.getElementById(id);
        if (el) el.textContent = text;
    };

    // Casino Hub
    setText("hub-brand-title", t("casinoBrand"));
    setText("hub-wallet-label", t("walletLabel"));
    setText("hub-modes-title", t("chooseMode"));
    setText("mode-poker-title", t("modePokerTitle"));
    setText("mode-poker-desc", t("modePokerDesc"));
    setText("mode-poker-cta", t("playBtn"));
    setText("mode-roulette-title", t("modeRouletteTitle"));
    setText("mode-roulette-desc", t("modeRouletteDesc"));
    setText("mode-roulette-cta", t("playBtn"));
    setText("mode-bj-title", t("modeBlackjackTitle"));
    setText("mode-bj-desc", t("modeBlackjackDesc"));
    setText("mode-bj-cta", t("playBtn"));
    setText("mode-mines-title", t("modeMinesTitle"));
    setText("mode-mines-desc", t("modeMinesDesc"));
    setText("mode-mines-cta", t("playBtn"));
    setText("mode-crash-title", t("modeCrashTitle"));
    setText("mode-crash-desc", t("modeCrashDesc"));
    setText("mode-crash-cta", t("playBtn"));
    setText("mode-plinko-title", t("modePlinkoTitle"));
    setText("mode-plinko-desc", t("modePlinkoDesc"));
    setText("mode-plinko-cta", t("playBtn"));
    setText("hub-leaderboard-title", t("leaderboardTitle"));

    // Crash
    setText("crash-brand-title", t("crashBrand"));
    setText("crash-back-btn", t("backToHub"));
    setText("crash-auto-label", t("crashAutoLabel"));
    setText("crash-auto-off", t("crashAutoOff"));

    // Plinko
    setText("plinko-brand-title", t("plinkoBrand"));
    setText("plinko-back-btn", t("backToHub"));
    setText("plinko-risk-label", t("plinkoRiskLabel"));
    setText("plinko-risk-low", t("plinkoRiskLow"));
    setText("plinko-risk-med", t("plinkoRiskMed"));
    setText("plinko-risk-high", t("plinkoRiskHigh"));

    // Blackjack
    setText("bj-brand-title", t("bjBrand"));
    setText("bj-back-btn", t("backToHub"));
    setText("bj-dealer-label", t("bjDealer"));
    setText("bj-player-label", t("bjPlayer"));
    setText("bj-btn-hit", t("bjHit"));
    setText("bj-btn-stand", t("bjStand"));
    setText("bj-btn-double", t("bjDouble"));

    // Mines
    setText("mines-brand-title", t("minesBrand"));
    setText("mines-back-btn", t("backToHub"));
    setText("mines-count-label", t("minesCountLabel"));
    setText("mines-cur-label", t("minesCurrentMult"));
    setText("mines-next-label", t("minesNextMult"));

    // Poker Lobby
    setText("lobby-brand-title", t("pokerLobbyBrand"));
    setText("lobby-back-btn", t("backToHub"));
    setText("lobby-rooms-title", t("pokerRoomsTitle"));
    setText("lobby-create-title", t("createRoomTitle"));
    setText("lobby-create-btn", t("createRoomBtn"));
    const roomInput = document.getElementById("new-room-name");
    if (roomInput) roomInput.placeholder = t("roomNamePlaceholder");

    // Poker Table
    setText("poker-back-btn", t("backToLobby"));
    setText("pot-label", t("pot"));
    setText("btn-fold", t("btnFold"));
    setText("btn-check", t("btnCheck"));
    setText("btn-raise", t("btnRaise"));
    setText("raise-title", t("raiseTo"));
    setText("btn-raise-cancel", t("cancel"));
    setText("btn-rebuy", t("btnRebuy"));
    setText("btn-stand", t("btnStand"));

    // Roulette
    setText("rl-brand-title", t("rouletteBrand"));
    setText("rl-back-btn", t("backToHub"));
    setText("rl-mode-straight", t("rlBetModeStraight"));
    setText("rl-mode-split", t("rlBetModeSplit"));
    setText("rl-mode-street", t("rlBetModeStreet"));
    setText("rl-mode-corner", t("rlBetModeCorner"));
    setText("rl-total-label", t("rlTotalBet"));
    setText("rl-btn-undo", t("rlUndo"));
    setText("rl-btn-clear", t("rlClear"));
    setText("rl-btn-rebet", t("rlRebet"));
    setText("rl-btn-double", t("rlDouble"));
    setText("rl-out-even", t("rlEven"));
    setText("rl-out-odd", t("rlOdd"));
    setText("rl-out-red", t("rlRed"));
    setText("rl-out-black", t("rlBlack"));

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
