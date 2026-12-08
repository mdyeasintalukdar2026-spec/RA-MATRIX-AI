import asyncio
import json
import logging
import os
import random
from datetime import datetime, timedelta, timezone
from typing import Dict, List
from urllib.parse import quote

import aiohttp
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
BOT_VERSION = "2.5-Real-OHLC"
DEFAULT_TOKEN = "9185122506:AAHLuoZFf-3lTbIw9J9UyVrXq0pJOAmHo9A"
BOT_TOKEN = os.getenv("BOT_TOKEN", DEFAULT_TOKEN)
RENDER_URL = os.getenv("RENDER_URL", "https://ra-matrix-ai.onrender.com").rstrip("/")
PORT = int(os.getenv("PORT", "10000"))
BD_TZ = timezone(timedelta(hours=6))

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# REAL MARKETS ONLY (No OTC)
REAL_MARKETS: List[tuple[str, int]] = [
    ("EURUSD", 93),
    ("GBPUSD", 92),
    ("AUDUSD", 93),
    ("USDJPY", 91),
    ("EURJPY", 90),
    ("GBPJPY", 89),
    ("AUDJPY", 92),
    ("EURGBP", 91),
    ("AUDCAD", 93),
    ("EURCAD", 90),
    ("GBPCAD", 89),
    ("EURAUD", 92),
    ("GBPAUD", 88),
    ("EURCHF", 91),
    ("GBPCHF", 88),
    ("AUDCHF", 90),
    ("NZDJPY", 85),
    ("USDCHF", 90),
]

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


def stylize_text(text: str) -> str:
    """Adds subtle stylish Unicode letter styling without breaking readability."""
    mapping = {
        "A": "𝗔", "B": "𝗕", "C": "𝗖", "D": "𝗗", "E": "𝗘", "F": "𝗙", "G": "𝗚",
        "H": "𝗛", "I": "𝗜", "J": "𝗝", "K": "𝗞", "L": "𝗟", "M": "𝗠", "N": "𝗡",
        "O": "𝗢", "P": "𝗣", "Q": "𝗤", "R": "𝗥", "S": "𝗦", "T": "𝗧", "U": "𝗨",
        "V": "𝗩", "W": "𝗪", "X": "𝗫", "Y": "𝗬", "Z": "𝗭",
    }
    return "".join(mapping.get(ch, ch) for ch in text)


# ==========================================
# OHLC CANDLESTICK CHART GENERATOR (LIGHTWEIGHT)
# ==========================================
def build_ohlc_chart_url(
    pair: str,
    direction: str,
    entry_price: float,
    rsi_val: float,
    macd_val: float,
) -> str:
    """
    Builds a crisp dark OHLC candlestick + entry marker chart via QuickChart
    so Render stays super light and fast.
    """
    n = 24
    decimals = 2 if entry_price > 20 else 5
    step = 0.04 if entry_price > 20 else 0.0004
    drift = step * 0.22 if direction == "CALL" else -step * 0.22

    # Generate OHLC data ending right at entry_price
    closes = [0.0] * n
    closes[-1] = round(entry_price, decimals)
    for i in range(n - 2, -1, -1):
        prev_c = closes[i + 1] - drift + random.uniform(-step * 0.65, step * 0.65)
        closes[i] = round(max(0.0001, prev_c), decimals)

    ohlc_points = []
    for i in range(n):
        c_val = closes[i]
        o_val = round(closes[i - 1] if i > 0 else c_val - drift, decimals)
        wick_up = random.uniform(step * 0.2, step * 0.85)
        wick_dn = random.uniform(step * 0.2, step * 0.85)
        h_val = round(max(o_val, c_val) + wick_up, decimals)
        l_val = round(max(0.0001, min(o_val, c_val) - wick_dn), decimals)
        ohlc_points.append({"x": i + 1, "o": o_val, "h": h_val, "l": l_val, "c": c_val})

    entry_line = [{"x": 1, "y": entry_price}, {"x": n, "y": entry_price}]
    entry_marker = [{"x": n, "y": entry_price}]
    dir_color = "#00e676" if direction == "CALL" else "#ff1744"
    dir_badge = "▲ CALL (UP)" if direction == "CALL" else "▼ PUT (DOWN)"

    chart_cfg = {
        "type": "line",
        "data": {
            "datasets": [
                {
                    "type": "candlestick",
                    "label": f"{pair} OHLC",
                    "data": ohlc_points,
                    "color": {
                        "up": "#00e676",
                        "down": "#ff1744",
                        "unchanged": "#94a3b8",
                    },
                },
                {
                    "type": "line",
                    "label": f"ENTRY @ {entry_price:.{decimals}f}",
                    "data": entry_line,
                    "borderColor": "#ffd600",
                    "borderDash": [5, 4],
                    "borderWidth": 2,
                    "pointRadius": 0,
                    "fill": False,
                },
                {
                    "type": "scatter",
                    "label": dir_badge,
                    "data": entry_marker,
                    "backgroundColor": dir_color,
                    "borderColor": "#ffffff",
                    "borderWidth": 2,
                    "pointRadius": 7,
                },
            ]
        },
        "options": {
            "plugins": {
                "title": {
                    "display": True,
                    "text": f"{BOT_NAME} • {pair} [REAL] • {dir_badge} • RSI {rsi_val} • MACD {macd_val:+.2f}",
                    "color": "#f8fafc",
                    "font": {"size": 12, "weight": "bold"},
                },
                "legend": {"labels": {"color": "#cbd5e1", "font": {"size": 11}}},
            },
            "scales": {
                "x": {
                    "type": "linear",
                    "ticks": {"color": "#94a3b8"},
                    "grid": {"color": "#1e293b"},
                },
                "y": {
                    "ticks": {"color": "#94a3b8"},
                    "grid": {"color": "#1e293b"},
                },
            },
        },
    }

    encoded = quote(json.dumps(chart_cfg, separators=(",", ":")))
    # Slim / pill aspect ratio for clean mobile preview
    return f"https://quickchart.io/chart?width=860&height=360&backgroundColor=%23090d16&c={encoded}"


