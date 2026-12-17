// Plinko Pyramid (12-Row) 60 FPS Canvas Physics Client Module (v12)

import { haptic } from "./fx.js?v=13";
import { t } from "./i18n.js?v=13";

const PLINKO_ROWS = 12;
const MULTIPLIERS = {
    low: [5.6, 2.1, 1.4, 1.1, 1.0, 0.7, 0.5, 0.7, 1.0, 1.1, 1.4, 2.1, 5.6],
    medium: [18.0, 5.0, 2.4, 1.4, 0.9, 0.5, 0.3, 0.5, 0.9, 1.4, 2.4, 5.0, 18.0],
    high: [55.0, 14.0, 4.5, 1.8, 0.6, 0.3, 0.2, 0.3, 0.6, 1.8, 4.5, 14.0, 55.0],
};

let deps = {
    getInitData: () => "",
    getChatId: () => null,
    getBalance: () => 0,
    setBalance: () => {},
    showNotice: () => {},
    onDropComplete: () => {},
};

let plinkoBet = 25;
let plinkoRisk = "medium"; // low | medium | high
let activeBalls = [];
let pegFlashes = new Map(); // "r,c" -> intensity 0..1
let bucketBounce = new Array(13).fill(0); // 0..1 spring depression
let floatingTexts = [];
let animFrame = null;

export function initPlinkoController(injected) {
    deps = { ...deps, ...injected };
    renderPlinkoBuckets();
    renderPlinkoUI();
    drawPlinkoCanvas();
}

export function stopPlinkoLoop() {
    if (animFrame) {
        cancelAnimationFrame(animFrame);
        animFrame = null;
    }
}

export function setPlinkoBet(val) {
    plinkoBet = Number(val);
    haptic("select");
    document.querySelectorAll(".plinko-chip-btn").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.bet) === plinkoBet);
    });
    renderPlinkoUI();
}

export function setPlinkoRisk(risk) {
    plinkoRisk = risk;
    haptic("select");
    document.querySelectorAll(".plinko-risk-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.risk === plinkoRisk);
    });
    renderPlinkoBuckets();
}

export function renderPlinkoBuckets() {
    const row = document.getElementById("plinko-buckets");
    if (!row) return;
    const mults = MULTIPLIERS[plinkoRisk] || MULTIPLIERS.medium;
    row.innerHTML = mults
        .map((m, idx) => {
            const cls = m >= 10 ? "mega" : m >= 2 ? "hot" : m >= 1 ? "mid" : "low";
            const txt = m >= 10 ? `${m}×` : `${m}`;
            return `<div id="plinko-bkt-${idx}" class="plinko-bkt ${cls}">${txt}</div>`;
        })
        .join("");
}

export async function dropPlinko() {
    if (plinkoBet > deps.getBalance()) {
        deps.showNotice(t("rlNoFunds"), false);
        return;
    }
    haptic("impact", "light");
    // Optimistically reflect wager immediately so spam-dropping feels instant
    deps.setBalance(Math.max(0, deps.getBalance() - plinkoBet));

    try {
        const resp = await fetch("/api/plinko/drop", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": deps.getInitData(),
            },
            body: JSON.stringify({
                chat_id: deps.getChatId(),
                bet: plinkoBet,
                risk: plinkoRisk,
            }),
        });
        const data = await resp.json();
        if (!resp.ok) {
            deps.showNotice(data.error || t("error"), false);
            return;
        }

        spawnPhysicsBall(data);
    } catch (_) {
        deps.showNotice(t("error"), false);
    }
}

function spawnPhysicsBall(dropData) {
    // Build exact peg-to-peg waypoint coordinates in normalized [0..1] space
    const path = dropData.path || [];
    const waypoints = [{ row: -1, col: 0 }];
    let rightCount = 0;
    for (let r = 0; r < PLINKO_ROWS; r++) {
        waypoints.push({ row: r, col: rightCount });
        rightCount += path[r] ? 1 : 0;
    }
    waypoints.push({ row: PLINKO_ROWS, col: rightCount });

    activeBalls.push({
        waypoints,
        stepIdx: 0,
        stepT: 0,
        stepDuration: 118, // ms per peg hop
        jitterX: (Math.random() - 0.5) * 0.008,
        result: dropData,
        lastTime: performance.now(),
    });

    if (!animFrame) {
        animFrame = requestAnimationFrame(tickPlinko);
    }
}

function getPegCoords(row, col, w, h) {
    const topPad = 24;
    const botPad = 14;
    const usableH = h - topPad - botPad;
    const rowStepY = usableH / (PLINKO_ROWS + 1);
    const maxCols = PLINKO_ROWS + 2;
    const colGap = (w - 28) / maxCols;

    if (row < 0) {
        return { x: w / 2, y: topPad - 10 };
    }
    if (row >= PLINKO_ROWS) {
        // Bucket landing center (13 buckets)
        const bucketW = (w - 16) / 13;
        return { x: 8 + bucketW * (col + 0.5), y: h - 4 };
    }
    // Row r has (r + 3) pegs centered horizontally; ball passes through (r + 1) slots
    const y = topPad + (row + 1) * rowStepY;
    const x = w / 2 + (col - row / 2) * colGap;
    return { x, y };
}

