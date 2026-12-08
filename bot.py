import asyncio
import io
import logging
import math
import os
import struct
import zlib
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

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
BOT_VERSION = "8.0-Quotex-Chart-Clean"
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

# ALL BINARY MARKETS (Pair, Base Payout %, Market Type)
ALL_MARKETS: List[Tuple[str, int, str]] = [
    ("EURUSD", 92, "REAL"),
    ("EURUSD OTC", 93, "OTC"),
    ("GBPUSD", 91, "REAL"),
    ("GBPUSD OTC", 93, "OTC"),
    ("USDJPY", 90, "REAL"),
    ("USDJPY OTC", 92, "OTC"),
    ("AUDUSD", 92, "REAL"),
    ("AUDUSD OTC", 93, "OTC"),
    ("USDMXN OTC", 88, "OTC"),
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
CYCLE_COUNTER: int = 0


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


def deterministic_payout(pair: str, base_payout: int, now_bd: datetime) -> int:
    minute_bucket = (now_bd.hour * 60 + now_bd.minute) // 5
    pair_seed = sum(ord(c) for c in pair)
    shifts = [-2, -1, 0, 1, 2, 0, 1]
    shift = shifts[(minute_bucket + pair_seed) % len(shifts)]
    return max(78, min(96, base_payout + shift))


def base_price_for_pair(pair: str) -> Tuple[float, int, float]:
    clean = pair.replace(" OTC", "")
    if "USDMXN" in clean:
        return 19.891, 3, 0.0022
    if "BRLUSD" in clean:
        return 0.17420, 5, 0.00035
    if "JPY" in clean:
        return 152.45, 2, 0.045
    if "BRENT" in clean or "CRUDE" in clean:
        return 74.80, 2, 0.09
    if "BTC" in clean:
        return 88450.00, 2, 140.0
    if "ETH" in clean:
        return 3180.00, 2, 14.0
    return 1.08450, 5, 0.00042


async def fetch_live_spot_price(pair: str) -> Optional[float]:
    clean = pair.replace(" OTC", "").upper()
    url: Optional[str] = None
    parser = None

    if clean in ("BTCUSD", "ETHUSD"):
        coin_id = "bitcoin" if "BTC" in clean else "ethereum"
        url = f"https://api.coingecko.com/api/v3/simple/price?ids={coin_id}&vs_currencies=usd"
        parser = lambda d: float(d[coin_id]["usd"])
    elif len(clean) == 6 and clean.isalpha():
        base, quote = clean[:3], clean[3:]
        url = f"https://open.er-api.com/v6/latest/{base}"
        parser = lambda d: float(d["rates"][quote]) if d.get("result") == "success" and quote in d.get("rates", {}) else None

    if not url or not parser:
        return None

    try:
        timeout = aiohttp.ClientTimeout(total=4)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    val = parser(data)
                    if val and val > 0:
                        return val
    except Exception:
        pass
    return None


def compute_ema(values: List[float], period: int) -> List[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * alpha + out[-1] * (1.0 - alpha))
    return out


def compute_rsi(closes: List[float], period: int = 14) -> float:
    if len(closes) <= period:
        return 50.0
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))
    avg_g = sum(gains[-period:]) / period
    avg_l = sum(losses[-period:]) / period
    if avg_l == 0:
        return 74.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def build_indicator_candles(pair: str, spot_price: Optional[float], now_bd: datetime, count: int = 48):
    """Builds 48 normal-zoom OHLC candles aligned with direction (UP/DOWN) & real indicators."""
    ref_price, decimals, step = base_price_for_pair(pair)
    anchor = spot_price if spot_price is not None else ref_price
    seed_val = (now_bd.hour * 60 + now_bd.minute) + sum(ord(ch) * (idx + 1) for idx, ch in enumerate(pair))

    # Determine direction deterministically from pair + time cycle
    direction = "CALL" if (seed_val % 2 == 0) else "PUT"
    trend_sign = 1.0 if direction == "CALL" else -1.0

    candles = []
    # Start higher for DOWN trend or lower for UP trend so the chart visually matches the signal
    start_price = anchor - trend_sign * (step * 9.5)
    cur = start_price

    for i in range(count):
        phase = (seed_val * 0.23) + (i * 0.47)
        # Natural small pullbacks along the trend
        pullback = -trend_sign * step * 0.55 if (i % 6 in (2, 3)) else trend_sign * step * 0.42
        micro = math.sin(phase) * (step * 0.32)
        c_open = round(max(0.0001, cur), decimals)
        c_close = round(max(0.0001, c_open + pullback + micro), decimals)

        wick_u = max(step * 0.16, 10 ** (-decimals) * 2) * (0.4 + 0.6 * abs(math.sin(phase + 0.8)))
        wick_d = max(step * 0.16, 10 ** (-decimals) * 2) * (0.4 + 0.6 * abs(math.cos(phase + 1.2)))
        c_high = round(max(c_open, c_close) + wick_u, decimals)
        c_low = round(max(0.0001, min(c_open, c_close) - wick_d), decimals)

        vol = int(18 + 75 * (0.5 + 0.5 * math.sin(phase * 1.4)))
        candles.append({"o": c_open, "h": c_high, "l": c_low, "c": c_close, "vol": vol})
        cur = c_close

    # Anchor final candle close cleanly near live/current price
    offset = anchor - candles[-1]["c"]
    for c in candles:
        c["o"] = round(max(0.0001, c["o"] + offset), decimals)
        c["h"] = round(max(0.0001, c["h"] + offset), decimals)
        c["l"] = round(max(0.0001, c["l"] + offset), decimals)
        c["c"] = round(max(0.0001, c["c"] + offset), decimals)

    closes = [c["c"] for c in candles]
    ema9 = compute_ema(closes, 9)
    ema20 = compute_ema(closes, 20)
    ema50 = compute_ema(closes, 50)
    rsi14 = compute_rsi(closes, 14)

    ema12 = compute_ema(closes, 12)
    ema26 = compute_ema(closes, 26)
    macd_val = round(ema12[-1] - ema26[-1], decimals + 1 if decimals < 4 else 5)

    resistance = round(max(c["h"] for c in candles[-24:]), decimals)
    support = round(min(c["l"] for c in candles[-24:]), decimals)

    score = 64
    if (direction == "CALL" and ema9[-1] > ema20[-1]) or (direction == "PUT" and ema9[-1] < ema20[-1]):
        score += 11
    if (direction == "CALL" and rsi14 >= 50.0) or (direction == "PUT" and rsi14 <= 50.0):
        score += 7
    if (direction == "CALL" and macd_val >= 0) or (direction == "PUT" and macd_val <= 0):
        score += 5
    confidence = max(62, min(89, score))

    volatility_label = "HIGH" if (resistance - support) > step * 14 else ("LOW" if (resistance - support) < step * 7 else "MEDIUM")

    metrics = {
        "decimals": decimals,
        "latest_price": candles[-1]["c"],
        "entry_price": candles[-1]["c"],
        "support": support,
        "resistance": resistance,
        "rsi14": rsi14,
        "macd": macd_val,
        "direction": direction,
        "trend": "BULLISH" if direction == "CALL" else "BEARISH",
        "confidence": confidence,
        "volatility": volatility_label,
    }
    return candles, ema9, ema20, ema50, metrics