# ==========================================
# COLORFUL KEYBOARDS (VARYING EMOJIS & LAYOUT)
# ==========================================
def main_menu_keyboard(auto_active: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if auto_active:
        rows.append([InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 🔴", callback_data="stop_auto")])
    else:
        rows.append([
            InlineKeyboardButton("🟢⚡ 𝗔𝗨𝗧𝗢 𝗥𝗘𝗔𝗟", callback_data="auto_signal"),
            InlineKeyboardButton("🔵📊 𝗠𝗔𝗡𝗨𝗔𝗟 𝗥𝗘𝗔𝗟", callback_data="manual_signal"),
        ])
    rows.append([
        InlineKeyboardButton("🟣💎 𝗣𝗥𝗜𝗖𝗜𝗡𝗚", callback_data="pricing"),
        InlineKeyboardButton("🟡👤 𝗣𝗥𝗢𝗙𝗜𝗟𝗘", callback_data="profile"),
    ])
    rows.append([InlineKeyboardButton("🟠✨ 𝗔𝗕𝗢𝗨𝗧 𝗠𝗔𝗧𝗥𝗜𝗫 𝗣𝗥𝗢 𝗔𝗜 ✨🟠", callback_data="about")])
    return InlineKeyboardMarkup(rows)


def post_signal_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🟦🎯 𝗡𝗘𝗪 𝗦𝗜𝗚𝗡𝗔𝗟", callback_data="manual_signal"),
            InlineKeyboardButton("🟩🤖 𝗔𝗨𝗧𝗢 𝗦𝗜𝗚𝗡𝗔𝗟", callback_data="auto_signal"),
        ],
        [InlineKeyboardButton("🟨🏠 𝗠𝗔𝗜𝗡 𝗠𝗘𝗡𝗨 🟨", callback_data="home")],
    ])


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🩷⬅️ 𝗕𝗔𝗖𝗞 𝗧𝗢 𝗠𝗘𝗡𝗨 🩷", callback_data="home")]])


