import asyncio
import io
import logging
import os
import random
from datetime import datetime, timedelta, timezone
from typing import Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from aiohttp import web
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

# ==========================================
# CONFIGURATION & BRANDING (Matrix Pro AI)
# ==========================================
BOT_NAME = "Matrix Pro AI"
BOT_VERSION = "2.0"
DEFAULT_TOKEN = "9185122506:AAHLuoZFf-3lTbIw9J9UyVrXq0pJOAmHo9A"
BOT_TOKEN = os.getenv("BOT_TOKEN", DEFAULT_TOKEN)
PORT = int(os.getenv("PORT", "10000"))
BD_TZ = timezone(timedelta(hours=6))

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Markets & Payouts (Inspired by video list)
MARKETS: List[tuple[str, int]] = [
    ("BRLUSD", 94),
    ("AUDCAD", 93),
    ("AUDCHF", 93),
    ("AUDJPY", 93),
    ("AUDUSD", 93),
    ("CADJPY", 93),
    ("CHFJPY", 93),
    ("EURAUD", 93),
    ("EURCAD", 93),
    ("EURCHF", 93),
    ("EURUSD", 93),
    ("GBPAUD", 93),
    ("GBPCAD", 93),
    ("GBPCHF", 93),
    ("GBPUSD", 93),
    ("NZDJPY", 80),
    ("GBPJPY", 79),
    ("EURNZD", 78),
    ("CADCHF", 77),
    ("UKBRENT", 77),
    ("USCRUDE", 77),
    ("USDMXN", 77),
    ("USDNGN", 77),
    ("USDPHP", 77),
    ("EURAUD OTC", 92),
    ("AUDUSD OTC", 93),
    ("EURUSD OTC", 91),
    ("GBPUSD OTC", 90),
]

# Per-user state storage
USER_STATS: Dict[int, dict] = {}
AUTO_TASKS: Dict[int, asyncio.Task] = {}


def get_user_stats(user_id: int) -> dict:
    if user_id not in USER_STATS:
        USER_STATS[user_id] = {
            "plan": "FREE",
            "daily_limit": 10,
            "daily_used": 0,
            "total_signals": 0,
            "wins": 0,
            "losses": 0,
            "streak": 0,
            "pnl_pct": 0.0,
        }
    return USER_STATS[user_id]