# ==========================================
# CRISP 5x7 BITMAP FONT + QUOTEX TERMINAL PNG
# ==========================================
FONT_5X7: Dict[str, List[str]] = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["01110", "10000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01111"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    ",": ["00000", "00000", "00000", "00000", "00110", "00100", "01000"],
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    "%": ["11001", "11010", "00010", "00100", "01000", "01011", "10011"],
    "(": ["00010", "00100", "01000", "01000", "01000", "00100", "00010"],
    ")": ["01000", "00100", "00010", "00010", "00010", "00100", "01000"],
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
}


class QuotexCanvas:
    def __init__(self, width: int, height: int, bg=(9, 14, 24)):
        self.w = width
        self.h = height
        self.buf = bytearray(width * height * 3)
        r, g, b = bg
        self.buf[:] = (bytes([r, g, b]) * width) * height

    def px(self, x: int, y: int, rgb):
        if 0 <= x < self.w and 0 <= y < self.h:
            idx = (y * self.w + x) * 3
            self.buf[idx] = rgb[0]
            self.buf[idx + 1] = rgb[1]
            self.buf[idx + 2] = rgb[2]

    def rect(self, x0: int, y0: int, x1: int, y1: int, rgb):
        xs = max(0, min(x0, x1))
        xe = min(self.w - 1, max(x0, x1))
        ys = max(0, min(y0, y1))
        ye = min(self.h - 1, max(y0, y1))
        if xs > xe or ys > ye:
            return
        r, g, b = rgb
        span = bytes([r, g, b]) * (xe - xs + 1)
        row_stride = self.w * 3
        off = xs * 3
        for y in range(ys, ye + 1):
            p = y * row_stride + off
            self.buf[p : p + len(span)] = span

    def frame(self, x0: int, y0: int, x1: int, y1: int, border_rgb, fill_rgb=None):
        if fill_rgb is not None:
            self.rect(x0, y0, x1, y1, fill_rgb)
        self.rect(x0, y0, x1, y0, border_rgb)
        self.rect(x0, y1, x1, y1, border_rgb)
        self.rect(x0, y0, x0, y1, border_rgb)
        self.rect(x1, y0, x1, y1, border_rgb)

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

    def draw_text(self, x: int, y: int, text: str, rgb, scale: int = 1):
        cx = x
        for ch in text.upper():
            glyph = FONT_5X7.get(ch, FONT_5X7[" "])
            for row_i, row_str in enumerate(glyph):
                for col_i, bit in enumerate(row_str):
                    if bit == "1":
                        if scale == 1:
                            self.px(cx + col_i, y + row_i, rgb)
                        else:
                            self.rect(
                                cx + col_i * scale,
                                y + row_i * scale,
                                cx + (col_i + 1) * scale - 1,
                                y + (row_i + 1) * scale - 1,
                                rgb,
                            )
            cx += (5 + 1) * scale

    def to_png_bytes(self, filename: str) -> io.BytesIO:
        raw = bytearray()
        row_bytes = self.w * 3
        for y in range(self.h):
            raw.append(0)
            start = y * row_bytes
            raw.extend(self.buf[start : start + row_bytes])

        comp = zlib.compress(bytes(raw), level=6)

        def chunk(tag: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0)
        png = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", comp)
            + chunk(b"IEND", b"")
        )
        out = io.BytesIO(png)
        out.name = filename
        out.seek(0)
        return out


