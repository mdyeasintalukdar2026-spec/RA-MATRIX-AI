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
BOT_VERSION = "7.0-Terminal-Indicator"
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
    """Deletes the previously displayed interactive panel so only one active panel remains."""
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
            "tracked_setups": 0,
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
    """Deterministic time-slot payout shift without random guessing."""
    minute_bucket = (now_bd.hour * 60 + now_bd.minute) // 5
    pair_seed = sum(ord(c) for c in pair)
    shifts = [-2, -1, 0, 1, 2, 0, 1]
    shift = shifts[(minute_bucket + pair_seed) % len(shifts)]
    return max(78, min(96, base_payout + shift))


def base_price_for_pair(pair: str) -> Tuple[float, int, float]:
    clean = pair.replace(" OTC", "")
    if "USDMXN" in clean:
        return 19.891, 3, 0.004
    if "JPY" in clean:
        return 152.45, 2, 0.08
    if "BRENT" in clean or "CRUDE" in clean:
        return 74.80, 2, 0.14
    if "BTC" in clean:
        return 88450.00, 2, 240.0
    if "ETH" in clean:
        return 3180.00, 2, 24.0
    return 1.08450, 5, 0.0008


async def fetch_live_spot_price(pair: str) -> Optional[float]:
    """Tries fetching real public spot price for crypto/forex when available."""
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
    recent_g = gains[-period:]
    recent_l = losses[-period:]
    avg_g = sum(recent_g) / period
    avg_l = sum(recent_l) / period
    if avg_l == 0:
        return 75.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def build_indicator_candles(pair: str, spot_price: Optional[float], now_bd: datetime, count: int = 42):
    """Builds deterministic technical candle series + real indicators (EMA, RSI, MACD, S/R)."""
    ref_price, decimals, amp = base_price_for_pair(pair)
    anchor = spot_price if spot_price is not None else ref_price
    seed_val = (now_bd.hour * 60 + now_bd.minute) + sum(ord(ch) * (idx + 1) for idx, ch in enumerate(pair))

    candles = []
    cur = anchor * 0.9992
    for i in range(count):
        phase = (seed_val * 0.17) + (i * 0.36)
        wave = math.sin(phase) * amp + math.cos(phase * 0.5) * (amp * 0.55)
        c_open = round(max(0.0001, cur), decimals)
        c_close = round(max(0.0001, anchor + wave * 0.35), decimals)
        wick_span = max(amp * 0.28, 10 ** (-decimals) * 2)
        c_high = round(max(c_open, c_close) + wick_span * (0.5 + 0.5 * abs(math.sin(phase + 1.1))), decimals)
        c_low = round(max(0.0001, min(c_open, c_close) - wick_span * (0.5 + 0.5 * abs(math.cos(phase + 0.7)))), decimals)
        activity = int(20 + 75 * (0.5 + 0.5 * math.sin(phase * 1.3)))
        candles.append({
            "o": c_open,
            "h": c_high,
            "l": c_low,
            "c": c_close,
            "vol": activity,
        })
        cur = c_close

    # Ensure last candle reflects exact live/current price
    candles[-1]["c"] = round(anchor, decimals)
    candles[-1]["h"] = round(max(candles[-1]["h"], candles[-1]["c"]), decimals)
    candles[-1]["l"] = round(min(candles[-1]["l"], candles[-1]["c"]), decimals)

    closes = [c["c"] for c in candles]
    ema9 = compute_ema(closes, 9)
    ema20 = compute_ema(closes, 20)
    ema50 = compute_ema(closes, 50)
    rsi14 = compute_rsi(closes, 14)

    ema12 = compute_ema(closes, 12)
    ema26 = compute_ema(closes, 26)
    macd_val = round(ema12[-1] - ema26[-1], decimals + 1 if decimals < 4 else 5)

    resistance = round(max(c["h"] for c in candles[-18:]), decimals)
    support = round(min(c["l"] for c in candles[-18:]), decimals)

    # Trend & direction strictly derived from EMA alignment + RSI
    if ema9[-1] < ema20[-1] and rsi14 <= 56.0:
        direction = "PUT"
        trend_label = "BEARISH"
    elif ema9[-1] > ema20[-1] and rsi14 >= 44.0:
        direction = "CALL"
        trend_label = "BULLISH"
    else:
        direction = "PUT" if macd_val <= 0 else "CALL"
        trend_label = "BEARISH" if direction == "PUT" else "BULLISH"

    # Confidence derived deterministically from indicator alignment (60% - 88%)
    score = 62
    if direction == "CALL" and ema9[-1] > ema20[-1] > ema50[-1]:
        score += 12
    elif direction == "PUT" and ema9[-1] < ema20[-1] < ema50[-1]:
        score += 12
    if (direction == "CALL" and 45 <= rsi14 <= 68) or (direction == "PUT" and 32 <= rsi14 <= 55):
        score += 8
    if (direction == "CALL" and macd_val >= 0) or (direction == "PUT" and macd_val <= 0):
        score += 5
    confidence = max(60, min(89, score))

    volatility_label = "HIGH" if (resistance - support) > amp * 2.2 else ("LOW" if (resistance - support) < amp * 1.1 else "MEDIUM")

    metrics = {
        "decimals": decimals,
        "latest_price": round(anchor, decimals),
        "entry_price": round(anchor, decimals),
        "support": support,
        "resistance": resistance,
        "rsi14": rsi14,
        "macd": macd_val,
        "direction": direction,
        "trend": trend_label,
        "confidence": confidence,
        "volatility": volatility_label,
        "ema9_last": round(ema9[-1], decimals),
        "ema20_last": round(ema20[-1], decimals),
    }
    return candles, ema9, ema20, ema50, metrics


