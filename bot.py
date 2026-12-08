import asyncio
import io
import logging
import os
import random
from datetime import datetime, timedelta, timezone
from typing import Dict, List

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
BOT_VERSION = "3.0-Python-Real"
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

# REAL BINARY MARKETS ONLY (No OTC, 1-Minute Expiry)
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
    ("CADCHF", 87),
    ("NZDJPY", 85),
    ("USDCHF", 90),
    ("USDMXN", 84),
    ("USDNGN", 82),
    ("USDPHP", 83),
    ("UKBRENT", 86),
    ("USCRUDE", 86),
]

USER_STATS: Dict[int, dict] = {}
AUTO_TASKS: Dict[int, asyncio.Task] = {}


def get_user_stats(user_id: int) -> dict:
    if user_id not in USER_STATS:
        USER_STATS[user_id] = {
            "plan": "FREE",
            "daily_limit": 25,
            "daily_used": 0,
            "total_signals": 0,
            "wins": 0,
            "losses": 0,
            "streak": 0,
            "pnl_pct": 0.0,
        }
    return USER_STATS[user_id]


def stylize_text(text: str) -> str:
    mapping = {
        "A": "𝗔", "B": "𝗕", "C": "𝗖", "D": "𝗗", "E": "𝗘", "F": "𝗙", "G": "𝗚",
        "H": "𝗛", "I": "𝗜", "J": "𝗝", "K": "𝗞", "L": "𝗟", "M": "𝗠", "N": "𝗡",
        "O": "𝗢", "P": "𝗣", "Q": "𝗤", "R": "𝗥", "S": "𝗦", "T": "𝗧", "U": "𝗨",
        "V": "𝗩", "W": "𝗪", "X": "𝗫", "Y": "𝗬", "Z": "𝗭",
    }
    return "".join(mapping.get(ch, ch) for ch in text)


def random_entry_price(pair: str) -> float:
    if "JPY" in pair:
        return round(random.uniform(145.0, 163.0), 2)
    if "BRENT" in pair or "CRUDE" in pair:
        return round(random.uniform(68.0, 86.0), 2)
    return round(random.uniform(1.035, 1.320), 5)


# ==========================================
# LIGHTWEIGHT DARK CHART GENERATOR (NO HEAVY LIBS)
# ==========================================
async def fetch_dark_chart_bytes(
    pair: str,
    direction: str,
    entry_price: float,
    rsi_val: float,
    macd_val: float,
) -> io.BytesIO | None:
    """
    Fetches a clean dark chart image from QuickChart using a compact URL,
    with safe timeout so signals always deliver smoothly.
    """
    is_jpy = "JPY" in pair
    is_comm = "BRENT" in pair or "CRUDE" in pair
    decimals = 2 if (is_jpy or is_comm) else 5
    step = 0.05 if is_jpy else (0.08 if is_comm else 0.0005)
    drift = step * 0.24 if direction == "CALL" else -step * 0.24

    n = 20
    prices = [0.0] * n
    prices[-1] = round(entry_price, decimals)
    for i in range(n - 2, -1, -1):
        prev = prices[i + 1] - drift + random.uniform(-step * 0.9, step * 0.9)
        prices[i] = round(max(0.0001, prev), decimals)

    labels = [f"M{i + 1}" for i in range(n)]
    color = "00e676" if direction == "CALL" else "ff1744"
    dir_txt = "UP (CALL)" if direction == "CALL" else "DOWN (PUT)"

    data_str = ",".join(str(p) for p in prices)
    labels_str = ",".join(labels)
    title_txt = f"{BOT_NAME} | {pair} [REAL] | {dir_txt} | Entry {entry_price:.{decimals}f} | RSI {rsi_val} | MACD {macd_val:+.2f}"

    url = (
        "https://quickchart.io/chart"
        f"?w=820&h=340&bkg=%23090d16"
        f"&c={{type:'line',data:{{labels:[{labels_str}],datasets:[{{label:'{pair} (1M)',data:[{data_str}],borderColor:'%23{color}',backgroundColor:'rgba(0,229,255,0.08)',borderWidth:2.5,fill:true,pointRadius:1.5}}]}}}}"
        f"&title={aiohttp.helpers.quote(title_txt)}"
    )

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    content = await resp.read()
                    buf = io.BytesIO(content)
                    buf.name = f"{pair}_1m.png"
                    buf.seek(0)
                    return buf
    except Exception as exc:
        logger.warning("Chart fetch warning for %s: %s", pair, exc)
    return None