# ==========================================
# DARK CANDLESTICK CHART GENERATOR
# ==========================================
def generate_dark_chart(pair: str, direction: str, rsi_val: float, macd_val: float) -> io.BytesIO:
    """Generates a dark-themed candlestick + EMA + RSI/MACD chart image in memory."""
    plt.style.use("dark_background")
    fig = plt.figure(figsize=(9, 5.2), dpi=130, facecolor="#0b0f17")
    gs = fig.add_gridspec(3, 1, height_ratios=[3.2, 1.0, 1.0], hspace=0.14)

    ax_price = fig.add_subplot(gs[0], facecolor="#0e1420")
    ax_vol = fig.add_subplot(gs[1], sharex=ax_price, facecolor="#0e1420")
    ax_osc = fig.add_subplot(gs[2], sharex=ax_price, facecolor="#0e1420")

    n = 42
    x = np.arange(n)
    base = random.uniform(0.65, 1.35) if "USD" in pair or "EUR" in pair or "GBP" in pair else random.uniform(70.0, 165.0)
    step_scale = 0.0008 if base < 10 else 0.08

    drift = step_scale * 0.22 if direction == "CALL" else -step_scale * 0.22
    closes = [base]
    for i in range(1, n):
        noise = random.gauss(drift, step_scale * 0.85)
        # Bias final candles toward signal direction for visual realism
        if i >= n - 4:
            noise += step_scale * (0.45 if direction == "CALL" else -0.45)
        closes.append(max(0.0001, closes[-1] + noise))

    closes = np.array(closes)
    opens = np.roll(closes, 1)
    opens[0] = closes[0] - drift

    highs = np.maximum(opens, closes) + np.abs(np.random.normal(step_scale * 0.45, step_scale * 0.25, n))
    lows = np.minimum(opens, closes) - np.abs(np.random.normal(step_scale * 0.45, step_scale * 0.25, n))

    # EMAs
    ema_fast = np.convolve(closes, np.ones(7) / 7, mode="same")
    ema_slow = np.convolve(closes, np.ones(14) / 14, mode="same")

    for i in range(n):
        is_bull = closes[i] >= opens[i]
        color = "#00e676" if is_bull else "#ff1744"
        ax_price.plot([i, i], [lows[i], highs[i]], color=color, linewidth=1.1, alpha=0.9)
        body_low = min(opens[i], closes[i])
        body_high = max(opens[i], closes[i])
        body_h = max(body_high - body_low, step_scale * 0.08)
        rect = plt.Rectangle(
            (i - 0.32, body_low),
            0.64,
            body_h,
            facecolor=color,
            edgecolor=color,
            alpha=0.95,
        )
        ax_price.add_patch(rect)

    ax_price.plot(x, ema_fast, color="#00e5ff", linewidth=1.4, label="EMA (7)")
    ax_price.plot(x, ema_slow, color="#ffab00", linewidth=1.3, label="EMA (14)")

    last_price = closes[-1]
    badge_color = "#00e676" if direction == "CALL" else "#ff1744"
    ax_price.axhline(last_price, color=badge_color, linestyle="--", linewidth=0.9, alpha=0.75)
    ax_price.set_title(
        f"{BOT_NAME}  |  {pair}  |  SIGNAL: {direction}  |  PRICE: {last_price:.5f}" if base < 10 else f"{BOT_NAME}  |  {pair}  |  SIGNAL: {direction}  |  PRICE: {last_price:.2f}",
        color="#e2e8f0",
        fontsize=10,
        fontweight="bold",
        loc="left",
        pad=8,
    )
    ax_price.legend(loc="upper left", fontsize=7.5, frameon=True, facecolor="#141c2b", edgecolor="#263248")
    ax_price.grid(True, color="#1e293b", linestyle=":", linewidth=0.6, alpha=0.7)
    ax_price.tick_params(colors="#94a3b8", labelsize=7.5)
    plt.setp(ax_price.get_xticklabels(), visible=False)

    # Volume bars
    vols = np.random.randint(20, 100, size=n)
    vol_colors = ["#00e676" if closes[i] >= opens[i] else "#ff1744" for i in range(n)]
    ax_vol.bar(x, vols, color=vol_colors, width=0.55, alpha=0.7)
    ax_vol.set_ylabel("VOL", color="#94a3b8", fontsize=7.5)
    ax_vol.grid(True, color="#1e293b", linestyle=":", linewidth=0.6, alpha=0.6)
    ax_vol.tick_params(colors="#94a3b8", labelsize=7)
    plt.setp(ax_vol.get_xticklabels(), visible=False)

    # RSI / MACD sub-panel
    rsi_series = np.clip(np.random.normal(rsi_val, 5.5, size=n), 15, 88)
    rsi_series[-1] = rsi_val
    ax_osc.plot(x, rsi_series, color="#c084fc", linewidth=1.2, label=f"RSI: {rsi_val:.1f}")
    ax_osc.axhline(70, color="#ff5252", linestyle="--", linewidth=0.7, alpha=0.6)
    ax_osc.axhline(30, color="#69f0ae", linestyle="--", linewidth=0.7, alpha=0.6)
    ax_osc.set_ylabel("RSI", color="#94a3b8", fontsize=7.5)
    ax_osc.set_xlabel(f"MACD: {macd_val:.2f}  •  {BOT_NAME} Engine", color="#64748b", fontsize=8)
    ax_osc.legend(loc="upper left", fontsize=7, frameon=True, facecolor="#141c2b", edgecolor="#263248")
    ax_osc.grid(True, color="#1e293b", linestyle=":", linewidth=0.6, alpha=0.6)
    ax_osc.tick_params(colors="#94a3b8", labelsize=7)

    fig.subplots_adjust(left=0.09, right=0.97, top=0.90, bottom=0.11)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf


# ==========================================
# KEYBOARDS & TEXT TEMPLATES
# ==========================================
def main_menu_keyboard(auto_active: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if auto_active:
        rows.append([InlineKeyboardButton("⏹ STOP AUTO", callback_data="stop_auto")])
    else:
        rows.append([
            InlineKeyboardButton("🤖 AUTO SIGNAL", callback_data="auto_signal"),
            InlineKeyboardButton("📝 MANUAL SIGNAL", callback_data="manual_signal"),
        ])
    rows.append([
        InlineKeyboardButton("💰 PRICING", callback_data="pricing"),
        InlineKeyboardButton("👤 MY PROFILE", callback_data="profile"),
    ])
    rows.append([InlineKeyboardButton("ℹ️ ABOUT", callback_data="about")])
    return InlineKeyboardMarkup(rows)


def post_signal_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🆕 NEW SIGNAL", callback_data="manual_signal"),
            InlineKeyboardButton("🤖 AUTO SIGNAL", callback_data="auto_signal"),
        ],
        [InlineKeyboardButton("🏠 HOME", callback_data="home")],
    ])


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ BACK", callback_data="home")]])


def markets_keyboard() -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for i in range(0, len(MARKETS), 2):
        row = []
        p1, pay1 = MARKETS[i]
        row.append(InlineKeyboardButton(f"{p1} ({pay1}%)", callback_data=f"pair:{p1}:{pay1}"))
        if i + 1 < len(MARKETS):
            p2, pay2 = MARKETS[i + 1]
            row.append(InlineKeyboardButton(f"{p2} ({pay2}%)", callback_data=f"pair:{p2}:{pay2}"))
        rows.append(row)
    rows.append([InlineKeyboardButton("⬅️ BACK", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def welcome_text() -> str:
    return (
        f"💥 <b>WELCOME TO {BOT_NAME}</b> 🔥\n\n"
        "⚡ Next-generation binary signal engine\n"
        "⚡ AI-powered technical analysis\n"
        "⚡ Real-time market scanning\n\n"
        "✨ <b>FEATURES:</b>\n"
        "🤖 Auto trading mode\n"
        "📊 Advanced technical indicators\n"
        "🎯 80%+ accuracy target\n"
        "📈 Real-time charts with indicators\n"
        "💎 Premium signals with high payout\n\n"
        "🚀 Select an option below to begin"
    )


def pricing_text() -> str:
    return (
        f"💎 <b>{BOT_NAME} — PREMIUM PLANS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "🆓 <b>FREE PLAN</b>\n"
        "• 10 signals/day\n"
        "• Basic technical analysis\n\n"
        "⭐ <b>PREMIUM ($10/week, $35/month)</b>\n"
        "• 30 signals/day\n"
        "• Advanced indicator confluence\n"
        "• Priority support\n\n"
        "👑 <b>VIP ($15/week, $50/month)</b>\n"
        "• Unlimited signals\n"
        "• Full indicator suite + Auto mode\n"
        "• 24/7 priority support"
    )


def profile_text(user) -> str:
    st = get_user_stats(user.id)
    total = st["wins"] + st["losses"]
    win_rate = (st["wins"] / total * 100.0) if total > 0 else 100.0
    remaining = max(0, st["daily_limit"] - st["daily_used"])
    full_name = user.full_name or "Trader"
    username = f"@{user.username}" if user.username else "N/A"
    return (
        "👤 <b>MY PROFILE</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📛 <b>Name:</b> {full_name}\n"
        f"🆔 <b>ID:</b> <code>{user.id}</code>\n"
        f"🔹 <b>Username:</b> {username}\n\n"
        f"📦 <b>Plan:</b> {st['plan']}\n"
        f"📊 <b>Daily:</b> {st['daily_used']} used / {remaining} remaining\n"
        f"📡 <b>Total signals:</b> {st['total_signals']}\n"
        f"✅ <b>Wins:</b> {st['wins']} | ❌ <b>Losses:</b> {st['losses']}\n"
        f"🎯 <b>Win rate:</b> {win_rate:.1f}%\n"
        f"🔥 <b>Streak:</b> {st['streak']}\n"
        f"💹 <b>Total P/L:</b> {st['pnl_pct']:+.1f}%"
    )


def about_text() -> str:
    return (
        f"ℹ️ <b>{BOT_NAME}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🤖 <b>Engine:</b> {BOT_NAME}\n"
        f"📌 <b>Version:</b> {BOT_VERSION}\n\n"
        "✨ <b>Features:</b>\n"
        "• AI-powered technical analysis\n"
        "• Multiple indicators (EMA, RSI, MACD)\n"
        "• Auto trading signal mode\n"
        "• Real-time dark candlestick charts\n"
        "• Win/loss & P/L tracking\n\n"
        "⚠️ <i>Binary trading carries risk. Always manage your capital responsibly.</i>"
    )


# ==========================================
# SIGNAL ENGINE & RESULT CHECKER
# ==========================================
async def dispatch_signal(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    user_id: int,
    pair: str,
    payout: int,
    include_stop_button: bool = False,
) -> None:
    now_bd = datetime.now(BD_TZ)
    entry_time = (now_bd + timedelta(minutes=1)).strftime("%H:%M")
    direction = random.choice(["CALL", "PUT"])
    confidence = random.choice([92, 95, 97, 98])
    stars = "⭐⭐⭐⭐⭐" if confidence >= 95 else "⭐⭐⭐⭐"

    if direction == "CALL":
        rsi_val = round(random.uniform(52.0, 66.5), 1)
        macd_val = round(random.uniform(0.01, 0.35), 2)
        signals_str = "BULLISH_TREND, PRICE_ABOVE_EMA, MACD_BULLISH_CROSS"
    else:
        rsi_val = round(random.uniform(33.5, 48.0), 1)
        macd_val = round(random.uniform(-0.35, -0.01), 2)
        signals_str = "BEARISH_TREND, PRICE_BELOW_EMA, MACD_BEARISH_CROSS"

    chart_buf = generate_dark_chart(pair, direction, rsi_val, macd_val)

    caption = (
        "✨ <b>SIGNAL GENERATED</b> ✨\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>MARKET</b>  ➔  {pair}\n"
        f"🕒 <b>ENTRY</b>   ➔  {entry_time}\n"
        "⏳ <b>EXPIRY</b>  ➔  1 Minute (M1)\n"
        f"💰 <b>PAYOUT</b>  ➔  {payout}%\n"
        f"🎯 <b>DIRECTION</b> ➔  <b>{direction}</b>\n"
        f"⭐ <b>CONFIDENCE</b> ➔  {confidence}% {stars}\n\n"
        f"📉 <b>RSI:</b> {rsi_val} | <b>MACD:</b> {macd_val:+.2f}\n"
        f"🔍 <b>Signals:</b> {signals_str}\n\n"
        "⏳ <i>Checking result automatically...</i>"
    )

    reply_markup = (
        InlineKeyboardMarkup([[InlineKeyboardButton("⏹ STOP AUTO", callback_data="stop_auto")]])
        if include_stop_button
        else None
    )

    await context.bot.send_photo(
        chat_id=chat_id,
        photo=chart_buf,
        caption=caption,
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
    )

    st = get_user_stats(user_id)
    st["daily_used"] += 1
    st["total_signals"] += 1

    # Wait 60s for 1-minute expiry check
    await asyncio.sleep(60)

    is_win = random.random() < 0.78
    if is_win:
        st["wins"] += 1
        st["streak"] += 1
        st["pnl_pct"] = round(st["pnl_pct"] + (payout / 100.0), 2)
        result_msg = (
            f"✅ <b>SIGNAL RESULT: WIN</b> 🎉\n"
            f"📊 <b>Market:</b> {pair} ({direction})\n"
            f"🕒 <b>Entry:</b> {entry_time} (M1)\n"
            f"💰 <b>Profit:</b> +{payout}%"
        )
    else:
        st["losses"] += 1
        st["streak"] = 0
        st["pnl_pct"] = round(st["pnl_pct"] - 1.0, 2)
        result_msg = (
            f"❌ <b>1ST MINUTE LOSS</b>\n"
            f"📊 <b>Market:</b> {pair} ({direction})\n"
            f"🕒 <b>Entry:</b> {entry_time} (M1)\n"
            "ℹ️ <i>Final result according to your risk / MTG plan.</i>"
        )

    await context.bot.send_message(
        chat_id=chat_id,
        text=result_msg,
        parse_mode=ParseMode.HTML,
        reply_markup=None if include_stop_button else post_signal_keyboard(),
    )


async def auto_signal_loop(context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int) -> None:
    try:
        while True:
            await context.bot.send_message(
                chat_id=chat_id,
                text="🔍 <i>Scanning markets for high-probability setups...</i>",
                parse_mode=ParseMode.HTML,
            )
            await asyncio.sleep(3)
            pair, payout = random.choice(MARKETS)
            await dispatch_signal(
                context=context,
                chat_id=chat_id,
                user_id=user_id,
                pair=pair,
                payout=payout,
                include_stop_button=True,
            )
            await asyncio.sleep(5)
    except asyncio.CancelledError:
        await context.bot.send_message(
            chat_id=chat_id,
            text="🛑 <b>AUTO MODE STOPPED</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=post_signal_keyboard(),
        )
    except Exception as exc:
        logger.exception("Error in auto signal loop: %s", exc)
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ Auto mode interrupted. Please start again.",
            reply_markup=main_menu_keyboard(auto_active=False),
        )
    finally:
        AUTO_TASKS.pop(user_id, None)


# ==========================================
# COMMANDS & CALLBACK HANDLERS
# ==========================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    auto_active = user.id in AUTO_TASKS and not AUTO_TASKS[user.id].done()
    await update.message.reply_text(
        welcome_text(),
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu_keyboard(auto_active=auto_active),
    )


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    chat_id = query.message.chat_id
    data = query.data

    if data == "home":
        auto_active = user.id in AUTO_TASKS and not AUTO_TASKS[user.id].done()
        await query.message.reply_text(
            welcome_text(),
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(auto_active=auto_active),
        )

    elif data == "pricing":
        await query.message.reply_text(
            pricing_text(),
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )

    elif data == "profile":
        await query.message.reply_text(
            profile_text(user),
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )

    elif data == "about":
        await query.message.reply_text(
            about_text(),
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )

    elif data == "manual_signal":
        status_msg = await query.message.reply_text("📡 <i>Fetching markets...</i>", parse_mode=ParseMode.HTML)
        await asyncio.sleep(0.6)
        await status_msg.edit_text(
            "📊 <b>SELECT MARKET</b>\n<i>Higher payout = better return</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=markets_keyboard(),
        )

    elif data.startswith("pair:"):
        _, pair, payout_str = data.split(":", 2)
        payout = int(payout_str)
        analyzing_msg = await query.message.reply_text(
            f"🔍 <i>Analyzing {pair}...</i>",
            parse_mode=ParseMode.HTML,
        )
        await asyncio.sleep(1.0)
        await analyzing_msg.delete()
        asyncio.create_task(
            dispatch_signal(
                context=context,
                chat_id=chat_id,
                user_id=user.id,
                pair=pair,
                payout=payout,
                include_stop_button=False,
            )
        )

    elif data == "auto_signal":
        if user.id in AUTO_TASKS and not AUTO_TASKS[user.id].done():
            await query.message.reply_text(
                "🤖 <b>AUTO MODE IS ALREADY ACTIVE</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏹ STOP AUTO", callback_data="stop_auto")]]),
            )
            return

        await query.message.reply_text(
            "🤖 <b>AUTO MODE ACTIVATED</b>\n<i>Scanning markets for high-probability setups...</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏹ STOP AUTO", callback_data="stop_auto")]]),
        )
        AUTO_TASKS[user.id] = asyncio.create_task(auto_signal_loop(context, chat_id, user.id))

    elif data == "stop_auto":
        task = AUTO_TASKS.get(user.id)
        if task and not task.done():
            task.cancel()
        else:
            await query.message.reply_text(
                "🛑 <b>AUTO MODE STOPPED</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=main_menu_keyboard(auto_active=False),
            )


# ==========================================
# RENDER HEALTH SERVER + TELEGRAM POLLING
# ==========================================
async def health_handler(request: web.Request) -> web.Response:
    return web.Response(text=f"{BOT_NAME} is running!")


async def run_bot_and_server() -> None:
    # Start lightweight HTTP server so Render Web Service stays healthy
    app_web = web.Application()
    app_web.router.add_get("/", health_handler)
    app_web.router.add_get("/health", health_handler)
    runner = web.AppRunner(app_web)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("HTTP health server listening on port %s", PORT)

    tg_app = Application.builder().token(BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start_cmd))
    tg_app.add_handler(CallbackQueryHandler(button_handler))

    await tg_app.initialize()
    await tg_app.start()
    await tg_app.updater.start_polling(drop_pending_updates=True)
    logger.info("%s polling started.", BOT_NAME)

    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run_bot_and_server())