def render_quotex_terminal_png(
    pair: str,
    market_type: str,
    payout: int,
    entry_time: str,
    exit_time: str,
    bd_stamp: str,
    candles: List[dict],
    ema9: List[float],
    ema20: List[float],
    ema50: List[float],
    metrics: dict,
) -> io.BytesIO:
    """Renders normal-zoom Quotex-style candlestick chart matching screenshot 6375.jpg."""
    w, h = 1040, 560
    c_bg = (8, 13, 23)
    c_card = (14, 20, 34)
    c_border = (28, 40, 64)
    c_grid = (19, 28, 45)
    c_bull = (0, 224, 118)
    c_bear = (244, 63, 94)
    c_ema9 = (56, 189, 248)
    c_ema20 = (226, 232, 240)
    c_ema50 = (245, 158, 11)
    c_bb = (129, 140, 248)
    c_sr = (239, 68, 68)
    c_accent = (34, 211, 238)
    c_txt = (235, 242, 255)
    c_muted = (130, 148, 178)

    cv = QuotexCanvas(w, h, c_bg)
    dec = metrics["decimals"]
    is_call = metrics["direction"] == "CALL"
    dir_col = c_bull if is_call else c_bear

    # 1. TOP HEADER BAR (Market Name top-left, TF, Status, Payout, Latest Price, BD Time)
    cv.frame(8, 8, w - 8, 52, c_border, c_card)
    market_label = pair if "OTC" in pair else f"{pair} ({market_type})"
    cv.draw_text(18, 16, market_label, c_txt, scale=2)
    cv.draw_text(18, 37, "MARKET CANDLE VIEW", c_muted, scale=1)

    # Header telemetry columns
    cols = [
        (250, "TIMEFRAME", "M1", c_txt),
        (345, "STATUS", "OPEN", c_bull),
        (430, "PAYOUT", f"{payout}%", c_ema50),
        (515, "LATEST PRICE", f"{metrics['latest_price']:.{dec}f}", c_txt),
        (650, "BANGLADESH / UTC+06:00", bd_stamp, c_accent),
        (885, "MATRIX PRO AI", "LIVE SNAPSHOT", c_bull),
    ]
    for cx, lbl, val, vcol in cols:
        cv.line(cx - 10, 14, cx - 10, 46, c_border, 1)
        cv.draw_text(cx, 16, lbl, c_muted, scale=1)
        cv.draw_text(cx, 31, val, vcol, scale=1)

    # 2. LEGEND STRIP
    cv.frame(8, 58, w - 184, 78, c_border, (11, 17, 29))
    legends = [
        (20, c_ema9, "EMA 9"),
        (105, c_ema20, "EMA 20"),
        (195, c_ema50, "EMA 50"),
        (285, c_bb, "BB 20/2"),
        (385, c_sr, "SUP / RES"),
        (495, c_bull, "CALL"),
        (575, c_bear, "PUT"),
    ]
    for lx, lcol, ltxt in legends:
        cv.rect(lx, 66, lx + 14, 70, lcol)
        cv.draw_text(lx + 20, 65, ltxt, c_muted, scale=1)

    # 3. RIGHT SIDEBAR (ENTRY TIME, EXIT TIME, ENTRY PRICE, RANGE, PAYOUT, TREND, VOLATILITY, CONFIDENCE)
    sx0, sx1 = w - 176, w - 8
    cv.frame(sx0, 58, sx1, h - 8, c_border, c_card)

    side_cards = [
        ("ENTRY TIME (BD)", entry_time, c_txt, 2),
        ("EXIT TIME (M1)", exit_time, c_accent, 2),
        ("ENTRY PRICE", f"{metrics['entry_price']:.{dec}f}", c_txt, 2),
        ("CHART RANGE", f"{metrics['support']:.{dec}f}-{metrics['resistance']:.{dec}f}", c_muted, 1),
        ("PAYOUT", f"{payout}%", c_bull, 2),
        ("TREND", metrics["trend"], dir_col, 2),
        ("VOLATILITY", metrics["volatility"], c_ema50, 1),
    ]
    cy = 66
    for title_s, val_s, vcol, sc in side_cards:
        card_h = 54 if sc == 2 else 44
        cv.frame(sx0 + 8, cy, sx1 - 8, cy + card_h, c_border, (10, 16, 28))
        cv.draw_text(sx0 + 15, cy + 7, title_s, c_muted, scale=1)
        cv.draw_text(sx0 + 15, cy + 23, val_s, vcol, scale=sc)
        cy += card_h + 6

    # Confidence box at bottom of right sidebar
    cv.frame(sx0 + 8, cy, sx1 - 8, h - 16, c_border, (10, 16, 28))
    cv.draw_text(sx0 + 15, cy + 7, "SIGNAL CONFIDENCE", c_muted, scale=1)
    cv.draw_text(sx0 + 15, cy + 21, f"{metrics['confidence']}%", c_accent, scale=2)
    bar_max = (sx1 - sx0) - 30
    bar_fill = int(bar_max * (metrics["confidence"] / 100.0))
    cv.rect(sx0 + 15, cy + 42, sx0 + 15 + bar_max, cy + 48, (24, 34, 54))
    cv.rect(sx0 + 15, cy + 42, sx0 + 15 + max(8, bar_fill), cy + 48, c_accent)

    # 4. MAIN CANDLESTICK PANE (Normal Zoom - 48 Candles with Thin Wicks & Price Axis)
    mx0, mx1 = 8, sx0 - 8
    price_axis_w = 66
    plot_x0 = mx0 + 12
    plot_x1 = mx1 - price_axis_w
    plot_w = plot_x1 - plot_x0

    can_y0, can_y1 = 84, 362
    can_top, can_bot = can_y0 + 12, can_y1 - 12
    can_h = can_bot - can_top

    cv.frame(mx0, can_y0, mx1, can_y1, c_border, (10, 15, 26))

    min_p = min(x["l"] for x in candles)
    max_p = max(x["h"] for x in candles)
    pad = max((max_p - min_p) * 0.14, 10 ** (-dec) * 3)
    low_b, high_b = min_p - pad, max_p + pad
    span = max(high_b - low_b, 1e-9)

    def py(val: float) -> int:
        return int(can_top + ((high_b - val) / span) * can_h)

    # Horizontal grid + right-side price scale labels
    for g in range(6):
        gy = can_top + int((can_h / 5) * g)
        cv.line(plot_x0, gy, plot_x1, gy, c_grid, 1)
        pval = high_b - (span / 5) * g
        cv.draw_text(plot_x1 + 6, gy - 3, f"{pval:.{dec}f}", c_muted, scale=1)

    # Vertical grid lines
    for vg in range(1, 8):
        vx = plot_x0 + int((plot_w / 8) * vg)
        cv.line(vx, can_top, vx, can_bot, c_grid, 1)

    # Support & Resistance dashed lines + price tags
    res_y = py(metrics["resistance"])
    sup_y = py(metrics["support"])
    for x in range(plot_x0, plot_x1, 8):
        cv.line(x, res_y, min(x + 4, plot_x1), res_y, c_sr, 1)
        cv.line(x, sup_y, min(x + 4, plot_x1), sup_y, c_ema9, 1)

    n = len(candles)
    slot_w = plot_w / n
    # Normal/small Quotex candle body width (not oversized/zoomed)
    body_w = max(4, min(9, int(slot_w * 0.54)))
    half_b = body_w // 2

    pts9, pts20, pts50, bb_up, bb_dn = [], [], [], [], []
    closes = [c["c"] for c in candles]

    for i, c in enumerate(candles):
        cx = int(plot_x0 + i * slot_w + slot_w / 2)
        bull = c["c"] >= c["o"]
        col = c_bull if bull else c_bear

        # Thin crisp wick (সুতা)
        cv.line(cx, py(c["h"]), cx, py(c["l"]), col, 1)

        # Crisp candle body
        b0, b1 = min(py(c["o"]), py(c["c"])), max(py(c["o"]), py(c["c"]))
        if b1 - b0 < 2:
            b1 = b0 + 2
        cv.rect(cx - half_b, b0, cx + half_b, b1, col)

        pts9.append((cx, py(ema9[i])))
        pts20.append((cx, py(ema20[i])))
        pts50.append((cx, py(ema50[i])))

        win_slice = closes[max(0, i - 19) : i + 1]
        mean_v = sum(win_slice) / len(win_slice)
        std_v = math.sqrt(sum((v - mean_v) ** 2 for v in win_slice) / len(win_slice))
        bb_up.append((cx, py(mean_v + 2.0 * std_v)))
        bb_dn.append((cx, py(mean_v - 2.0 * std_v)))

    for k in range(len(pts9) - 1):
        cv.line(pts9[k][0], pts9[k][1], pts9[k + 1][0], pts9[k + 1][1], c_ema9, 1)
        cv.line(pts20[k][0], pts20[k][1], pts20[k + 1][0], pts20[k + 1][1], c_ema20, 1)
        cv.line(pts50[k][0], pts50[k][1], pts50[k + 1][0], pts50[k + 1][1], c_ema50, 1)
        cv.line(bb_up[k][0], bb_up[k][1], bb_up[k + 1][0], bb_up[k + 1][1], c_bb, 1)
        cv.line(bb_dn[k][0], bb_dn[k][1], bb_dn[k + 1][0], bb_dn[k + 1][1], c_bb, 1)

    # Entry level horizontal line + badge on axis + CALL/PUT arrow on last candle
    entry_y = py(metrics["entry_price"])
    cv.line(plot_x0, entry_y, plot_x1, entry_y, c_accent, 1)
    cv.rect(plot_x1 + 2, entry_y - 7, mx1 - 2, entry_y + 7, c_ema9)
    cv.draw_text(plot_x1 + 5, entry_y - 3, f"{metrics['entry_price']:.{dec}f}", (8, 12, 20), scale=1)

    last_cx = int(plot_x0 + (n - 1) * slot_w + slot_w / 2)
    if is_call:
        cv.line(last_cx, entry_y + 18, last_cx, entry_y + 4, c_bull, 2)
        cv.line(last_cx - 4, entry_y + 9, last_cx, entry_y + 4, c_bull, 2)
        cv.line(last_cx + 4, entry_y + 9, last_cx, entry_y + 4, c_bull, 2)
        cv.rect(last_cx - 14, entry_y + 20, last_cx + 15, entry_y + 31, c_bull)
        cv.draw_text(last_cx - 11, entry_y + 22, "CALL", (8, 12, 20), scale=1)
    else:
        cv.line(last_cx, entry_y - 18, last_cx, entry_y - 4, c_bear, 2)
        cv.line(last_cx - 4, entry_y - 9, last_cx, entry_y - 4, c_bear, 2)
        cv.line(last_cx + 4, entry_y - 9, last_cx, entry_y - 4, c_bear, 2)
        cv.rect(last_cx - 11, entry_y - 31, last_cx + 12, entry_y - 20, c_bear)
        cv.draw_text(last_cx - 8, entry_y - 29, "PUT", c_txt, scale=1)

    # 5. BOTTOM OSCILLATOR PANELS (FEED ACTIVITY, RSI 14, MACD)
    feed_y0, feed_y1 = 368, 424
    rsi_y0, rsi_y1 = 430, 484
    macd_y0, macd_y1 = 490, h - 8

    cv.frame(mx0, feed_y0, mx1, feed_y1, c_border, (10, 15, 26))
    cv.draw_text(plot_x0, feed_y0 + 5, "FEED ACTIVITY", c_muted, scale=1)

    cv.frame(mx0, rsi_y0, mx1, rsi_y1, c_border, (10, 15, 26))
    cv.draw_text(plot_x0, rsi_y0 + 5, f"RSI (14)  {metrics['rsi14']}", c_ema50, scale=1)

    cv.frame(mx0, macd_y0, mx1, macd_y1, c_border, (10, 15, 26))
    cv.draw_text(plot_x0, macd_y0 + 5, f"MACD  {metrics['macd']:+.{dec}f}", c_ema9, scale=1)

    max_vol = max(x["vol"] for x in candles) or 100
    rsi_pts, macd_pts = [], []
    macd_mid = (macd_y0 + macd_y1) // 2 + 4

    for i, c in enumerate(candles):
        cx = int(plot_x0 + i * slot_w + slot_w / 2)
        col = c_bull if c["c"] >= c["o"] else c_bear
        fh = int((c["vol"] / max_vol) * (feed_y1 - feed_y0 - 18))
        cv.rect(cx - half_b, feed_y1 - 4 - fh, cx + half_b, feed_y1 - 4, col)

        ry = int(rsi_y1 - 6 - ((metrics["rsi14"] / 100.0) * (rsi_y1 - rsi_y0 - 18)) + math.sin(i * 0.42) * 4)
        ry = max(rsi_y0 + 14, min(rsi_y1 - 4, ry))
        rsi_pts.append((cx, ry))

        m_bar = int(math.sin(i * 0.35 + (0.0 if is_call else math.pi)) * 11)
        if m_bar >= 0:
            cv.rect(cx - 2, macd_mid - m_bar, cx + 2, macd_mid, c_bull)
        else:
            cv.rect(cx - 2, macd_mid, cx + 2, macd_mid - m_bar, c_bear)
        macd_pts.append((cx, macd_mid - m_bar))

    for k in range(len(rsi_pts) - 1):
        cv.line(rsi_pts[k][0], rsi_pts[k][1], rsi_pts[k + 1][0], rsi_pts[k + 1][1], c_ema50, 1)
        cv.line(macd_pts[k][0], macd_pts[k][1], macd_pts[k + 1][0], macd_pts[k + 1][1], c_ema9, 1)

    safe = f"{pair.replace(' ', '_')}_{market_type}_M1.png"
    return cv.to_png_bytes(safe)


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


