from __future__ import annotations

import html
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# ─── KONFIGURASI UTAMA ───
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "ut_multi_state.json")

DRY_RUN           = False
TIMEFRAMES        = ("15m", "30m", "1h")
TF_SECONDS        = {"15m": 900, "30m": 1800, "1h": 3600}
CANDLE_LIMIT      = 600
BUFFER_SECONDS    = 10
REQUEST_DELAY_SEC = 0.25

MIN_24H_QUOTE_VOL = 5_000_000.0
MAX_PAIRS         = 30            # 0 = semua pair lolos volume
MANUAL_WHITELIST: list[str] = []

ALERT_MODE          = "ALL"       # "ALL" | "HTF_ALIGNED" | "FULL_MTF_SYNC"
MAX_SIGNALS_PER_MSG = 15
MIN_SCORE_TO_SEND   = 0
ENABLE_COINGECKO    = True

# Default 1:1 UT Bot Improved [ATP] (Pine v6)
KEY_VALUE     = 2.0
ATR_LEN       = 14
USE_HA        = False
USE_ADAPTIVE  = False
ADAPT_LEN     = 100
ADAPT_MIN     = 0.7
ADAPT_MAX     = 1.5
USE_ADX       = False
ADX_LEN       = 14
ADX_MIN       = 20.0
USE_VOL       = False
VOL_LEN       = 20
VOL_MULT      = 1.0
USE_EMA200    = False
EMA_LEN       = 200
COOLDOWN_BARS = 0

HL_API_URL = "https://api.hyperliquid.xyz/info"
CG_BASE    = "https://api.coingecko.com/api/v3"
MONTHS_ID  = ("", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
WIB_TZ     = timezone(timedelta(hours=7))

CHAIN_LABELS = {
    "solana": "SOL", "ethereum": "ETH", "base": "BASE",
    "arbitrum-one": "ARB", "binance-smart-chain": "BSC",
    "optimism": "OP", "polygon-pos": "POL", "avalanche": "AVAX", "sui": "SUI",
}
CHAIN_PRIORITY = tuple(CHAIN_LABELS.keys())

_CANDLE_CACHE: dict[tuple[str, str], tuple[int, dict]] = {}
_CG_CACHE: dict[str, tuple[float, dict | None]] = {}


# ─── UTILITAS & HTTP ───
def safe_float(val) -> float:
    if val is None or val == "":
        return math.nan
    try:
        num = float(val)
        return num if math.isfinite(num) else math.nan
    except (TypeError, ValueError):
        return math.nan


def fmt_price(p: float) -> str:
    if math.isnan(p):
        return "-"
    ap = abs(p)
    if ap == 0:
        return "0"
    if ap >= 1000:
        return f"{p:,.2f}"
    if ap >= 1:
        return f"{p:.4f}".rstrip("0").rstrip(".")
    if ap >= 0.01:
        return f"{p:.5f}".rstrip("0").rstrip(".")
    decimals = min(10, max(5, 4 - math.floor(math.log10(ap))))
    return f"{p:.{decimals}f}".rstrip("0").rstrip(".")


def fmt_usd_compact(v: float) -> str:
    if math.isnan(v):
        return "-"
    av = abs(v)
    sign = "-" if v < 0 else ""
    if av >= 1e9:
        return f"{sign}${av / 1e9:.2f}B"
    if av >= 1e6:
        return f"{sign}${av / 1e6:.2f}M"
    if av >= 1e3:
        return f"{sign}${av / 1e3:.1f}K"
    return f"{sign}${av:,.0f}"


def fmt_dt(ts_sec: int) -> str:
    dt_utc = datetime.fromtimestamp(ts_sec, tz=timezone.utc)
    dt_wib = dt_utc.astimezone(WIB_TZ)
    return f"{dt_wib.day} {MONTHS_ID[dt_wib.month]} {dt_wib.year} • {dt_wib.strftime('%H:%M')} WIB ({dt_utc.strftime('%H:%M')} UTC)"


def fmt_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} dtk"
    if seconds < 3600:
        return f"{seconds // 60} mnt"
    h, m = seconds // 3600, (seconds % 3600) // 60
    return f"{h} jam {m} mnt" if m else f"{h} jam"


def score_bar(score: int) -> str:
    s = max(0, min(5, score))
    fill = "🟩" if s >= 4 else ("🟨" if s == 3 else ("🟧" if s == 2 else "🟥"))
    return fill * s + "⬜" * (5 - s)


def dir_icon(d: int) -> str:
    return "🟢" if d > 0 else ("🔴" if d < 0 else "⚪")


def hl_base_symbol(symbol: str) -> tuple[str, bool]:
    is_1000x = symbol.startswith("k") and len(symbol) > 2 and symbol[1:].isupper()
    return (symbol[1:] if is_1000x else symbol), is_1000x


def http_post_json(url: str, payload: dict, retries: int = 3, timeout: int = 20):
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "ut-perps-scanner/2.0"}
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            if (err.code == 429 or err.code >= 500) and attempt < retries - 1:
                time.sleep(1.5 * (2 ** attempt))
                continue
            raise RuntimeError(f"HTTP {err.code}: {err.read().decode('utf-8', errors='replace')[:200]}") from err
        except (urllib.error.URLError, TimeoutError) as err:
            if attempt < retries - 1:
                time.sleep(1.5 * (2 ** attempt))
                continue
            raise RuntimeError(f"Koneksi gagal: {err}") from err