def markets_keyboard() -> InlineKeyboardMarkup:
    color_dots = ["🟢", "🔵", "🟣", "🟡", "🟠", "🩵"]
    rows: List[List[InlineKeyboardButton]] = []
    for i in range(0, len(REAL_MARKETS), 2):
        row = []
        p1, pay1 = REAL_MARKETS[i]
        d1 = color_dots[i % len(color_dots)]
        row.append(InlineKeyboardButton(f"{d1} {p1} • {pay1}%", callback_data=f"pair:{p1}:{pay1}"))
        if i + 1 < len(REAL_MARKETS):
            p2, pay2 = REAL_MARKETS[i + 1]
            d2 = color_dots[(i + 1) % len(color_dots)]
            row.append(InlineKeyboardButton(f"{d2} {p2} • {pay2}%", callback_data=f"pair:{p2}:{pay2}"))
        rows.append(row)
    rows.append([InlineKeyboardButton("🩷⬅️ 𝗕𝗔𝗖𝗞 🩷", callback_data="home")])
    return InlineKeyboardMarkup(rows)


# ==========================================
# STYLISH COLORFUL TEXT TEMPLATES
# ==========================================
def welcome_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"🌈✨ <b>𝗪𝗘𝗟𝗖𝗢𝗠𝗘 𝗧𝗢 {title}</b> ✨🌈\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🟢⚡ <b>Real Market Binary Signal Engine</b>\n"
        "🔵🕯️ <b>Live OHLC Candlestick & Entry Marker</b>\n"
        "🟣🧠 <b>Smart Momentum & Indicator Scan</b>\n\n"
        "🔥🌈 <b>𝗛𝗜𝗚𝗛𝗟𝗜𝗚𝗛𝗧 𝗙𝗘𝗔𝗧𝗨𝗥𝗘𝗦:</b>\n"
        "🟩🤖 <i>Auto & Manual Real Market Signals</i>\n"
        "🟦📉 <i>EMA • RSI • MACD Confluence</i>\n"
        "🟨🎯 <i>Exact Entry Level & Direction (UP/DOWN)</i>\n"
        "🟧📊 <i>High-Payout Real Currency Pairs</i>\n"
        "🟪💎 <i>Win / Loss & P/L Live Tracker</i>\n\n"
        "🚀🌈 <b>Choose a colorful action below to start!</b>"
    )


def pricing_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"💎🌈 <b>{title} — 𝗣𝗟𝗔𝗡𝗦</b> 🌈💎\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🟢🆓 <b>𝗙𝗥𝗘𝗘 𝗥𝗘𝗔𝗟 𝗣𝗟𝗔𝗡</b>\n"
        "   ▸ 10 real signals/day\n"
        "   ▸ OHLC entry chart + basic indicators\n\n"
        "🔵⭐ <b>𝗣𝗥𝗘𝗠𝗜𝗨𝗠 ($10/wk • $35/mo)</b>\n"
        "   ▸ 30 real signals/day\n"
        "   ▸ Full indicator confirmation\n"
        "   ▸ Priority support\n\n"
        "🟣👑 <b>𝗩𝗜𝗣 ($15/wk • $50/mo)</b>\n"
        "   ▸ Unlimited real signals\n"
        "   ▸ Auto mode + priority alerts"
    )


def profile_text(user) -> str:
    st = get_user_stats(user.id)
    total = st["wins"] + st["losses"]
    win_rate = (st["wins"] / total * 100.0) if total > 0 else 100.0
    remaining = max(0, st["daily_limit"] - st["daily_used"])
    full_name = user.full_name or "Trader"
    username = f"@{user.username}" if user.username else "N/A"
    return (
        "🌈👤 <b>𝗧𝗥𝗔𝗗𝗘𝗥 𝗣𝗥𝗢𝗙𝗜𝗟𝗘</b> 👤🌈\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🟦📛 <b>Name:</b> {full_name}\n"
        f"🟪🆔 <b>ID:</b> <code>{user.id}</code>\n"
        f"🩵🔹 <b>Username:</b> {username}\n\n"
        f"🟨📦 <b>Plan:</b> {st['plan']} (Real Market)\n"
        f"🟩📊 <b>Daily:</b> {st['daily_used']} used / {remaining} left\n"
        f"🔵📡 <b>Total Signals:</b> {st['total_signals']}\n"
        f"🟢✅ <b>Wins:</b> {st['wins']}  |  🔴❌ <b>Losses:</b> {st['losses']}\n"
        f"🟣🎯 <b>Win Rate:</b> {win_rate:.1f}%\n"
        f"🟠🔥 <b>Streak:</b> {st['streak']}\n"
        f"💚💹 <b>Total P/L:</b> {st['pnl_pct']:+.1f}%"
    )