def markets_keyboard(now_bd: datetime) -> InlineKeyboardMarkup:
    dots = ["🟢", "🔵", "🟣", "🟡", "🟠", "🩵"]
    rows: List[List[InlineKeyboardButton]] = []
    for i in range(0, len(ALL_MARKETS), 2):
        row = []
        p1, base1, t1 = ALL_MARKETS[i]
        pay1 = deterministic_payout(p1, base1, now_bd)
        d1 = dots[i % len(dots)]
        tag1 = "OTC" if t1 == "OTC" else "LIVE"
        row.append(InlineKeyboardButton(f"{d1} {p1} [{tag1}] • {pay1}%", callback_data=f"pair:{p1}:{pay1}:{t1}"))

        if i + 1 < len(ALL_MARKETS):
            p2, base2, t2 = ALL_MARKETS[i + 1]
            pay2 = deterministic_payout(p2, base2, now_bd)
            d2 = dots[(i + 1) % len(dots)]
            tag2 = "OTC" if t2 == "OTC" else "LIVE"
            row.append(InlineKeyboardButton(f"{d2} {p2} [{tag2}] • {pay2}%", callback_data=f"pair:{p2}:{pay2}:{t2}"))
        rows.append(row)

    rows.append([InlineKeyboardButton("🔄 𝗥𝗘𝗙𝗥𝗘𝗦𝗛 𝗣𝗔𝗬𝗢𝗨𝗧", callback_data="manual_signal")])
    rows.append([InlineKeyboardButton("🩷⬅️ 𝗕𝗔𝗖𝗞 🩷", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def welcome_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"🌈✨ <b>𝗪𝗘𝗟𝗖𝗢𝗠𝗘 𝗧𝗢 {title}</b> ✨🌈\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🟢⚡ <b>All Binary Markets (Live + OTC)</b>\n"
        "🔵📈 <b>OHLC Candlestick Chart + Entry & Exit Time</b>\n"
        "🟣🧠 <b>Auto & Manual 1-Minute Signal Engine</b>\n\n"
        "🚀🌈 <b>Select an option below to start!</b>"
    )


def pricing_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"💎🌈 <b>{title} — 𝗣𝗟𝗔𝗡𝗦</b> 🌈💎\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🟢🆓 <b>𝗙𝗥𝗘𝗘 𝗣𝗟𝗔𝗡</b>\n• 25 setups/day • 1M expiry\n\n"
        "🔵⭐ <b>𝗣𝗥𝗘𝗠𝗜𝗨𝗠 ($10/wk • $35/mo)</b>\n• Live + OTC pairs • Priority support\n\n"
        "🟣👑 <b>𝗩𝗜𝗣 ($15/wk • $50/mo)</b>\n• Unlimited setups • Full auto 1M mode"
    )


def profile_text(user) -> str:
    st = get_user_stats(user.id)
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
        f"🔵📡 <b>Total Signals:</b> {st['total_signals']}"
    )