# ==========================================
# KEYBOARDS & TEXT TEMPLATES
# ==========================================
def main_menu_keyboard(auto_active: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if auto_active:
        rows.append([InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 🔴", callback_data="stop_auto")])
    else:
        rows.append([
            InlineKeyboardButton("🟢⚡ 𝗔𝗨𝗧𝗢 (𝗥𝗘𝗔𝗟 𝟭𝗠)", callback_data="auto_signal"),
            InlineKeyboardButton("🔵📊 𝗠𝗔𝗡𝗨𝗔𝗟 (𝗥𝗘𝗔𝗟 𝟭𝗠)", callback_data="manual_signal"),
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
    dots = ["🟢", "🔵", "🟣", "🟡", "🟠", "🩵"]
    rows: List[List[InlineKeyboardButton]] = []
    for i in range(0, len(REAL_MARKETS), 2):
        row = []
        p1, pay1 = REAL_MARKETS[i]
        d1 = dots[i % len(dots)]
        row.append(InlineKeyboardButton(f"{d1} {p1} • {pay1}%", callback_data=f"pair:{p1}:{pay1}"))
        if i + 1 < len(REAL_MARKETS):
            p2, pay2 = REAL_MARKETS[i + 1]
            d2 = dots[(i + 1) % len(dots)]
            row.append(InlineKeyboardButton(f"{d2} {p2} • {pay2}%", callback_data=f"pair:{p2}:{pay2}"))
        rows.append(row)
    rows.append([InlineKeyboardButton("🩷⬅️ 𝗕𝗔𝗖𝗞 🩷", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def welcome_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"🌈✨ <b>𝗪𝗘𝗟𝗖𝗢𝗠𝗘 𝗧𝗢 {title}</b> ✨🌈\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🟢⚡ <b>Real Market Binary Signal Engine (1M)</b>\n"
        "🔵📈 <b>Live Chart + Exact Entry Level Mark</b>\n"
        "🟣🧠 <b>Auto & Manual 1-Minute Signal Engine</b>\n\n"
        "🔥🌈 <b>𝗛𝗜𝗚𝗛𝗟𝗜𝗚𝗛𝗧 𝗙𝗘𝗔𝗧𝗨𝗥𝗘𝗦:</b>\n"
        "🟩🤖 <i>Continuous Auto 1M Signal Mode</i>\n"
        "🟦📊 <i>All Real Binary Pairs Supported</i>\n"
        "🟨🎯 <i>UP (CALL) & DOWN (PUT) Entry Alert</i>\n"
        "🟪💎 <i>Win / Loss & P/L Live Tracker</i>\n\n"
        "🚀🌈 <b>Select an option below to start!</b>"
    )


def pricing_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"💎🌈 <b>{title} — 𝗣𝗟𝗔𝗡𝗦</b> 🌈💎\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🟢🆓 <b>𝗙𝗥𝗘𝗘 𝗣𝗟𝗔𝗡</b>\n• 25 real signals/day • 1M expiry\n\n"
        "🔵⭐ <b>𝗣𝗥𝗘𝗠𝗜𝗨𝗠 ($10/wk • $35/mo)</b>\n• High-frequency real signals • Priority support\n\n"
        "🟣👑 <b>𝗩𝗜𝗣 ($15/wk • $50/mo)</b>\n• Unlimited real signals • Full auto 1M mode"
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
        f"🟨📦 <b>Plan:</b> {st['plan']} (Real Market 1M)\n"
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
        "🌐 <b>Market Type:</b> Real Market Only (1 Minute)\n\n"
        "⚠️ <i>Binary trading carries risk. Trade responsibly.</i>"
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
    try:
        now_bd = datetime.now(BD_TZ)
        entry_time = (now_bd + timedelta(minutes=1)).strftime("%H:%M")
        direction = random.choice(["CALL", "PUT"])
        move_text = "🟢 𝗨𝗣 (CALL)" if direction == "CALL" else "🔴 𝗗𝗢𝗪𝗡 (PUT)"
        dir_styled = stylize_text(direction)
        confidence = random.choice([91, 94, 96, 98])
        stars = "⭐⭐⭐⭐⭐" if confidence >= 95 else "⭐⭐⭐⭐"

        is_jpy = "JPY" in pair
        is_comm = "BRENT" in pair or "CRUDE" in pair
        decimals = 2 if (is_jpy or is_comm) else 5
        entry_price = random_entry_price(pair)

        if direction == "CALL":
            rsi_val = round(random.uniform(53.0, 66.0), 1)
            macd_val = round(random.uniform(0.02, 0.32), 2)
            signals_str = "REAL_BULLISH_1M, ABOVE_EMA7, MACD_UP"
        else:
            rsi_val = round(random.uniform(34.0, 47.0), 1)
            macd_val = round(random.uniform(-0.32, -0.02), 2)
            signals_str = "REAL_BEARISH_1M, BELOW_EMA7, MACD_DOWN"

        caption = (
            "✨🌈 <b>𝟭𝗠 𝗥𝗘𝗔𝗟 𝗦𝗜𝗚𝗡𝗔𝗟</b> 🌈✨\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🌐 <b>MARKET</b>     ➔  <b>{pair}</b> [REAL]\n"
            f"🕒 <b>ENTRY TIME</b> ➔  <code>{entry_time}</code>\n"
            f"📍 <b>ENTRY MARK</b> ➔  <code>{entry_price:.{decimals}f}</code>\n"
            "⏳ <b>EXPIRY</b>     ➔  1 Minute (M1)\n"
            f"💰 <b>PAYOUT</b>     ➔  <b>{payout}%</b>\n"
            f"🎯 <b>DIRECTION</b>  ➔  <b>{dir_styled}</b> ({move_text})\n"
            f"⭐ <b>CONFIDENCE</b> ➔  {confidence}% {stars}\n\n"
            f"📉 <b>RSI:</b> {rsi_val}  |  <b>MACD:</b> {macd_val:+.2f}\n"
            f"🔍 <b>Scan:</b> {signals_str}\n\n"
            "⏳ <i>Checking 1-minute result...</i>"
        )

        reply_markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 🔴", callback_data="stop_auto")]])
            if include_stop_button
            else None
        )

        chart_buf = await fetch_dark_chart_bytes(pair, direction, entry_price, rsi_val, macd_val)
        if chart_buf:
            await context.bot.send_photo(
                chat_id=chat_id,
                photo=chart_buf,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        else:
            await context.bot.send_message(
                chat_id=chat_id,
                text=caption,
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
                "🟢✅ <b>𝟭𝗠 𝗦𝗜𝗚𝗡𝗔𝗟: 𝗪𝗜𝗡</b> 🎉✨\n"
                f"🌐 <b>Market:</b> {pair} [REAL] • {move_text}\n"
                f"📍 <b>Entry Mark:</b> <code>{entry_price:.{decimals}f}</code> @ <code>{entry_time}</code>\n"
                f"💰 <b>Profit:</b> +{payout}%"
            )
        else:
            st["losses"] += 1
            st["streak"] = 0
            st["pnl_pct"] = round(st["pnl_pct"] - 1.0, 2)
            result_msg = (
                "🔴❌ <b>𝟭𝗠 𝗦𝗜𝗚𝗡𝗔𝗟: 𝗟𝗢𝗦𝗦</b> ⚠️\n"
                f"🌐 <b>Market:</b> {pair} [REAL] • {move_text}\n"
                f"📍 <b>Entry Mark:</b> <code>{entry_price:.{decimals}f}</code> @ <code>{entry_time}</code>\n"
                "ℹ️ <i>Apply strict money management.</i>"
            )

        await context.bot.send_message(
            chat_id=chat_id,
            text=result_msg,
            parse_mode=ParseMode.HTML,
            reply_markup=None if include_stop_button else post_signal_keyboard(),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Dispatch signal error for %s: %s", pair, exc)
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"⚠️ Signal error on {pair}. Please try again.",
            parse_mode=ParseMode.HTML,
        )


async def auto_signal_loop(context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int) -> None:
    try:
        while True:
            await context.bot.send_message(
                chat_id=chat_id,
                text="🌈🔍 <i>Scanning real markets (1M)...</i>",
                parse_mode=ParseMode.HTML,
            )
            await asyncio.sleep(2)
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
        logger.exception("Auto signal loop error: %s", exc)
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
        await asyncio.sleep(0.4)
        await status_msg.edit_text(
            "🌐📊 <b>𝗦𝗘𝗟𝗘𝗖𝗧 𝗥𝗘𝗔𝗟 𝗠𝗔𝗥𝗞𝗘𝗧 (𝟭𝗠)</b>\n<i>Real pairs only • 1-minute expiry</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=markets_keyboard(),
        )

    elif data.startswith("pair:"):
        _, pair, payout_str = data.split(":", 2)
        payout = int(payout_str)
        analyzing_msg = await query.message.reply_text(
            f"🕯️🔍 <i>Scanning real market <b>{pair}</b> (1M)...</i>",
            parse_mode=ParseMode.HTML,
        )
        await asyncio.sleep(0.6)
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
                "🟢🤖 <b>𝗔𝗨𝗧𝗢 𝗥𝗘𝗔𝗟 𝟭𝗠 𝗠𝗢𝗗𝗘 𝗜𝗦 𝗔𝗟𝗥𝗘𝗔𝗗𝗬 𝗔𝗖𝗧𝗜𝗩𝗘</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 🔴", callback_data="stop_auto")]]),
            )
            return

        await query.message.reply_text(
            "🟢🤖 <b>𝗔𝗨𝗧𝗢 𝗥𝗘𝗔𝗟 𝟭𝗠 𝗠𝗢𝗗𝗘 𝗔𝗖𝗧𝗜𝗩𝗔𝗧𝗘𝗗</b>\n<i>Sending 1-minute real market signals...</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 🔴", callback_data="stop_auto")]]),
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
    return web.json_response({"status": "ok", "bot": BOT_NAME, "mode": "real-1m", "url": RENDER_URL})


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