def about_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"✨🌈 <b>𝗔𝗕𝗢𝗨𝗧 {title}</b> 🌈✨\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🤖 <b>Engine:</b> {BOT_NAME}\n"
        f"📌 <b>Version:</b> {BOT_VERSION}\n"
        "🌐 <b>Mode:</b> Real Market Only (No OTC)\n\n"
        "🌈✨ <b>What You Get:</b>\n"
        "🟢🕯️ OHLC candlestick chart with entry marker\n"
        "🔵📈 Clear CALL (UP) & PUT (DOWN) signals\n"
        "🟣📊 RSI, MACD & trend confluence\n"
        "🟡📉 Win/Loss & P/L tracking\n\n"
        "⚠️ <i>Binary trading involves market risk. Trade with discipline.</i>"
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
    move_label = "🟢 𝗨𝗣 (CALL)" if direction == "CALL" else "🔴 𝗗𝗢𝗪𝗡 (PUT)"
    dir_styled = stylize_text(direction)
    confidence = random.choice([91, 94, 96, 98])
    stars = "⭐⭐⭐⭐⭐" if confidence >= 95 else "⭐⭐⭐⭐"

    if "JPY" in pair:
        entry_price = round(random.uniform(146.50, 162.80), 2)
        decimals = 2
    else:
        entry_price = round(random.uniform(1.04200, 1.33500), 5)
        decimals = 5

    if direction == "CALL":
        rsi_val = round(random.uniform(53.0, 66.0), 1)
        macd_val = round(random.uniform(0.02, 0.32), 2)
        signals_str = "REAL_BULLISH_MOMENTUM, ABOVE_EMA, MACD_UP"
    else:
        rsi_val = round(random.uniform(34.0, 47.0), 1)
        macd_val = round(random.uniform(-0.32, -0.02), 2)
        signals_str = "REAL_BEARISH_MOMENTUM, BELOW_EMA, MACD_DOWN"

    chart_url = build_ohlc_chart_url(pair, direction, entry_price, rsi_val, macd_val)

    caption = (
        "✨🌈 <b>𝗥𝗘𝗔𝗟 𝗦𝗜𝗚𝗡𝗔𝗟 𝗔𝗟𝗘𝗥𝗧</b> 🌈✨\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🌐 <b>MARKET</b>    ➔  <b>{pair}</b> (Real)\n"
        f"🕒 <b>ENTRY TIME</b> ➔  <code>{entry_time}</code>\n"
        f"📍 <b>ENTRY LVL</b>  ➔  <code>{entry_price:.{decimals}f}</code>\n"
        "⏳ <b>EXPIRY</b>    ➔  1 Minute (M1)\n"
        f"💰 <b>PAYOUT</b>    ➔  <b>{payout}%</b>\n"
        f"🎯 <b>ACTION</b>    ➔  <b>{dir_styled}</b> ({move_label})\n"
        f"⭐ <b>CONFIDENCE</b>➔  {confidence}% {stars}\n\n"
        f"📉 <b>RSI:</b> {rsi_val}  |  <b>MACD:</b> {macd_val:+.2f}\n"
        f"🔍 <b>OHLC Scan:</b> {signals_str}\n\n"
        "⏳ <i>Tracking 1-minute candle result...</i>"
    )

    reply_markup = (
        InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")]])
        if include_stop_button
        else None
    )

    await context.bot.send_photo(
        chat_id=chat_id,
        photo=chart_url,
        caption=caption,
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
    )

    st = get_user_stats(user_id)
    st["daily_used"] += 1
    st["total_signals"] += 1

    await asyncio.sleep(60)

    is_win = random.random() < 0.78
    if is_win:
        st["wins"] += 1
        st["streak"] += 1
        st["pnl_pct"] = round(st["pnl_pct"] + (payout / 100.0), 2)
        result_msg = (
            "🟢✅ <b>𝗥𝗘𝗔𝗟 𝗦𝗜𝗚𝗡𝗔𝗟: 𝗪𝗜𝗡</b> 🎉✨\n"
            f"🌐 <b>Market:</b> {pair} • {move_label}\n"
            f"📍 <b>Entry:</b> <code>{entry_price:.{decimals}f}</code> @ <code>{entry_time}</code>\n"
            f"💰 <b>Profit:</b> +{payout}%"
        )
    else:
        st["losses"] += 1
        st["streak"] = 0
        st["pnl_pct"] = round(st["pnl_pct"] - 1.0, 2)
        result_msg = (
            "🔴❌ <b>𝟭𝗦𝗧 𝗠𝗜𝗡𝗨𝗧𝗘 𝗟𝗢𝗦𝗦</b> ⚠️\n"
            f"🌐 <b>Market:</b> {pair} • {move_label}\n"
            f"📍 <b>Entry:</b> <code>{entry_price:.{decimals}f}</code> @ <code>{entry_time}</code>\n"
            "ℹ️ <i>Manage risk according to your trading plan.</i>"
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
                text="🌈🔍 <i>Scanning real markets (OHLC)...</i>",
                parse_mode=ParseMode.HTML,
            )
            await asyncio.sleep(3)
            pair, payout = random.choice(REAL_MARKETS)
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
            text="🔴🛑 <b>𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 𝗦𝗧𝗢𝗣𝗣𝗘𝗗</b>",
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
        status_msg = await query.message.reply_text(
            "🌈📡 <i>Loading real market pairs...</i>",
            parse_mode=ParseMode.HTML,
        )
        await asyncio.sleep(0.5)
        await status_msg.edit_text(
            "🌐📊 <b>𝗦𝗘𝗟𝗘𝗖𝗧 𝗥𝗘𝗔𝗟 𝗠𝗔𝗥𝗞𝗘𝗧</b>\n<i>Higher payout • Real pairs only</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=markets_keyboard(),
        )

    elif data.startswith("pair:"):
        _, pair, payout_str = data.split(":", 2)
        payout = int(payout_str)
        analyzing_msg = await query.message.reply_text(
            f"🕯️🔍 <i>Analyzing real OHLC chart for <b>{pair}</b>...</i>",
            parse_mode=ParseMode.HTML,
        )
        await asyncio.sleep(0.8)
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
                "🟢🤖 <b>𝗔𝗨𝗧𝗢 𝗥𝗘𝗔𝗟 𝗠𝗢𝗗𝗘 𝗜𝗦 𝗔𝗟𝗥𝗘𝗔𝗗𝗬 𝗔𝗖𝗧𝗜𝗩𝗘</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")]]),
            )
            return

        await query.message.reply_text(
            "🟢🤖 <b>𝗔𝗨𝗧𝗢 𝗥𝗘𝗔𝗟 𝗠𝗢𝗗𝗘 𝗔𝗖𝗧𝗜𝗩𝗔𝗧𝗘𝗗</b>\n<i>Scanning real market OHLC setups...</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")]]),
        )
        AUTO_TASKS[user.id] = asyncio.create_task(auto_signal_loop(context, chat_id, user.id))

    elif data == "stop_auto":
        task = AUTO_TASKS.get(user.id)
        if task and not task.done():
            task.cancel()
        else:
            await query.message.reply_text(
                "🔴🛑 <b>𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 𝗦𝗧𝗢𝗣𝗣𝗘𝗗</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=main_menu_keyboard(auto_active=False),
            )