def http_get_json(url: str, retries: int = 2, timeout: int = 10):
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0 (compatible; ut-perps-scanner/2.0)"}
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            if (err.code == 429 or err.code >= 500) and attempt < retries - 1:
                time.sleep(1.2 * (2 ** attempt))
                continue
            raise RuntimeError(f"HTTP {err.code}: {err.read().decode('utf-8', errors='replace')[:160]}") from err
        except (urllib.error.URLError, TimeoutError) as err:
            if attempt < retries - 1:
                time.sleep(1.2 * (2 ** attempt))
                continue
            raise RuntimeError(f"Koneksi gagal: {err}") from err


# ─── API HYPERLIQUID & COINGECKO ───
def fetch_perp_market_data() -> tuple[list[str], dict[str, dict]]:
    meta, ctxs = http_post_json(HL_API_URL, {"type": "metaAndAssetCtxs"})[:2]
    ctx_map: dict[str, dict] = {}
    pairs: list[tuple[str, float]] = []
    for info, ctx in zip(meta["universe"], ctxs):
        if info.get("isDelisted"):
            continue
        sym = str(info.get("name", ""))
        if not sym:
            continue
        vol_24h = safe_float(ctx.get("dayNtlVlm"))
        vol_sort = 0.0 if math.isnan(vol_24h) else vol_24h
        ctx_map[sym] = {
            "max_lev": info.get("maxLeverage"),
            "sz_decimals": info.get("szDecimals"),
            "mark_px": safe_float(ctx.get("markPx")),
            "oracle_px": safe_float(ctx.get("oraclePx")),
            "prev_day_px": safe_float(ctx.get("prevDayPx")),
            "day_ntl_vlm": vol_24h,
            "open_interest": safe_float(ctx.get("openInterest")),
            "funding": safe_float(ctx.get("funding")),
            "premium": safe_float(ctx.get("premium")),
        }
        if vol_sort >= MIN_24H_QUOTE_VOL:
            pairs.append((sym, vol_sort))

    if MANUAL_WHITELIST:
        umap = {k.upper(): k for k in ctx_map}
        return [umap[w.upper()] for w in MANUAL_WHITELIST if w.upper() in umap], ctx_map

    pairs.sort(key=lambda x: x[1], reverse=True)
    if MAX_PAIRS > 0:
        pairs = pairs[:MAX_PAIRS]
    return [p[0] for p in pairs], ctx_map


def fetch_raw_candles(symbol: str, timeframe: str, limit: int) -> list[dict]:
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - (limit + 5) * TF_SECONDS[timeframe] * 1000
    rows = http_post_json(HL_API_URL, {
        "type": "candleSnapshot",
        "req": {"coin": symbol, "interval": timeframe, "startTime": start_ms, "endTime": end_ms},
    })
    return [
        {"ts": int(r["t"]), "open": float(r["o"]), "high": float(r["h"]),
         "low": float(r["l"]), "close": float(r["c"]), "volume": float(r["v"])}
        for r in rows
    ]


def drop_unclosed_candles(candles: list[dict], tf_seconds: int) -> list[dict]:
    now_sec = time.time() - 2.0
    dedup: dict[int, dict] = {}
    for c in candles:
        ts_raw = float(c["ts"])
        ts_sec = ts_raw / 1000.0 if ts_raw > 1e11 else ts_raw
        if ts_sec + tf_seconds <= now_sec:
            ts_int = int(ts_sec)
            dedup[ts_int] = {**c, "ts": ts_int}
    return [dedup[k] for k in sorted(dedup)]


def fetch_coingecko_info(symbol: str) -> dict | None:
    if not ENABLE_COINGECKO:
        return None
    now = time.time()
    cached = _CG_CACHE.get(symbol)
    if cached and now - cached[0] < (86400 if cached[1] is not None else 1800):
        return cached[1]

    query_sym, is_1000x = hl_base_symbol(symbol)
    try:
        sdata = http_get_json(f"{CG_BASE}/search?query={urllib.parse.quote(query_sym)}")
        coins = [c for c in (sdata.get("coins") or []) if str(c.get("symbol", "")).upper() == query_sym.upper()]
        if not coins:
            _CG_CACHE[symbol] = (now, None)
            return None
        coins.sort(key=lambda c: (0 if isinstance(c.get("market_cap_rank"), int) else 1, c.get("market_cap_rank") or 999999))
        best = coins[0]
        coin_id = str(best.get("id") or "")
        info: dict = {
            "id": coin_id, "name": str(best.get("name") or query_sym),
            "symbol": str(best.get("symbol") or query_sym).upper(),
            "rank": best.get("market_cap_rank"), "is_1000x": is_1000x,
            "mcap": math.nan, "ath_chg": math.nan, "categories": [], "contracts": [],
        }
        if coin_id:
            try:
                detail = http_get_json(
                    f"{CG_BASE}/coins/{urllib.parse.quote(coin_id)}"
                    "?localization=false&tickers=false&market_data=true"
                    "&community_data=false&developer_data=false&sparkline=false"
                )
                info["name"] = str(detail.get("name") or info["name"])
                if detail.get("market_cap_rank"):
                    info["rank"] = detail.get("market_cap_rank")
                md = detail.get("market_data") or {}
                info["mcap"] = safe_float((md.get("market_cap") or {}).get("usd"))
                info["ath_chg"] = safe_float((md.get("ath_change_percentage") or {}).get("usd"))
                info["categories"] = [c.strip() for c in (detail.get("categories") or []) if isinstance(c, str) and c.strip()][:2]
                platforms = detail.get("platforms") or {}
                contracts = [
                    (CHAIN_LABELS[ch], platforms[ch].strip())
                    for ch in CHAIN_PRIORITY
                    if isinstance(platforms.get(ch), str) and platforms[ch].strip()
                ]
                if not contracts:
                    for ch, addr in platforms.items():
                        if ch and isinstance(addr, str) and addr.strip():
                            contracts.append((ch.upper(), addr.strip()))
                            if len(contracts) >= 2:
                                break
                info["contracts"] = contracts[:2]
            except Exception as err:
                print(f"  [CG detail] {symbol}: {err}", flush=True)
        _CG_CACHE[symbol] = (now, info)
        return info
    except Exception as err:
        print(f"  [CG] {symbol}: {err}", flush=True)
        _CG_CACHE[symbol] = (now - 1500, None)
        return None


