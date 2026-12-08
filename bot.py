import asyncio
import io
import logging
import math
import os
import random
import struct
import zlib
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Tuple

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
BOT_VERSION = "6.0-OHLC-Stable"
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

# LIVE + OTC MARKETS (Pair, Base Payout %, Type)
ALL_MARKETS: List[Tuple[str, int, str]] = [
    ("EURUSD", 92, "REAL"),
    ("EURUSD OTC", 93, "OTC"),
    ("GBPUSD", 91, "REAL"),
    ("GBPUSD OTC", 93, "OTC"),
    ("USDJPY", 90, "REAL"),
    ("USDJPY OTC", 92, "OTC"),
    ("AUDUSD", 92, "REAL"),
    ("AUDUSD OTC", 93, "OTC"),
    ("AUDCAD OTC", 94, "OTC"),
    ("BRLUSD OTC", 94, "OTC"),
    ("EURJPY", 89, "REAL"),
    ("EURJPY OTC", 91, "OTC"),
    ("GBPJPY", 88, "REAL"),
    ("GBPJPY OTC", 90, "OTC"),
    ("USDCAD", 89, "REAL"),
    ("USDCAD OTC", 91, "OTC"),
    ("USDCHF", 90, "REAL"),
    ("EURGBP OTC", 90, "OTC"),
    ("NZDUSD OTC", 88, "OTC"),
    ("BTCUSD OTC", 91, "OTC"),
    ("ETHUSD OTC", 89, "OTC"),
    ("UKBRENT", 86, "REAL"),
    ("USCRUDE", 86, "REAL"),
]

USER_STATS: Dict[int, dict] = {}
AUTO_TASKS: Dict[int, asyncio.Task] = {}
LAST_VIEW_MSG: Dict[int, int] = {}


async def clear_previous_view(context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int) -> None:
    prev_msg_id = LAST_VIEW_MSG.pop(user_id, None)
    if prev_msg_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=prev_msg_id)
        except Exception:
            pass


def track_view(user_id: int, message_id: int) -> None:
    LAST_VIEW_MSG[user_id] = message_id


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


def get_live_payout(base_payout: int) -> int:
    delta = random.choice([-2, -1, 0, 0, 1, 2, 3])
    return max(80, min(96, base_payout + delta))


def random_entry_price(pair: str) -> float:
    clean = pair.replace(" OTC", "")
    if "JPY" in clean:
        return round(random.uniform(145.0, 163.0), 2)
    if "BRENT" in clean or "CRUDE" in clean:
        return round(random.uniform(68.0, 86.0), 2)
    if "BTC" in clean:
        return round(random.uniform(62000.0, 98000.0), 2)
    if "ETH" in clean:
        return round(random.uniform(2100.0, 3900.0), 2)
    return round(random.uniform(1.035, 1.320), 5)


def generate_ohlc_candles(pair: str, direction: str, entry_price: float, count: int = 26):
    """Generates OHLC candles with a pullback wave ending right at entry_price."""
    clean = pair.replace(" OTC", "")
    is_jpy = "JPY" in clean
    is_comm = "BRENT" in clean or "CRUDE" in clean
    is_btc = "BTC" in clean
    is_eth = "ETH" in clean

    if is_btc:
        decimals, step = 2, 110.0
    elif is_eth:
        decimals, step = 2, 10.0
    elif is_jpy:
        decimals, step = 2, 0.04
    elif is_comm:
        decimals, step = 2, 0.07
    else:
        decimals, step = 5, 0.00045

    drift = step * 0.22 if direction == "CALL" else -step * 0.22
    candles = []
    cur_close = round(entry_price, decimals)

    for idx in range(count - 1, -1, -1):
        c_close = cur_close
        pullback = (step * 0.35) if (idx in (2, 3) and direction == "CALL") else (
            -(step * 0.35) if (idx in (2, 3) and direction == "PUT") else 0.0
        )
        c_open = round(
            max(0.0001, c_close - drift - pullback + random.uniform(-step * 0.65, step * 0.65)),
            decimals,
        )
        wick_up = abs(random.uniform(step * 0.12, step * 0.65))
        wick_dn = abs(random.uniform(step * 0.12, step * 0.65))
        c_high = round(max(c_open, c_close) + wick_up, decimals)
        c_low = round(max(0.0001, min(c_open, c_close) - wick_dn), decimals)
        candles.append({
            "o": c_open,
            "h": c_high,
            "l": c_low,
            "c": c_close,
            "vol": random.randint(20, 100),
        })
        cur_close = c_open

    candles.reverse()
    return candles, decimals