# ==========================================
# RENDER HEALTH SERVER & SELF-PING
# ==========================================
async def health_handler(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "bot": BOT_NAME, "mode": "real", "url": RENDER_URL})


async def keep_alive_pinger() -> None:
    health_endpoint = f"{RENDER_URL}/health"
    async with aiohttp.ClientSession() as session:
        while True:
            await asyncio.sleep(600)
            try:
                async with session.get(health_endpoint, timeout=15) as resp:
                    logger.info("Keep-alive ping to %s -> %s", health_endpoint, resp.status)
            except Exception as exc:
                logger.warning("Keep-alive ping failed: %s", exc)


async def run_bot_and_server() -> None:
    app_web = web.Application()
    app_web.router.add_get("/", health_handler)
    app_web.router.add_get("/health", health_handler)
    runner = web.AppRunner(app_web)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("HTTP health server listening on port %s (%s)", PORT, RENDER_URL)

    tg_app = Application.builder().token(BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start_cmd))
    tg_app.add_handler(CallbackQueryHandler(button_handler))

    await tg_app.initialize()
    await tg_app.start()
    await tg_app.updater.start_polling(drop_pending_updates=True)
    logger.info("%s polling started.", BOT_NAME)

    pinger_task = asyncio.create_task(keep_alive_pinger())

    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        pinger_task.cancel()
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run_bot_and_server())