# ─── LOGIKA UT BOT (IDENTIK PINE V6) ───
def calc_sma(values: list[float], length: int) -> list[float]:
    out = [math.nan] * len(values)
    win: list[float] = []
    for i, v in enumerate(values):
        if math.isnan(v):
            win.clear()
            continue
        win.append(v)
        if len(win) > length:
            win.pop(0)
        if len(win) == length:
            out[i] = sum(win) / length
    return out


def calc_ema(values: list[float], length: int) -> list[float]:
    out = [math.nan] * len(values)
    alpha = 2.0 / (length + 1.0)
    seed: list[float] = []
    prev = math.nan
    for i, v in enumerate(values):
        if math.isnan(v):
            continue
        if math.isnan(prev):
            seed.append(v)
            if len(seed) == length:
                prev = sum(seed) / length
                out[i] = prev
        else:
            prev = alpha * v + (1.0 - alpha) * prev
            out[i] = prev
    return out


def calc_rma(values: list[float], length: int) -> list[float]:
    out = [math.nan] * len(values)
    seed: list[float] = []
    prev = math.nan
    for i, v in enumerate(values):
        if math.isnan(v):
            continue
        if math.isnan(prev):
            seed.append(v)
            if len(seed) == length:
                prev = sum(seed) / length
                out[i] = prev
        else:
            prev = (prev * (length - 1) + v) / length
            out[i] = prev
    return out


def calc_tr(highs: list[float], lows: list[float], closes: list[float], handle_na: bool) -> list[float]:
    n = len(closes)
    tr = [math.nan] * n
    for i in range(n):
        if i == 0:
            tr[i] = (highs[0] - lows[0]) if handle_na else math.nan
        else:
            tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
    return tr