function tickPlinko(now) {
    const canvas = document.getElementById("plinko-canvas");
    const w = canvas?.clientWidth || 320;
    const h = canvas?.clientHeight || 280;

    const remaining = [];
    for (const ball of activeBalls) {
        const dt = Math.min(40, now - ball.lastTime);
        ball.lastTime = now;
        ball.stepT += dt / ball.stepDuration;

        if (ball.stepT >= 1) {
            ball.stepT -= 1;
            ball.stepIdx += 1;
            const wp = ball.waypoints[ball.stepIdx];
            if (wp && wp.row >= 0 && wp.row < PLINKO_ROWS) {
                pegFlashes.set(`${wp.row},${wp.col}`, 1.0);
            }
        }

        if (ball.stepIdx >= ball.waypoints.length - 1) {
            onBallLanded(ball.result, w, h);
        } else {
            remaining.push(ball);
        }
    }
    activeBalls = remaining;

    // Decay peg flashes & bucket springs
    for (const [k, v] of pegFlashes.entries()) {
        if (v <= 0.04) pegFlashes.delete(k);
        else pegFlashes.set(k, v - 0.06);
    }
    for (let i = 0; i < bucketBounce.length; i++) {
        if (bucketBounce[i] > 0) bucketBounce[i] = Math.max(0, bucketBounce[i] - 0.08);
    }
    floatingTexts.forEach((ft) => {
        ft.y -= 0.7;
        ft.alpha -= 0.024;
    });
    floatingTexts = floatingTexts.filter((ft) => ft.alpha > 0);

    drawPlinkoCanvas();

    if (activeBalls.length > 0 || pegFlashes.size > 0 || floatingTexts.length > 0) {
        animFrame = requestAnimationFrame(tickPlinko);
    } else {
        animFrame = null;
    }
}

function onBallLanded(res, w, h) {
    if (typeof res.balance === "number") deps.setBalance(res.balance);
    const bIdx = res.bucket;
    bucketBounce[bIdx] = 1.0;
    const bEl = document.getElementById(`plinko-bkt-${bIdx}`);
    if (bEl) {
        bEl.classList.remove("hit");
        void bEl.offsetWidth;
        bEl.classList.add("hit");
    }

    const pos = getPegCoords(PLINKO_ROWS, bIdx, w, h);
    const isWin = res.multiplier >= 1.0;
    floatingTexts.push({
        x: pos.x,
        y: h - 22,
        text: isWin ? `+${res.payout} 🪙 (${res.multiplier}×)` : `${res.multiplier}×`,
        color: res.multiplier >= 5 ? "#fde047" : isWin ? "#4ade80" : "#fda4af",
        alpha: 1.0,
    });

    if (res.multiplier >= 5) {
        haptic("notify", "success");
    } else if (isWin) {
        haptic("impact", "light");
    }
    deps.onDropComplete();
}

export function drawPlinkoCanvas() {
    const canvas = document.getElementById("plinko-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth || 320;
    const h = canvas.clientHeight || 280;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
    }

    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    // Draw 12 rows of golden pegs
    for (let r = 0; r < PLINKO_ROWS; r++) {
        for (let c = 0; c <= r; c++) {
            const { x, y } = getPegCoords(r, c, w, h);
            const flash = pegFlashes.get(`${r},${c}`) || 0;
            if (flash > 0) {
                ctx.beginPath();
                ctx.arc(x, y, 4 + flash * 8, 0, Math.PI * 2);
                ctx.fillStyle = `rgba(253, 224, 71, ${flash * 0.45})`;
                ctx.fill();
            }
            ctx.beginPath();
            ctx.arc(x, y, 3.1, 0, Math.PI * 2);
            ctx.fillStyle = flash > 0 ? "#fef08a" : "#d4af37";
            ctx.fill();
        }
    }

    // Draw active bouncing balls with parabolic arc between pegs
    for (const ball of activeBalls) {
        const p0 = ball.waypoints[ball.stepIdx];
        const p1 = ball.waypoints[ball.stepIdx + 1];
        if (!p0 || !p1) continue;
        const c0 = getPegCoords(p0.row, p0.col, w, h);
        const c1 = getPegCoords(p1.row, p1.col, w, h);
        const u = ball.stepT;
        const x = c0.x + (c1.x - c0.x) * u + ball.jitterX * w;
        // Parabolic bounce lift
        const bounceArc = Math.sin(u * Math.PI) * 7.5;
        const y = c0.y + (c1.y - c0.y) * (u * u) - bounceArc;

        ctx.beginPath();
        ctx.arc(x, y, 6.2, 0, Math.PI * 2);
        const g = ctx.createRadialGradient(x - 2, y - 2, 1, x, y, 6.2);
        g.addColorStop(0, "#ffffff");
        g.addColorStop(0.55, "#fde047");
        g.addColorStop(1, "#d97706");
        ctx.fillStyle = g;
        ctx.shadowColor = "rgba(253, 224, 71, 0.7)";
        ctx.shadowBlur = 8;
        ctx.fill();
        ctx.shadowBlur = 0;
    }

    // Floating win text
    for (const ft of floatingTexts) {
        ctx.globalAlpha = Math.max(0, ft.alpha);
        ctx.font = "800 12px -apple-system, sans-serif";
        ctx.textAlign = "center";
        ctx.fillStyle = ft.color;
        ctx.fillText(ft.text, Math.max(46, Math.min(w - 46, ft.x)), ft.y);
    }
    ctx.globalAlpha = 1;
    ctx.restore();
}

export function renderPlinkoUI() {
    const btn = document.getElementById("plinko-drop-btn");
    if (btn) {
        btn.textContent = `🔻 ${t("plinkoDropBtn", plinkoBet)}`;
    }
}