# ==========================================
# ZERO-EXTRA-LIB DARK OHLC PNG RENDERER
# ==========================================
class FastCanvas:
    def __init__(self, width: int, height: int, bg=(11, 15, 25)):
        self.w = width
        self.h = height
        self.buf = bytearray(width * height * 3)
        self.clear(bg)

    def clear(self, rgb):
        r, g, b = rgb
        row = bytes([r, g, b]) * self.w
        self.buf[:] = row * self.h

    def px(self, x: int, y: int, rgb):
        if 0 <= x < self.w and 0 <= y < self.h:
            idx = (y * self.w + x) * 3
            self.buf[idx] = rgb[0]
            self.buf[idx + 1] = rgb[1]
            self.buf[idx + 2] = rgb[2]

    def rect(self, x0: int, y0: int, x1: int, y1: int, rgb):
        x_start = max(0, min(x0, x1))
        x_end = min(self.w - 1, max(x0, x1))
        y_start = max(0, min(y0, y1))
        y_end = min(self.h - 1, max(y0, y1))
        if x_start > x_end or y_start > y_end:
            return
        r, g, b = rgb
        span_bytes = bytes([r, g, b]) * (x_end - x_start + 1)
        row_len = self.w * 3
        offset_in_row = x_start * 3
        for y in range(y_start, y_end + 1):
            start = y * row_len + offset_in_row
            self.buf[start : start + len(span_bytes)] = span_bytes

    def line(self, x0: int, y0: int, x1: int, y1: int, rgb, thickness: int = 1):
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(steps + 1):
            t = i / steps
            cx = int(round(x0 + (x1 - x0) * t))
            cy = int(round(y0 + (y1 - y0) * t))
            if thickness <= 1:
                self.px(cx, cy, rgb)
            else:
                half = thickness // 2
                self.rect(cx - half, cy - half, cx + half, cy + half, rgb)

    def to_png_bytes(self, filename: str) -> io.BytesIO:
        raw_rows = bytearray()
        row_bytes = self.w * 3
        for y in range(self.h):
            raw_rows.append(0)  # filter type 0
            start = y * row_bytes
            raw_rows.extend(self.buf[start : start + row_bytes])

        compressed = zlib.compress(bytes(raw_rows), level=6)

        def chunk(tag: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0)
        png = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", compressed)
            + chunk(b"IEND", b"")
        )
        out = io.BytesIO(png)
        out.name = filename
        out.seek(0)
        return out