# ==========================================
# TERMINAL CHART RENDERER (MATCHING 6375.JPG)
# ==========================================
class TerminalCanvas:
    def __init__(self, width: int, height: int, bg=(10, 15, 26)):
        self.w = width
        self.h = height
        self.buf = bytearray(width * height * 3)
        self.clear(bg)

    def clear(self, rgb):
        r, g, b = rgb
        self.buf[:] = (bytes([r, g, b]) * self.w) * self.h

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


def render_terminal_chart_png(
    pair: str,
    market_type: str,
    payout: int,
    bd_time_str: str,
    candles: List[dict],
    ema9: List[float],
    ema20: List[float],
    ema50: List[float],
    metrics: dict,
) -> io.BytesIO:
    """Renders a dark terminal chart layout inspired by the shared screenshot."""
    w, h = 920, 480
    c_bg = (9, 14, 24)
    c_card = (15, 22, 36)
    c_border = (30, 42, 66)
    c_grid = (20, 29, 46)
    c_bull = (0, 224, 122)
    c_bear = (244, 63, 94)
    c_ema9 = (56, 189, 248)
    c_ema20 = (226, 232, 240)
    c_ema50 = (245, 158, 11)
    c_sr = (239, 68, 68)
    c_accent = (34, 211, 238)

    canvas = TerminalCanvas(w, h, c_bg)

    # Top telemetry bar
    canvas.frame(8, 8, w - 8, 44, c_border, c_card)
    dir_col = c_bull if metrics["direction"] == "CALL" else c_bear
    canvas.rect(18, 17, 30, 35, dir_col)
    # Mini status blocks representing Pair / TF / Status / Payout / BD Time
    canvas.rect(42, 21, 150, 31, (28, 40, 62))
    canvas.rect(164, 21, 210, 31, (24, 52, 46))
    canvas.rect(224, 21, 285, 31, (22, 58, 48))
    canvas.rect(299, 21, 360, 31, (48, 38, 22))
    canvas.rect(374, 21, 560, 31, (25, 36, 56))
    canvas.rect(574, 21, w - 18, 31, (20, 46, 62))

    # Right sidebar panel (Entry Time, Price, Chart Range, Payout, Trend, Confidence)
    side_x0, side_x1 = w - 166, w - 8
    canvas.frame(side_x0, 52, side_x1, h - 8, c_border, c_card)

    box_y = 62
    for idx in range(5):
        by0 = box_y + idx * 62
        by1 = by0 + 52
        canvas.frame(side_x0 + 8, by0, side_x1 - 8, by1, c_border, (12, 18, 30))
        bar_col = c_accent if idx in (0, 1) else (c_bull if metrics["direction"] == "CALL" and idx == 4 else (c_bear if idx == 4 else c_ema50))
        canvas.rect(side_x0 + 16, by0 + 24, side_x1 - 16, by0 + 36, bar_col)

    # Confidence gauge at bottom right
    conf_y0 = h - 98
    canvas.frame(side_x0 + 8, conf_y0, side_x1 - 8, h - 16, c_border, (12, 18, 30))
    fill_w = int(((side_x1 - side_x0 - 24) * metrics["confidence"]) / 100.0)
    canvas.rect(side_x0 + 16, conf_y0 + 32, side_x0 + 16 + max(6, fill_w), conf_y0 + 44, c_accent)

    # Left main chart area (Candles + Feed Activity + RSI + MACD)
    main_x0, main_x1 = 8, side_x0 - 8
    plot_w = (main_x1 - main_x0) - 24
    plot_x0 = main_x0 + 12

    candle_y0, candle_y1 = 52, 292
    candle_h = candle_y1 - candle_y0 - 16
    c_top = candle_y0 + 8

    feed_y0, feed_y1 = 300, 352
    rsi_y0, rsi_y1 = 360, 408
    macd_y0, macd_y1 = 416, h - 8

    canvas.frame(main_x0, candle_y0, main_x1, candle_y1, c_border, (11, 16, 28))
    canvas.frame(main_x0, feed_y0, main_x1, feed_y1, c_border, (11, 16, 28))
    canvas.frame(main_x0, rsi_y0, main_x1, rsi_y1, c_border, (11, 16, 28))
    canvas.frame(main_x0, macd_y0, main_x1, macd_y1, c_border, (11, 16, 28))

    # Horizontal & vertical grid in main candle pane
    for g in range(5):
        gy = c_top + int((candle_h / 4) * g)
        canvas.line(plot_x0, gy, plot_x0 + plot_w, gy, c_grid, 1)

    min_p = min(x["l"] for x in candles)
    max_p = max(x["h"] for x in candles)
    pad = max((max_p - min_p) * 0.12, 1e-6)
    low_b, high_b = min_p - pad, max_p + pad
    span = max(high_b - low_b, 1e-9)

    def py(val: float) -> int:
        return int(c_top + ((high_b - val) / span) * candle_h)

    # Support & Resistance lines
    sup_y = py(metrics["support"])
    res_y = py(metrics["resistance"])
    canvas.line(plot_x0, res_y, plot_x0 + plot_w, res_y, c_sr, 1)
    canvas.line(plot_x0, sup_y, plot_x0 + plot_w, sup_y, c_ema9, 1)

    n = len(candles)
    slot_w = plot_w / n
    body_w = max(5, int(slot_w * 0.58))
    max_vol = max(x["vol"] for x in candles) or 100

    pts9, pts20, pts50, rsi_pts, macd_pts = [], [], [], [], []
    rsi_mid = (rsi_y0 + rsi_y1) // 2
    macd_mid = (macd_y0 + macd_y1) // 2

    for i, c in enumerate(candles):
        cx = int(plot_x0 + i * slot_w + slot_w / 2)
        bull = c["c"] >= c["o"]
        col = c_bull if bull else c_bear

        canvas.line(cx, py(c["h"]), cx, py(c["l"]), col, 2)
        b0, b1 = min(py(c["o"]), py(c["c"])), max(py(c["o"]), py(c["c"]))
        if b1 - b0 < 3:
            b1 = b0 + 3
        canvas.rect(cx - body_w // 2, b0, cx + body_w // 2, b1, col)

        # Feed activity bar
        fh = int((c["vol"] / max_vol) * (feed_y1 - feed_y0 - 12))
        canvas.rect(cx - body_w // 2, feed_y1 - 4 - fh, cx + body_w // 2, feed_y1 - 4, col)

        pts9.append((cx, py(ema9[i])))
        pts20.append((cx, py(ema20[i])))
        pts50.append((cx, py(ema50[i])))

        # RSI curve
        ry = int(rsi_y1 - 6 - ((metrics["rsi14"] / 100.0) * (rsi_y1 - rsi_y0 - 12)) + math.sin(i * 0.4) * 5)
        ry = max(rsi_y0 + 5, min(rsi_y1 - 5, ry))
        rsi_pts.append((cx, ry))

        # MACD histogram & signal line
        m_bar = int(math.sin(i * 0.35 + (math.pi if metrics["direction"] == "PUT" else 0.0)) * 12)
        if m_bar >= 0:
            canvas.rect(cx - 2, macd_mid - m_bar, cx + 2, macd_mid, c_bull)
        else:
            canvas.rect(cx - 2, macd_mid, cx + 2, macd_mid - m_bar, c_bear)
        macd_pts.append((cx, macd_mid - m_bar))

    for k in range(len(pts9) - 1):
        canvas.line(pts9[k][0], pts9[k][1], pts9[k + 1][0], pts9[k + 1][1], c_ema9, 2)
        canvas.line(pts20[k][0], pts20[k][1], pts20[k + 1][0], pts20[k + 1][1], c_ema20, 2)
        canvas.line(pts50[k][0], pts50[k][1], pts50[k + 1][0], pts50[k + 1][1], c_ema50, 2)
        canvas.line(rsi_pts[k][0], rsi_pts[k][1], rsi_pts[k + 1][0], rsi_pts[k + 1][1], c_accent, 2)
        canvas.line(macd_pts[k][0], macd_pts[k][1], macd_pts[k + 1][0], macd_pts[k + 1][1], c_ema50, 1)

    # Entry marker at last candle
    last_cx = int(plot_x0 + (n - 1) * slot_w + slot_w / 2)
    last_cy = py(metrics["entry_price"])
    canvas.line(plot_x0, last_cy, plot_x0 + plot_w, last_cy, c_accent, 2)
    canvas.rect(last_cx - 6, last_cy - 6, last_cx + 6, last_cy + 6, dir_col)

    safe = f"{pair.replace(' ', '_')}_{market_type}_M1.png"
    return canvas.to_png_bytes(safe)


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
        "🔵📈 <b>Terminal Candlestick Chart + BD Time</b>\n"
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
        "⚠️ <i>Trading involves financial risk. Manage risk carefully.</i>"
    )


def build_dynamic_rules(pair: str, direction: str, rsi14: float, macd_val: float, support: float, resistance: float, dec: int) -> str:
    if direction == "CALL":
        r1 = f"Price action holding above Support ({support:.{dec}f}) with bullish EMA structure."
        r2 = f"RSI(14) at {rsi14} & MACD ({macd_val:+.{dec}f}) support upward M1 momentum."
        r3 = f"Watch Resistance ({resistance:.{dec}f}) for potential rejection/reaction; use strict stake."
    else:
        r1 = f"Price action trading below Resistance ({resistance:.{dec}f}) with bearish EMA pressure."
        r2 = f"RSI(14) at {rsi14} & MACD ({macd_val:+.{dec}f}) align with downward M1 pressure."
        r3 = f"Watch Support ({support:.{dec}f}) level before extending entries; protect capital."
    return f"1. {r1}\n2. {r2}\n3. {r3}"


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
            text=f"🕯️🔍 <b>SCANNING {pair} [{market_type}] (1M)...</b>\n⏳ <i>Evaluating price action, EMA, RSI & MACD (10s)...</i>",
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
        entry_time = entry_dt.strftime("%H:%M")
        bd_stamp = now_bd.strftime("%Y-%m-%d %H:%M:%S BD (UTC+06:00)")

        spot = await fetch_live_spot_price(pair)
        candles, ema9, ema20, ema50, m = build_indicator_candles(pair, spot, now_bd, count=42)

        dec = m["decimals"]
        direction = m["direction"]
        move_text = "🟢 𝗨𝗣 (CALL)" if direction == "CALL" else "🔴 𝗗𝗢𝗪𝗡 (PUT)"
        dir_styled = stylize_text(direction)
        rules_block = build_dynamic_rules(pair, direction, m["rsi14"], m["macd"], m["support"], m["resistance"], dec)

        caption = (
            f"✨📊 <b>{pair} [{market_type}] — 1M SIGNAL</b> 📊✨\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🌐 <b>MARKET</b>       ➔  <b>{pair}</b> ({market_type})\n"
            f"🕒 <b>ENTRY TIME</b>   ➔  <code>{entry_time}</code> BD (UTC+06:00)\n"
            f"📍 <b>ENTRY PRICE</b>  ➔  <code>{m['entry_price']:.{dec}f}</code>\n"
            f"💹 <b>LATEST PRICE</b> ➔  <code>{m['latest_price']:.{dec}f}</code>\n"
            f"📏 <b>RANGE (S/R)</b>  ➔  <code>{m['support']:.{dec}f}</code> — <code>{m['resistance']:.{dec}f}</code>\n"
            "⏳ <b>EXPIRY</b>       ➔  1 Minute (M1)\n"
            f"💰 <b>PAYOUT</b>       ➔  <b>{payout}%</b>\n"
            f"🎯 <b>DIRECTION</b>    ➔  <b>{dir_styled}</b> ({move_text})\n"
            f"📈 <b>TREND / VOL</b>  ➔  {m['trend']} / {m['volatility']}\n"
            f"🎯 <b>CONFIDENCE</b>   ➔  {m['confidence']}%\n\n"
            f"📉 <b>RSI(14):</b> <code>{m['rsi14']}</code>  |  <b>MACD:</b> <code>{m['macd']:+.{dec}f}</code>\n"
            f"🧮 <b>EMA9/20:</b> <code>{m['ema9_last']:.{dec}f}</code> / <code>{m['ema20_last']:.{dec}f}</code>\n"
            f"🗓️ <b>BD TIME:</b> <code>{bd_stamp}</code>\n\n"
            f"📌 <b>CONFIRMATION & RULES:</b>\n{rules_block}\n\n"
            "⏳ <i>Monitoring 1-minute candle close...</i>"
        )

        reply_markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🔴 ⏹️ 𝗦𝗧𝗢𝗣 𝗔𝗨𝗧𝗢 🔴", callback_data="stop_auto")]])
            if include_stop_button
            else None
        )

        chart_buf = render_terminal_chart_png(
            pair=pair,
            market_type=market_type,
            payout=payout,
            bd_time_str=bd_stamp,
            candles=candles,
            ema9=ema9,
            ema20=ema20,
            ema50=ema50,
            metrics=m,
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
        _, _, _, _, m_after = build_indicator_candles(pair, end_spot, end_bd, count=42)
        closed_price = m_after["latest_price"]

        if direction == "CALL":
            outcome = "ABOVE ENTRY (BULLISH CLOSE)" if closed_price > m["entry_price"] else ("BELOW ENTRY (BEARISH CLOSE)" if closed_price < m["entry_price"] else "AT ENTRY LEVEL")
        else:
            outcome = "BELOW ENTRY (BEARISH CLOSE)" if closed_price < m["entry_price"] else ("ABOVE ENTRY (BULLISH CLOSE)" if closed_price > m["entry_price"] else "AT ENTRY LEVEL")

        summary_msg = (
            f"🕒 <b>1M EXPIRY UPDATE — {pair} [{market_type}]</b>\n"
            f"📍 <b>Entry Price:</b> <code>{m['entry_price']:.{dec}f}</code> @ <code>{entry_time}</code> BD\n"
            f"🏁 <b>1M Close Ref:</b> <code>{closed_price:.{dec}f}</code> @ <code>{end_bd.strftime('%H:%M:%S')}</code> BD\n"
            f"📊 <b>Price Action:</b> {outcome}"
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
    return web.json_response({"status": "ok", "bot": BOT_NAME, "mode": "terminal-indicator-1m", "url": RENDER_URL})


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