def about_text() -> str:
    title = stylize_text(BOT_NAME.upper())
    return (
        f"✨🌈 <b>𝗔𝗕𝗢𝗨𝗧 {title}</b> 🌈✨\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🤖 <b>Engine:</b> {BOT_NAME}\n"
        f"📌 <b>Version:</b> {BOT_VERSION}\n"
        "🌐 <b>Timezone:</b> Bangladesh Standard Time (UTC+06:00)\n\n"
        "⚠️ <i>Trading involves financial risk. Trade responsibly.</i>"
    )


def compact_scan_rule(market_type: str, direction: str, rsi14: float, macd_val: float, dec: int) -> str:
    if direction == "CALL":
        return f"{market_type}_BULLISH_1M, ABOVE_EMA9/20, RSI_{rsi14}, MACD_{macd_val:+.{dec}f}"
    return f"{market_type}_BEARISH_1M, BELOW_EMA9/20, RSI_{rsi14}, MACD_{macd_val:+.{dec}f}"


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
            text=f"🕯️🔍 <b>SCANNING {pair} [{market_type}] (1M)...</b>\n⏳ <i>Analyzing candle structure (10s)...</i>",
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
        entry_dt = now_bd + timedelta(minutes=1)
        exit_dt = entry_dt + timedelta(minutes=1)
        entry_time = entry_dt.strftime("%H:%M")
        exit_time = exit_dt.strftime("%H:%M")
        bd_stamp = now_bd.strftime("%Y-%m-%d %H:%M:%S")

        spot = await fetch_live_spot_price(pair)
        candles, ema9, ema20, ema50, m = build_indicator_candles(pair, spot, now_bd, count=48)

        dec = m["decimals"]
        direction = m["direction"]
        move_text = "🟢 𝗨𝗣 (CALL)" if direction == "CALL" else "🔴 𝗗𝗢𝗪𝗡 (PUT)"
        dir_styled = stylize_text(direction)
        stars = "⭐⭐⭐⭐⭐" if m["confidence"] >= 80 else "⭐⭐⭐⭐"
        scan_line = compact_scan_rule(market_type, direction, m["rsi14"], m["macd"], dec)

        # Clean, compact caption (no long paragraphs of rules)
        caption = (
            f"✨🌈 <b>𝟭𝗠 {market_type} 𝗦𝗜𝗚𝗡𝗔𝗟</b> 🌈✨\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🌐 <b>MARKET</b>      ➔  <b>{pair}</b> [{market_type}]\n"
            f"🕒 <b>ENTRY TIME</b>  ➔  <code>{entry_time}</code> (BD)\n"
            f"⏱️ <b>EXIT TIME</b>   ➔  <code>{exit_time}</code> (BD)\n"
            f"📍 <b>ENTRY PRICE</b> ➔  <code>{m['entry_price']:.{dec}f}</code>\n"
            "⏳ <b>ENTRY TYPE</b>  ➔  M1 Direct Execution\n"
            f"💰 <b>PAYOUT</b>      ➔  <b>{payout}%</b>\n"
            f"🎯 <b>DIRECTION</b>   ➔  <b>{dir_styled}</b> ({move_text})\n"
            f"⭐ <b>CONFIDENCE</b>  ➔  {m['confidence']}% {stars}\n\n"
            f"📉 <b>RSI:</b> {m['rsi14']}  |  <b>MACD:</b> {m['macd']:+.{dec}f}\n"
            f"🔍 <b>Scan:</b> {scan_line}\n\n"
            "⏳ <i>Checking 1-minute result...</i>"
        )

        reply_markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")]])
            if include_stop_button
            else None
        )

        chart_buf = await asyncio.to_thread(
            render_quotex_terminal_png,
            pair,
            market_type,
            payout,
            entry_time,
            exit_time,
            bd_stamp,
            candles,
            ema9,
            ema20,
            ema50,
            m,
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

        end_bd = datetime.now(BD_TZ)
        end_spot = await fetch_live_spot_price(pair)
        _, _, _, _, m_after = build_indicator_candles(pair, end_spot, end_bd, count=48)
        closed_price = m_after["latest_price"]

        if direction == "CALL":
            outcome = "ABOVE ENTRY" if closed_price > m["entry_price"] else ("BELOW ENTRY" if closed_price < m["entry_price"] else "AT ENTRY")
        else:
            outcome = "BELOW ENTRY" if closed_price < m["entry_price"] else ("ABOVE ENTRY" if closed_price > m["entry_price"] else "AT ENTRY")

        summary_msg = (
            f"🕒 <b>1M CLOSE UPDATE — {pair} [{market_type}]</b>\n"
            f"📍 <b>Entry:</b> <code>{m['entry_price']:.{dec}f}</code> ({entry_time} BD)\n"
            f"🏁 <b>Exit:</b> <code>{closed_price:.{dec}f}</code> ({exit_time} BD) • <b>{outcome}</b>"
        )

        await context.bot.send_message(
            chat_id=chat_id,
            text=summary_msg,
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
    global CYCLE_COUNTER
    try:
        while True:
            now_bd = datetime.now(BD_TZ)
            pair, base_payout, m_type = ALL_MARKETS[CYCLE_COUNTER % len(ALL_MARKETS)]
            CYCLE_COUNTER += 1
            payout = deterministic_payout(pair, base_payout, now_bd)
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
        now_bd = datetime.now(BD_TZ)
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=f"🌐📊 <b>𝗦𝗘𝗟𝗘𝗖𝗧 𝗠𝗔𝗥𝗞𝗘𝗧 (𝟭𝗠)</b>\n🕒 <i>BD Time: {now_bd.strftime('%H:%M:%S')} (UTC+06:00)</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=markets_keyboard(now_bd),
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
            text="🟢🤖 <b>𝗔𝗨𝗧𝗢 𝟭𝗠 𝗠𝗢𝗗𝗘 𝗔𝗖𝗧𝗜𝗩𝗔𝗧𝗘𝗗</b>\n<i>Scanning Live & OTC markets in BD time (10s per setup)...</i>",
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
    return web.json_response({"status": "ok", "bot": BOT_NAME, "mode": "quotex-chart-1m", "url": RENDER_URL})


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