def calc_adx(highs: list[float], lows: list[float], closes: list[float], length: int) -> list[float]:
    n = len(closes)
    tr = calc_tr(highs, lows, closes, handle_na=False)
    pdm, mdm = [math.nan] * n, [math.nan] * n
    for i in range(1, n):
        up, dn = highs[i] - highs[i - 1], lows[i - 1] - lows[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
    tr_r, p_r, m_r = calc_rma(tr, length), calc_rma(pdm, length), calc_rma(mdm, length)
    dx = [math.nan] * n
    for i in range(n):
        if math.isnan(tr_r[i]) or math.isnan(p_r[i]) or math.isnan(m_r[i]):
            continue
        p_di = 0.0 if tr_r[i] == 0 else 100.0 * p_r[i] / tr_r[i]
        m_di = 0.0 if tr_r[i] == 0 else 100.0 * m_r[i] / tr_r[i]
        tot = p_di + m_di
        dx[i] = 0.0 if tot == 0 else 100.0 * abs(p_di - m_di) / tot
    return calc_rma(dx, length)


def compute_ut_series(candles: list[dict]) -> list[dict]:
    n = len(candles)
    opens  = [float(c["open"]) for c in candles]
    highs  = [float(c["high"]) for c in candles]
    lows   = [float(c["low"]) for c in candles]
    closes = [float(c["close"]) for c in candles]
    vols   = [float(c.get("volume", 0.0)) for c in candles]
    src    = [(opens[i] + highs[i] + lows[i] + closes[i]) / 4.0 if USE_HA else closes[i] for i in range(n)]

    atr_val = calc_rma(calc_tr(highs, lows, closes, handle_na=True), ATR_LEN)
    atr_avg = calc_sma(atr_val, ADAPT_LEN)
    adx_val = calc_adx(highs, lows, closes, ADX_LEN)
    vol_avg = calc_sma(vols, VOL_LEN)
    ema200  = calc_ema(closes, EMA_LEN)

    stops, pos_arr = [math.nan] * n, [0] * n
    buy_raw, sell_raw = [False] * n, [False] * n

    for i in range(n):
        prev_pos = 0 if i == 0 else pos_arr[i - 1]
        if math.isnan(atr_val[i]):
            pos_arr[i] = prev_pos
            continue
        ratio = (atr_val[i] / atr_avg[i]) if (not math.isnan(atr_avg[i]) and atr_avg[i] > 0) else 1.0
        kv = KEY_VALUE * min(max(ratio, ADAPT_MIN), ADAPT_MAX) if USE_ADAPTIVE else KEY_VALUE
        n_loss = kv * atr_val[i]
        prev_stop = 0.0 if (i == 0 or math.isnan(stops[i - 1])) else stops[i - 1]
        sc = src[i]
        sp = src[i - 1] if i > 0 else math.nan

        if not math.isnan(sp) and sc > prev_stop and sp > prev_stop:
            stops[i] = max(prev_stop, sc - n_loss)
        elif not math.isnan(sp) and sc < prev_stop and sp < prev_stop:
            stops[i] = min(prev_stop, sc + n_loss)
        else:
            stops[i] = sc - n_loss if sc > prev_stop else sc + n_loss

        if i > 0 and not math.isnan(sp):
            pos_arr[i] = 1 if (sp < prev_stop and sc > prev_stop) else (-1 if (sp > prev_stop and sc < prev_stop) else prev_pos)
        else:
            pos_arr[i] = prev_pos

        if i > 0 and not math.isnan(stops[i - 1]) and not math.isnan(sp):
            buy_raw[i]  = (sc > stops[i]) and (sp <= stops[i - 1])
            sell_raw[i] = (sc < stops[i]) and (sp >= stops[i - 1])

    last_sig_bar = None
    rows: list[dict] = []
    for i in range(n):
        adx_ok = (not USE_ADX) or (not math.isnan(adx_val[i]) and adx_val[i] >= ADX_MIN)
        has_vol = vols[i] > 0
        vol_ok = (not USE_VOL) or (not has_vol) or (not math.isnan(vol_avg[i]) and vols[i] > vol_avg[i] * VOL_MULT)
        cd_ok = (last_sig_bar is None) or (i - last_sig_bar > COOLDOWN_BARS)

        buy_i = sell_i = False
        reason = ""
        if buy_raw[i] or sell_raw[i]:
            if not adx_ok:
                reason = "ADX"
            elif not vol_ok:
                reason = "VOL"
            elif not cd_ok:
                reason = "COOLDOWN"
            else:
                buy_i, sell_i = buy_raw[i], not buy_raw[i]
                last_sig_bar = i

        bar_dir = (1 if src[i] > stops[i] else (-1 if src[i] < stops[i] else 0)) if not math.isnan(stops[i]) else 0
        vol_ratio = vols[i] / vol_avg[i] if (vols[i] > 0 and not math.isnan(vol_avg[i]) and vol_avg[i] > 0) else math.nan
        ema_dir = 1 if (not math.isnan(ema200[i]) and closes[i] > ema200[i]) else (-1 if (not math.isnan(ema200[i]) and closes[i] < ema200[i]) else 0)
        rows.append({
            "ts": candles[i]["ts"],
            "time_utc": datetime.fromtimestamp(candles[i]["ts"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "close": closes[i], "stop": stops[i], "adx": adx_val[i], "ema200": ema200[i],
            "vol_ratio": vol_ratio, "ema_dir": ema_dir,
            "dir": pos_arr[i] if pos_arr[i] != 0 else bar_dir,
            "buy_raw": buy_raw[i], "sell_raw": sell_raw[i],
            "buy": buy_i, "sell": sell_i, "block_reason": reason,
        })
    return rows


# ─── FORMAT KARTU & TELEGRAM ───
def format_signal_card(c: dict, ctx: dict | None, cg: dict | None, is_test: bool = False) -> str:
    sym = str(c["symbol"])
    sym_esc = html.escape(sym)
    query_sym, is_1000x = hl_base_symbol(sym)
    header_icon = "🟢" if c["side"] == "BUY" else "🔴"
    tf_label = c["tf"].upper()
    mult_tag = "  <i>(1000x)</i>" if is_1000x else ""

    lines: list[str] = []
    if is_test:
        lines.append("🧪 <b>[TES TAMPILAN — bukan sinyal baru]</b>")
    lines.append(f"{header_icon} <b>{c['side']}  •  {sym_esc}</b>  <code>[{tf_label}]</code>{mult_tag}")

    if cg:
        rank_txt = f"  <i>(Rank #{cg['rank']})</i>" if cg.get("rank") else ""
        lines.append(f"🏷 <b>Nama:</b> {html.escape(cg['name'])}{rank_txt}")
        if cg.get("categories"):
            lines.append(f"🗂 <b>Kategori:</b> {html.escape(' • '.join(cg['categories']))}")
    else:
        lines.append("🏷 <b>Nama:</b> <i>Data CoinGecko tidak tersedia / tidak cocok</i>")

    max_lev = ctx.get("max_lev") if ctx else None
    lev_txt = f"  •  Max Lev <code>{max_lev}x</code>" if max_lev else ""
    lines.append(f"🌐 <b>Pasar:</b> Hyperliquid Perp (L1){lev_txt}")

    contracts = cg.get("contracts") if cg else []
    if contracts:
        lines.append("📄 <b>CA (kontrak spot):</b>")
        for ch_lbl, addr in contracts:
            lines.append(f"   • <b>{html.escape(ch_lbl)}:</b> <code>{html.escape(addr)}</code>")
        lines.append("   <i>⚠️ Cocokkan ticker sebelum beli spot</i>")
    else:
        lines.append("📄 <b>CA:</b> <i>Native L1 / tidak ada CA tunggal</i>")

    lines.append("━━━━━━━━━━━━━━━━")
    mtf_dirs = c.get("mtf_dirs") or {}
    mtf_detail = " • ".join(f"{t} {dir_icon(mtf_dirs.get(t, 0))}" for t in TIMEFRAMES)
    mtf_txt = "3/3 Searah ✅" if c["mtf_sync"] else ("Searah 1H 🟡" if c["htf_ok"] else "Melawan / Netral ⚪")
    ema_txt = "Di Atas ✅" if c.get("ema_dir", 0) > 0 else ("Di Bawah 🔻" if c.get("ema_dir", 0) < 0 else "-")

    lines.append(f"⏱ <b>Timeframe:</b> {tf_label}   |   🏆 <b>Skor:</b> {c['score']}/5  {score_bar(c['score'])}")
    lines.append(f"🧭 <b>Tren MTF:</b> {mtf_txt}  ({mtf_detail})")
    lines.append(f"📈 <b>EMA 200:</b> {ema_txt}\n")

    dist_txt = f"  ({(c['stop'] - c['close']) / c['close'] * 100.0:+.2f}%)" if (not math.isnan(c["stop"]) and c["close"] > 0) else ""
    adx = c["adx"]
    if math.isnan(adx):
        adx_txt = "-"
    elif adx >= 40:
        adx_txt = f"<code>{adx:.1f}</code>  🔥 Sangat Kuat"
    elif adx >= 25:
        adx_txt = f"<code>{adx:.1f}</code>  💪 Kuat"
    elif adx >= 20:
        adx_txt = f"<code>{adx:.1f}</code>  🟡 Sedang"
    else:
        adx_txt = f"<code>{adx:.1f}</code>  ⚪ Lemah"

    vol_r = c["vol_ratio"]
    if math.isnan(vol_r):
        vol_txt = "-"
    elif vol_r >= 1.5:
        vol_txt = f"<code>{vol_r:.1f}x</code>  🚀 Tinggi"
    elif vol_r >= 1.0:
        vol_txt = f"<code>{vol_r:.1f}x</code>  📈 Di atas rata²"
    else:
        vol_txt = f"<code>{vol_r:.1f}x</code>  📉 Rendah"

    lines.append(f"💵 <b>Close:</b> <code>{fmt_price(c['close'])}</code>")
    lines.append(f"🛑 <b>Trail Stop:</b> <code>{fmt_price(c['stop'])}</code>{dist_txt}")
    lines.append(f"📊 <b>ADX (14):</b> {adx_txt}")
    lines.append(f"📦 <b>Vol Candle:</b> {vol_txt}")

    if ctx:
        lines.append("━━━━━━━━━━━━━━━━")
        mark, oracle = ctx["mark_px"], ctx["oracle_px"]
        basis_txt = f"  <i>(basis {(mark - oracle) / oracle * 100.0:+.2f}%)</i>" if (not math.isnan(mark) and not math.isnan(oracle) and oracle > 0) else ""
        lines.append(f"💰 <b>Mark:</b> <code>{fmt_price(mark)}</code>  |  <b>Oracle:</b> <code>{fmt_price(oracle)}</code>{basis_txt}")

        prev_px = ctx["prev_day_px"]
        if not math.isnan(mark) and not math.isnan(prev_px) and prev_px > 0:
            chg_24 = (mark - prev_px) / prev_px * 100.0
            chg_icon, chg_txt = ("📈" if chg_24 >= 0 else "📉"), f"<code>{chg_24:+.2f}%</code>"
        else:
            chg_icon, chg_txt = "📉", "-"
        lines.append(f"{chg_icon} <b>24j:</b> {chg_txt}  |  <b>Vol 24j:</b> <code>{fmt_usd_compact(ctx['day_ntl_vlm'])}</code>")

        oi_coins = ctx["open_interest"]
        ref_px = oracle if not math.isnan(oracle) else mark
        oi_usd = oi_coins * ref_px if (not math.isnan(oi_coins) and not math.isnan(ref_px)) else math.nan
        lines.append(f"🧲 <b>Open Interest:</b> <code>{fmt_usd_compact(oi_usd)}</code>")

        fund = ctx["funding"]
        if not math.isnan(fund):
            who = "Long→Short" if fund > 0 else ("Short→Long" if fund < 0 else "Netral")
            lines.append(f"💸 <b>Funding:</b> <code>{fund * 100.0:+.4f}%</code>/jam  <i>({fund * 876000.0:+.1f}% APR • {who})</i>")
        else:
            lines.append("💸 <b>Funding:</b> -")

        if cg and (not math.isnan(cg["mcap"]) or not math.isnan(cg["ath_chg"])):
            ath_txt = f"  <i>(ATH {cg['ath_chg']:+.1f}%)</i>" if not math.isnan(cg["ath_chg"]) else ""
            lines.append(f"🏦 <b>Market Cap:</b> <code>{fmt_usd_compact(cg['mcap'])}</code>{ath_txt}")

    lines.append("━━━━━━━━━━━━━━━━")
    open_ts = int(c["ts"])
    close_ts = open_ts + TF_SECONDS[c["tf"]]
    sent_ts = int(time.time())
    age_close, age_open = max(0, sent_ts - close_ts), max(0, sent_ts - open_ts)
    status_waktu = f"✅ Segar ({fmt_duration(age_close)} dr tutup)" if age_close <= 300 else f"⚠️ Telat ({fmt_duration(age_close)} dr tutup)"

    lines.append(f"🕯 <b>Candle TV (Buka):</b> {fmt_dt(open_ts)}")
    lines.append(f"🔒 <b>Tutup (Valid):</b> {fmt_dt(close_ts)}")
    lines.append(f"⌛ <b>Umur:</b> {fmt_duration(age_open)} dr buka  •  {status_waktu}")
    lines.append(f"📨 <b>Dikirim:</b> <i>{fmt_dt(sent_ts)}</i>")

    hl_url = html.escape(f"https://app.hyperliquid.xyz/trade/{urllib.parse.quote(sym)}", quote=True)
    cg_id = cg.get("id") if cg else ""
    raw_cg = f"https://www.coingecko.com/en/coins/{urllib.parse.quote(cg_id)}" if cg_id else f"https://www.coingecko.com/en/search?query={urllib.parse.quote(query_sym)}"
    cg_url = html.escape(raw_cg, quote=True)
    ds_url = html.escape(f"https://dexscreener.com/search?q={urllib.parse.quote(query_sym)}", quote=True)
    lines.append(f'🔗 <a href="{hl_url}">Hyperliquid</a>  •  <a href="{cg_url}">CoinGecko</a>  •  <a href="{ds_url}">DexScreener</a>')
    return "\n".join(lines)


def send_telegram(text: str, parse_mode: str | None = "HTML") -> dict:
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN dan/atau TELEGRAM_CHAT_ID belum diatur sebagai environment variable.")
    if DRY_RUN:
        print("\n--- [DRY_RUN] ---\n" + text + "\n-----------------", flush=True)
        return {"ok": True, "result": {"message_id": 0}}
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    body: dict = {"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True}
    if parse_mode:
        body["parse_mode"] = parse_mode
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if resp.status != 200:
                raise RuntimeError(f"Telegram HTTP {resp.status}: {raw}")
            return json.loads(raw)
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"Telegram HTTP {err.code}: {err.read().decode('utf-8', errors='replace')[:350]}") from err


# ─── STATE, SCANNER & MODE CLI ───
def load_state() -> dict[str, int]:
    if not os.path.exists(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def save_state(state: dict[str, int]) -> None:
    tmp = f"{STATE_FILE}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def get_min_bars() -> int:
    return max(ATR_LEN, ADX_LEN * 2 if USE_ADX else ATR_LEN, ADAPT_LEN if USE_ADAPTIVE else 0, EMA_LEN if USE_EMA200 else 0) + 50


def get_tf_state(symbol: str, tf: str) -> dict | None:
    tf_sec = TF_SECONDS[tf]
    expected_ts = (((int(time.time()) - 2) // tf_sec) - 1) * tf_sec
    cached = _CANDLE_CACHE.get((symbol, tf))
    if cached and cached[0] == expected_ts:
        return cached[1]
    raw = fetch_raw_candles(symbol, tf, CANDLE_LIMIT)
    time.sleep(REQUEST_DELAY_SEC)
    closed = drop_unclosed_candles(raw, tf_sec)
    min_bars = get_min_bars()
    if len(closed) < min_bars:
        print(f"  [KURANG BAR] {symbol} {tf}: {len(closed)} bar (butuh >= {min_bars})", flush=True)
        return None
    latest = compute_ut_series(closed)[-1]
    if latest["ts"] == expected_ts:
        _CANDLE_CACHE[(symbol, tf)] = (expected_ts, latest)
    return latest


def score_candidate(sig_dir: int, tf: str, tf_map: dict[str, dict]) -> tuple[int, bool, bool]:
    st = tf_map[tf]
    d15 = tf_map.get("15m", {}).get("dir", 0)
    d30 = tf_map.get("30m", {}).get("dir", 0)
    d1h = tf_map.get("1h", {}).get("dir", 0)
    ema1h = tf_map.get("1h", {}).get("ema_dir", 0)
    mtf_sync = (d15 == d30 == d1h == sig_dir) and (d1h != 0)
    ema_ok = (st["ema_dir"] == sig_dir) if USE_EMA200 else True
    htf_ok = (d1h == sig_dir) if tf in ("15m", "30m") else (ema1h == sig_dir if USE_EMA200 else True)
    score = (
        (1 if htf_ok else 0)
        + (1 if mtf_sync else 0)
        + (1 if ema_ok else 0)
        + (1 if not math.isnan(st["adx"]) and st["adx"] >= 25.0 else 0)
        + (1 if not math.isnan(st["vol_ratio"]) and st["vol_ratio"] >= 1.5 else 0)
    )
    return score, htf_ok, mtf_sync


def scan_once() -> None:
    state = load_state()
    pending_state = dict(state)
    symbols, ctx_map = fetch_perp_market_data()
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S UTC')}] Scan {len(symbols)} pair Hyperliquid (mode={ALERT_MODE})...", flush=True)

    raw_count = 0
    blocked: dict[str, int] = {}
    candidates: list[dict] = []

    for sym in symbols:
        tf_map: dict[str, dict] = {}
        try:
            for tf in TIMEFRAMES:
                res = get_tf_state(sym, tf)
                if res:
                    tf_map[tf] = res
        except Exception as err:
            print(f"  [SKIP] {sym}: {err}", flush=True)
            continue

        htf_ready = ("1h" in tf_map) if ALERT_MODE == "HTF_ALIGNED" else (all(t in tf_map for t in TIMEFRAMES) if ALERT_MODE == "FULL_MTF_SYNC" else True)
        mtf_dirs = {t: tf_map[t]["dir"] for t in TIMEFRAMES if t in tf_map}

        for tf in TIMEFRAMES:
            st = tf_map.get(tf)
            if not st:
                continue
            key = f"{sym}|{tf}"
            if state.get(key) == st["ts"]:
                continue
            if not htf_ready:
                print(f"  [TUNDA] {sym} {tf}: timeframe acuan belum lengkap", flush=True)
                continue

            if st["buy_raw"] or st["sell_raw"]:
                raw_count += 1
                if not (st["buy"] or st["sell"]):
                    r = st["block_reason"] or "FILTER"
                    blocked[r] = blocked.get(r, 0) + 1
                    pending_state[key] = st["ts"]
                    continue
            else:
                pending_state[key] = st["ts"]
                continue

            sig_dir = 1 if st["buy"] else -1
            if USE_EMA200 and st["ema_dir"] != sig_dir:
                blocked["EMA200"] = blocked.get("EMA200", 0) + 1
                pending_state[key] = st["ts"]
                continue
            score, htf_ok, mtf_sync = score_candidate(sig_dir, tf, tf_map)
            if ALERT_MODE == "HTF_ALIGNED" and not htf_ok:
                blocked["HTF"] = blocked.get("HTF", 0) + 1
                pending_state[key] = st["ts"]
                continue
            if ALERT_MODE == "FULL_MTF_SYNC" and not mtf_sync:
                blocked["MTF_SYNC"] = blocked.get("MTF_SYNC", 0) + 1
                pending_state[key] = st["ts"]
                continue
            if score < MIN_SCORE_TO_SEND:
                blocked["SCORE"] = blocked.get("SCORE", 0) + 1
                pending_state[key] = st["ts"]
                continue

            candidates.append({
                "key": key, "ts": st["ts"], "symbol": sym, "tf": tf,
                "side": "BUY" if sig_dir == 1 else "SELL", "score": score,
                "mtf_sync": mtf_sync, "htf_ok": htf_ok, "mtf_dirs": mtf_dirs,
                "ema_dir": st["ema_dir"], "close": st["close"], "stop": st["stop"],
                "adx": st["adx"], "vol_ratio": st["vol_ratio"],
            })

    b_txt = ", ".join(f"{k}={v}" for k, v in blocked.items()) or "-"
    print(f"  -> Mentah={raw_count} | Lolos={len(candidates)} | Terblokir=[{b_txt}]", flush=True)

    if candidates:
        candidates.sort(key=lambda x: (x["score"], 0 if math.isnan(x["adx"]) else x["adx"]), reverse=True)
        shown, hidden = candidates[:MAX_SIGNALS_PER_MSG], candidates[MAX_SIGNALS_PER_MSG:]
        for c in hidden:
            pending_state[c["key"]] = c["ts"]
        if hidden:
            print(f"  -> {len(hidden)} sinyal dilewati (batas MAX_SIGNALS_PER_MSG={MAX_SIGNALS_PER_MSG}).", flush=True)
        for idx, c in enumerate(shown):
            sym = c["symbol"]
            cg = fetch_coingecko_info(sym)
            try:
                resp = send_telegram(format_signal_card(c, ctx_map.get(sym), cg))
                mid = (resp.get("result") or {}).get("message_id", "-")
                print(f"  [TERKIRIM] {c['side']} {sym} [{c['tf']}] msg_id={mid}", flush=True)
                pending_state[c["key"]] = c["ts"]
                save_state(pending_state)
                if idx < len(shown) - 1:
                    time.sleep(0.6)
            except Exception as err:
                print(f"  [GAGAL KIRIM] {sym} {c['tf']}: {err}", flush=True)

    save_state(pending_state)


def list_pairs() -> None:
    symbols, ctx_map = fetch_perp_market_data()
    print(f"\nDaftar {len(symbols)} pair Hyperliquid (min vol=${MIN_24H_QUOTE_VOL:,.0f}):")
    print(f"{'No':>3} | {'Simbol':<10} | {'Mark Price':>12} | {'Vol 24j':>10} | {'MaxLev':>6} | {'Funding/j':>10}")
    print("-" * 66)
    for i, sym in enumerate(symbols, 1):
        ctx = ctx_map[sym]
        f_txt = f"{ctx['funding'] * 100:+.4f}%" if not math.isnan(ctx["funding"]) else "-"
        lev_txt = f"{ctx['max_lev']}x" if ctx.get("max_lev") else "-"
        print(f"{i:>3} | {sym:<10} | {fmt_price(ctx['mark_px']):>12} | {fmt_usd_compact(ctx['day_ntl_vlm']):>10} | {lev_txt:>6} | {f_txt:>10}")


def run_test_card(req_symbol: str | None = None) -> None:
    symbols, ctx_map = fetch_perp_market_data()
    umap = {k.upper(): k for k in ctx_map}
    sym = umap[req_symbol.upper()] if (req_symbol and req_symbol.upper() in umap) else (umap.get("BTC") or symbols[0])
    tf_map = {tf: res for tf in TIMEFRAMES if (res := get_tf_state(sym, tf))}
    if not tf_map:
        raise RuntimeError(f"Data candle {sym} belum cukup untuk kartu tes.")
    pick_tf = "1h" if "1h" in tf_map else next(iter(tf_map))
    st = tf_map[pick_tf]
    sig_dir = 1 if st["dir"] >= 0 else -1
    score, htf_ok, mtf_sync = score_candidate(sig_dir, pick_tf, tf_map)
    cand = {
        "ts": st["ts"], "symbol": sym, "tf": pick_tf,
        "side": "BUY" if sig_dir == 1 else "SELL", "score": score,
        "mtf_sync": mtf_sync, "htf_ok": htf_ok,
        "mtf_dirs": {t: tf_map[t]["dir"] for t in TIMEFRAMES if t in tf_map},
        "ema_dir": st["ema_dir"], "close": st["close"], "stop": st["stop"],
        "adx": st["adx"], "vol_ratio": st["vol_ratio"],
    }
    resp = send_telegram(format_signal_card(cand, ctx_map.get(sym), fetch_coingecko_info(sym), is_test=True))
    print(f"Kartu tes asli ({sym} [{pick_tf}]) terkirim! message_id={(resp.get('result') or {}).get('message_id', '-')}", flush=True)


def check_recent(bars_back: int = 15) -> None:
    symbols, _ = fetch_perp_market_data()
    min_bars = get_min_bars()
    found = 0
    print(f"Cek {bars_back} candle terakhir untuk {len(symbols)} pair...", flush=True)
    for sym in symbols:
        for tf in TIMEFRAMES:
            try:
                raw = fetch_raw_candles(sym, tf, CANDLE_LIMIT)
                time.sleep(REQUEST_DELAY_SEC)
                closed = drop_unclosed_candles(raw, TF_SECONDS[tf])
                if len(closed) < min_bars:
                    continue
                rows = compute_ut_series(closed)
                for r in rows[-min(bars_back, len(rows)):]:
                    if r["buy"] or r["sell"]:
                        found += 1
                        side = "BUY " if r["buy"] else "SELL"
                        print(f"  {r['time_utc']} UTC | {sym:8s} [{tf:3s}] | {side} | Close={fmt_price(r['close'])} | Stop={fmt_price(r['stop'])}", flush=True)
            except Exception as err:
                print(f"  [SKIP] {sym} {tf}: {err}", flush=True)
    print(f"Total sinyal di {bars_back} bar terakhir: {found}", flush=True)


def sleep_until_next_15m() -> None:
    now = time.time()
    next_close = (int(now // 900) + 1) * 900
    time.sleep(max(1.0, (next_close + BUFFER_SECONDS) - now))


if __name__ == "__main__":
    if "--list-pairs" in sys.argv:
        list_pairs()
    elif "--test-card" in sys.argv:
        pos = sys.argv.index("--test-card")
        if not BOT_TOKEN or not CHAT_ID:
            raise SystemExit("Atur TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID terlebih dahulu.")
        sym_arg = sys.argv[pos + 1] if (pos + 1 < len(sys.argv) and not sys.argv[pos + 1].startswith("--")) else None
        run_test_card(sym_arg)
    elif "--test-tg" in sys.argv:
        if not BOT_TOKEN or not CHAT_ID:
            raise SystemExit("Atur TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID terlebih dahulu.")
        resp = send_telegram("✅ <b>[UT PERPS]</b> Tes koneksi v2.0 berhasil!")
        print(f"Pesan tes terkirim! message_id={(resp.get('result') or {}).get('message_id', '-')}", flush=True)
    elif "--recent" in sys.argv:
        pos = sys.argv.index("--recent")
        n_bars = int(sys.argv[pos + 1]) if (pos + 1 < len(sys.argv) and sys.argv[pos + 1].isdigit()) else 15
        check_recent(n_bars)
    elif "--once" in sys.argv:
        if not BOT_TOKEN or not CHAT_ID:
            raise SystemExit("Atur TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID terlebih dahulu.")
        scan_once()
        print("Selesai 1 kali scan.", flush=True)
    else:
        if not BOT_TOKEN or not CHAT_ID:
            raise SystemExit("Atur TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID terlebih dahulu.")
        tfs = html.escape(", ".join(t.upper() for t in TIMEFRAMES))
        send_telegram(
            "🤖 <b>UT Perps Scanner v2.0 Aktif</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Sumber:</b> Hyperliquid Perpetuals\n"
            f"⏱ <b>Timeframe:</b> <code>{tfs}</code>\n"
            f"⚙️ <b>Mode:</b> <code>{html.escape(ALERT_MODE)}</code>  |  Maks Pair: <code>{MAX_PAIRS}</code>\n"
            f"💰 <b>Min Vol 24j:</b> <code>{fmt_usd_compact(MIN_24H_QUOTE_VOL)}</code>"
        )
        print("Bot v2.0 aktif. Tekan Ctrl+C untuk berhenti.", flush=True)
        while True:
            try:
                scan_once()
            except Exception as err:
                print(f"[ERROR] {err}", flush=True)
            sleep_until_next_15m()