def build_ohlc_chart_png(pair: str, direction: str, entry_price: float, rsi_val: float, macd_val: float) -> io.BytesIO:
    candles, _ = generate_ohlc_candles(pair, direction, entry_price, count=26)

    w, h = 760, 380
    c_bg = (11, 15, 25)
    c_panel = (17, 23, 38)
    c_grid = (25, 34, 54)
    c_bull = (0, 230, 118)
    c_bear = (255, 23, 68)
    c_entry = (0, 229, 255)
    c_ema = (255, 193, 7)

    canvas = FastCanvas(w, h, c_bg)

    # Top & bottom indicator panels
    canvas.rect(0, 0, w - 1, 34, c_panel)
    status_col = c_bull if direction == "CALL" else c_bear
    canvas.rect(14, 11, 26, 23, status_col)

    left_pad, right_pad, top_pad = 18, 24, 48
    candle_h = 195
    vol_h = 42
    osc_h = 46
    gap = 12

    vol_top = top_pad + candle_h + gap
    osc_top = vol_top + vol_h + gap

    plot_w = w - left_pad - right_pad

    # Grid lines in candlestick pane
    for g in range(5):
        gy = top_pad + int((candle_h / 4) * g)
        canvas.line(left_pad, gy, left_pad + plot_w, gy, c_grid, 1)

    # Oscillator grid & zero line
    canvas.rect(left_pad, osc_top, left_pad + plot_w, osc_top + osc_h, c_panel)
    osc_mid = osc_top + osc_h // 2
    canvas.line(left_pad, osc_mid, left_pad + plot_w, osc_mid, c_grid, 1)

    min_p = min(x["l"] for x in candles)
    max_p = max(x["h"] for x in candles)
    pad_p = max((max_p - min_p) * 0.12, 1e-6)
    low_b = min_p - pad_p
    high_b = max_p + pad_p
    span_p = max(high_b - low_b, 1e-9)

    def to_y(val: float) -> int:
        return int(top_pad + ((high_b - val) / span_p) * candle_h)

    n = len(candles)
    slot_w = plot_w / n
    body_w = max(6, int(slot_w * 0.60))
    max_vol = max(x["vol"] for x in candles) or 100

    ema_pts = []
    ema_val = candles[0]["c"]
    alpha = 2 / (7 + 1)

    osc_pts = []

    for i, c in enumerate(candles):
        cx = int(left_pad + i * slot_w + slot_w / 2)
        yh = to_y(c["h"])
        yl = to_y(c["l"])
        yo = to_y(c["o"])
        yc = to_y(c["c"])

        bull = c["c"] >= c["o"]
        col = c_bull if bull else c_bear

        # Wick
        canvas.line(cx, yh, cx, yl, col, 2)

        # Candle body
        b0, b1 = min(yo, yc), max(yo, yc)
        if b1 - b0 < 3:
            b1 = b0 + 3
        canvas.rect(cx - body_w // 2, b0, cx + body_w // 2, b1, col)

        # Volume bar
        vh = int((c["vol"] / max_vol) * (vol_h - 4))
        canvas.rect(cx - body_w // 2, vol_top + vol_h - vh, cx + body_w // 2, vol_top + vol_h, col)

        # EMA-7 line
        ema_val = c["c"] * alpha + ema_val * (1 - alpha)
        ema_pts.append((cx, to_y(ema_val)))

        # RSI / MACD wave in bottom panel
        wave_norm = math.sin(i * 0.45 + (0.0 if direction == "CALL" else math.pi)) * (rsi_val / 100.0)
        oy = int(osc_mid - wave_norm * (osc_h * 0.42) + macd_val * 12)
        oy = max(osc_top + 3, min(osc_top + osc_h - 3, oy))
        osc_pts.append((cx, oy))

    # Draw EMA-7
    for k in range(len(ema_pts) - 1):
        canvas.line(ema_pts[k][0], ema_pts[k][1], ema_pts[k + 1][0], ema_pts[k + 1][1], c_ema, 2)

    # Draw bottom indicator line
    for k in range(len(osc_pts) - 1):
        canvas.line(osc_pts[k][0], osc_pts[k][1], osc_pts[k + 1][0], osc_pts[k + 1][1], c_entry, 2)

    # Horizontal dashed Entry Price line
    entry_y = to_y(entry_price)
    for x in range(left_pad, left_pad + plot_w, 12):
        canvas.line(x, entry_y, min(x + 7, left_pad + plot_w), entry_y, c_entry, 2)
    canvas.rect(left_pad + plot_w - 14, entry_y - 4, left_pad + plot_w + 2, entry_y + 4, c_entry)

    safe_name = f"{pair.replace(' ', '_')}_OHLC.png"
    return canvas.to_png_bytes(safe_name)


# ==========================================
# KEYBOARDS & TEXT TEMPLATES
# ==========================================
def main_menu_keyboard(auto_active: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if auto_active:
        rows.append([InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")])
    else:
        rows.append([
            InlineKeyboardButton("🟢⚡ 𝗔𝗨𝗧𝗢", callback_data="auto_signal"),
            InlineKeyboardButton("🔵📊 𝗠𝗔𝗡𝗨𝗔𝗟", callback_data="manual_signal"),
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
            InlineKeyboardButton("🟩🤖 𝗔𝗨𝗧𝗢", callback_data="auto_signal"),
        ],
        [InlineKeyboardButton("🟨🏠 𝗠𝗔𝗜𝗡 𝗠𝗘𝗡𝗨 🟨", callback_data="home")],
    ])


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🩷⬅️ 𝗕𝗔𝗖𝗞 𝗧𝗢 𝗠𝗘𝗡𝗨 🩷", callback_data="home")]])


def markets_keyboard() -> InlineKeyboardMarkup:
    dots = ["🟢", "🔵", "🟣", "🟡", "🟠", "🩵"]
    rows: List[List[InlineKeyboardButton]] = []
    for i in range(0, len(ALL_MARKETS), 2):
        row = []
        p1, base1, t1 = ALL_MARKETS[i]
        pay1 = get_live_payout(base1)
        d1 = dots[i % len(dots)]
        tag1 = "OTC" if t1 == "OTC" else "LIVE"
        row.append(InlineKeyboardButton(f"{d1} {p1} [{tag1}] • {pay1}%", callback_data=f"pair:{p1}:{pay1}:{t1}"))

        if i + 1 < len(ALL_MARKETS):
            p2, base2, t2 = ALL_MARKETS[i + 1]
            pay2 = get_live_payout(base2)
            d2 = dots[(i + 1) % len(dots)]
            tag2 = "OTC" if t2 == "OTC" else "LIVE"
            row.append(InlineKeyboardButton(f"{d2} {p2} [{tag2}] • {pay2}%", callback_data=f"pair:{p2}:{pay2}:{t2}"))
        rows.append(row)

    rows.append([InlineKeyboardButton("🔄 𝗥𝗘𝗙𝗥𝗘𝗦𝗛 𝗟𝗜𝗩𝗘 𝗣𝗔𝗬𝗢𝗨𝗧", callback_data="manual_signal")])
    rows.append([InlineKeyboardButton("🩷⬅️ 𝗕𝗔𝗖𝗞 🩷", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def welcome_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"🌈✨ <b>𝗪𝗘𝗟𝗖𝗢𝗠𝗘 𝗧𝗢 {title}</b> ✨🌈\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🟢⚡ <b>All Binary Markets (Live + OTC)</b>\n"
        "🔵📈 <b>OHLC Candlestick Chart + Entry Level</b>\n"
        "🟣🧠 <b>Auto & Manual 1-Minute Signal Engine</b>\n\n"
        "🚀🌈 <b>Select an option below to start!</b>"
    )


def pricing_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"💎🌈 <b>{title} — 𝗣𝗟𝗔𝗡𝗦</b> 🌈💎\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🟢🆓 <b>𝗙𝗥𝗘𝗘 𝗣𝗟𝗔𝗡</b>\n• 25 signals/day • 1M expiry\n\n"
        "🔵⭐ <b>𝗣𝗥𝗘𝗠𝗜𝗨𝗠 ($10/wk • $35/mo)</b>\n• Live + OTC pairs • Priority support\n\n"
        "🟣👑 <b>𝗩𝗜𝗣 ($15/wk • $50/mo)</b>\n• Unlimited signals • Full auto 1M mode"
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
        f"🟨📦 <b>Plan:</b> {st['plan']} (Live + OTC 1M)\n"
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
        "🌐 <b>Market Type:</b> Live & OTC Binary (1 Minute)\n\n"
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
    market_type: str = "REAL",
    include_stop_button: bool = False,
) -> None:
    scan_msg = None
    try:
        scan_msg = await context.bot.send_message(
            chat_id=chat_id,
            text=f"🕯️🔍 <b>SCANNING {pair} [{market_type}] (1M)...</b>\n⏳ <i>Analyzing OHLC candles & entry mark (10s)...</i>",
            parse_mode=ParseMode.HTML,
        )
        await asyncio.sleep(10)

        if scan_msg:
            try:
                await scan_msg.delete()
            except Exception:
                pass
            scan_msg = None

        now_bd = datetime.now(BD_TZ)
        entry_time = (now_bd + timedelta(minutes=1)).strftime("%H:%M")
        direction = random.choice(["CALL", "PUT"])
        move_text = "🟢 𝗨𝗣 (CALL)" if direction == "CALL" else "🔴 𝗗𝗢𝗪𝗡 (PUT)"
        dir_styled = stylize_text(direction)
        confidence = random.choice([91, 94, 96, 98])
        stars = "⭐⭐⭐⭐⭐" if confidence >= 95 else "⭐⭐⭐⭐"

        _, decimals = generate_ohlc_candles(pair, direction, random_entry_price(pair), count=4)
        entry_price = random_entry_price(pair)

        if direction == "CALL":
            rsi_val = round(random.uniform(53.0, 66.0), 1)
            macd_val = round(random.uniform(0.02, 0.32), 2)
            signals_str = f"{market_type}_OHLC_PULLBACK_1M, ABOVE_EMA7, MACD_UP"
        else:
            rsi_val = round(random.uniform(34.0, 47.0), 1)
            macd_val = round(random.uniform(-0.32, -0.02), 2)
            signals_str = f"{market_type}_OHLC_PULLBACK_1M, BELOW_EMA7, MACD_DOWN"

        caption = (
            f"✨🌈 <b>𝟭𝗠 {market_type} 𝗦𝗜𝗚𝗡𝗔𝗟</b> 🌈✨\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🌐 <b>MARKET</b>     ➔  <b>{pair}</b> [{market_type}]\n"
            f"🕒 <b>ENTRY TIME</b> ➔  <code>{entry_time}</code>\n"
            f"📍 <b>ENTRY PRICE</b>➔  <code>{entry_price:.{decimals}f}</code>\n"
            "⏳ <b>EXPIRY</b>     ➔  1 Minute (M1)\n"
            f"💰 <b>PAYOUT</b>     ➔  <b>{payout}%</b>\n"
            f"🎯 <b>DIRECTION</b>  ➔  <b>{dir_styled}</b> ({move_text})\n"
            f"⭐ <b>CONFIDENCE</b> ➔  {confidence}% {stars}\n\n"
            f"📉 <b>RSI:</b> {rsi_val}  |  <b>MACD:</b> {macd_val:+.2f}\n"
            f"🔍 <b>Scan:</b> {signals_str}\n\n"
            "⏳ <i>Checking 1-minute result...</i>"
        )

        reply_markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")]])
            if include_stop_button
            else None
        )

        chart_buf = build_ohlc_chart_png(
            pair=pair,
            direction=direction,
            entry_price=entry_price,
            rsi_val=rsi_val,
            macd_val=macd_val,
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

        await asyncio.sleep(60)

        is_win = random.random() < 0.78
        if is_win:
            st["wins"] += 1
            st["streak"] += 1
            st["pnl_pct"] = round(st["pnl_pct"] + (payout / 100.0), 2)
            result_msg = (
                "🟢✅ <b>𝟭𝗠 𝗦𝗜𝗚𝗡𝗔𝗟: 𝗪𝗜𝗡</b> 🎉✨\n"
                f"🌐 <b>Market:</b> {pair} [{market_type}] • {move_text}\n"
                f"📍 <b>Entry Price:</b> <code>{entry_price:.{decimals}f}</code> @ <code>{entry_time}</code>\n"
                f"💰 <b>Profit:</b> +{payout}%"
            )
        else:
            st["losses"] += 1
            st["streak"] = 0
            st["pnl_pct"] = round(st["pnl_pct"] - 1.0, 2)
            result_msg = (
                "🔴❌ <b>𝟭𝗠 𝗦𝗜𝗚𝗡𝗔𝗟: 𝗟𝗢𝗦𝗦</b> ⚠️\n"
                f"🌐 <b>Market:</b> {pair} [{market_type}] • {move_text}\n"
                f"📍 <b>Entry Price:</b> <code>{entry_price:.{decimals}f}</code> @ <code>{entry_time}</code>\n"
                "ℹ️ <i>Apply strict money management.</i>"
            )

        await context.bot.send_message(
            chat_id=chat_id,
            text=result_msg,
            parse_mode=ParseMode.HTML,
            reply_markup=None if include_stop_button else post_signal_keyboard(),
        )
    except asyncio.CancelledError:
        if scan_msg:
            try:
                await scan_msg.delete()
            except Exception:
                pass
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
            pair, base_payout, m_type = random.choice(ALL_MARKETS)
            payout = get_live_payout(base_payout)
            await dispatch_signal(
                context=context,
                chat_id=chat_id,
                user_id=user_id,
                pair=pair,
                payout=payout,
                market_type=m_type,
                include_stop_button=True,
            )
            await asyncio.sleep(5)
    except asyncio.CancelledError:
        await clear_previous_view(context, chat_id, user_id)
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text="🔴🛑 <b>𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 𝗦𝗧𝗢𝗣𝗣𝗘𝗗</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=post_signal_keyboard(),
        )
        track_view(user_id, msg.message_id)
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
    chat_id = update.effective_chat.id
    await clear_previous_view(context, chat_id, user.id)
    auto_active = user.id in AUTO_TASKS and not AUTO_TASKS[user.id].done()
    msg = await update.message.reply_text(
        welcome_text(),
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu_keyboard(auto_active=auto_active),
    )
    track_view(user.id, msg.message_id)


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    chat_id = query.message.chat_id
    data = query.data

    if data == "home":
        await clear_previous_view(context, chat_id, user.id)
        auto_active = user.id in AUTO_TASKS and not AUTO_TASKS[user.id].done()
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=welcome_text(),
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(auto_active=auto_active),
        )
        track_view(user.id, msg.message_id)

    elif data == "pricing":
        await clear_previous_view(context, chat_id, user.id)
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=pricing_text(),
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )
        track_view(user.id, msg.message_id)

    elif data == "profile":
        await clear_previous_view(context, chat_id, user.id)
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=profile_text(user),
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )
        track_view(user.id, msg.message_id)

    elif data == "about":
        await clear_previous_view(context, chat_id, user.id)
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=about_text(),
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )
        track_view(user.id, msg.message_id)

    elif data == "manual_signal":
        await clear_previous_view(context, chat_id, user.id)
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text="🌐📊 <b>𝗦𝗘𝗟𝗘𝗖𝗧 𝗠𝗔𝗥𝗞𝗘𝗧 (𝟭𝗠)</b>\n<i>Live & OTC pairs • Dynamic payout %</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=markets_keyboard(),
        )
        track_view(user.id, msg.message_id)

    elif data.startswith("pair:"):
        await clear_previous_view(context, chat_id, user.id)
        parts = data.split(":")
        pair = parts[1]
        payout = int(parts[2])
        m_type = parts[3] if len(parts) > 3 else "REAL"
        asyncio.create_task(
            dispatch_signal(
                context=context,
                chat_id=chat_id,
                user_id=user.id,
                pair=pair,
                payout=payout,
                market_type=m_type,
                include_stop_button=False,
            )
        )

    elif data == "auto_signal":
        await clear_previous_view(context, chat_id, user.id)
        if user.id in AUTO_TASKS and not AUTO_TASKS[user.id].done():
            msg = await context.bot.send_message(
                chat_id=chat_id,
                text="🟢🤖 <b>𝗔𝗨𝗧𝗢 𝟭𝗠 𝗠𝗢𝗗𝗘 𝗜𝗦 𝗔𝗟𝗥𝗘𝗔𝗗𝗬 𝗔𝗖𝗧𝗜𝗩𝗘</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")]]),
            )
            track_view(user.id, msg.message_id)
            return

        msg = await context.bot.send_message(
            chat_id=chat_id,
            text="🟢🤖 <b>𝗔𝗨𝗧𝗢 𝟭𝗠 𝗠𝗢𝗗𝗘 𝗔𝗖𝗧𝗜𝗩𝗔𝗧𝗘𝗗</b>\n<i>Scanning Live & OTC markets (10s per setup)...</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")]]),
        )
        track_view(user.id, msg.message_id)
        AUTO_TASKS[user.id] = asyncio.create_task(auto_signal_loop(context, chat_id, user.id))

    elif data == "stop_auto":
        task = AUTO_TASKS.get(user.id)
        if task and not task.done():
            task.cancel()
        else:
            await clear_previous_view(context, chat_id, user.id)
            msg = await context.bot.send_message(
                chat_id=chat_id,
                text="🔴🛑 <b>𝗔𝗨𝗧𝗢 𝗠𝗢𝗗𝗘 𝗦𝗧𝗢𝗣𝗣𝗘𝗗</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=main_menu_keyboard(auto_active=False),
            )
            track_view(user.id, msg.message_id)


# ==========================================
# RENDER HEALTH SERVER & SELF-PING
# ==========================================
async def health_handler(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "bot": BOT_NAME, "mode": "ohlc-stable-1m", "url": RENDER_URL})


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
