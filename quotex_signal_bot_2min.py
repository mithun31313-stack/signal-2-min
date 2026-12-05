"""Quotex DEMO signal bot (Telegram) - 2 MINUTE version (2-min candles, 2-min expiry).
EDIT ONLY THE "SETTINGS" BLOCK BELOW, then save and run.
Owner commands (private chat): /start /stop /users /remove /id
"""
import os, io, re, csv, json, time, asyncio, inspect, logging
from datetime import datetime, timezone, timedelta
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes, filters
from pyquotex.stable_api import Quotex

logging.basicConfig(level=logging.WARNING)

# ======================= SETTINGS (edit these) =======================
# Put your details between the quote marks. Keep the quote marks.
MY_BOT_TOKEN = "PASTE_NEW_BOT_TOKEN_HERE"            # from @BotFather (use /revoke to get a NEW one)
MY_QUOTEX_EMAIL = "PASTE_QUOTEX_EMAIL_HERE"
MY_QUOTEX_PASSWORD = "PASTE_NEW_QUOTEX_PASSWORD_HERE"
MY_OWNER_ID = "7992227607"                           # your Telegram number (already filled)
MY_GROUP_ID = ""                                     # your 2-min group number (leave empty to send only to you; /id inside the group shows it)
# =====================================================================


def _cfg(env_name, mine):
    return (os.environ.get(env_name) or mine).strip()


BOT_TOKEN = _cfg("BOT_TOKEN", MY_BOT_TOKEN)
EMAIL = _cfg("QUOTEX_EMAIL", MY_QUOTEX_EMAIL)
PASSWORD = _cfg("QUOTEX_PASSWORD", MY_QUOTEX_PASSWORD)
_need = BOT_TOKEN if os.environ.get("SHARED_FEED", "0") == "1" else BOT_TOKEN + EMAIL + PASSWORD
if "PASTE_" in _need:
    raise SystemExit("\nOpen quotex_signal_bot_2min.py in Notepad and fill in the SETTINGS block at the top "
                     "(NEW bot token for this 2-min bot; Quotex email/password only if SHARED_FEED=0), then save and run again.\n")
_owner = _cfg("OWNER_CHAT_ID", MY_OWNER_ID)
OWNER_CHAT_ID = int(_owner) if _owner.lstrip("-").isdigit() else None

ASSETS = ["USDARS_otc", "USDPKR_otc", "USDBDT_otc", "USDDZD_otc", "USDEGP_otc",
          "USDBRL_otc", "USDIDR_otc", "USDNGN_otc", "CADCHF_otc", "USDMXN_otc",
          "EURGBP_otc", "NZDCHF_otc", "NZDCAD_otc", "NZDJPY_otc", "USDCOP_otc",
          "USDINR_otc", "USDPHP_otc", "EURNZD_otc", "AUDNZD_otc", "USDZAR_otc",
          "NZDUSD_otc", "GBPNZD_otc"]
INTERVAL = 240          # one signal every 4 minutes
FIRE_SEC = 16           # job starts at second 16; message lands ~second 20, i.e. ~40s before entry
EXPIRY_MIN = int(os.environ.get("EXPIRY_MIN", "2"))   # 2-minute expiry
EXPIRY = EXPIRY_MIN * 60
PERIOD = 60             # Quotex data is fetched as 1-minute candles ...
TF_SEC = 120            # ... and joined into 2-minute candles for the strategies
TF_LABEL = "M2"
NEED = 35               # minimum 2-minute candles for the indicators (= 70 minutes of data)
MIN_NET = 3             # net votes for a STRONG signal
FORCE_SIGNAL = os.environ.get("FORCE_SIGNAL", "1") == "1"   # 1 = send a signal every cycle
PAYOUT_MIN = int(os.environ.get("PAYOUT_MIN", "0"))          # 0 = off (the payout reading was unreliable)
MIN_AGREE_PCT = int(os.environ.get("MIN_AGREE_PCT", "0"))   # 0 = off. e.g. 75 = also require 75% of strategies to agree   # only post when this % of strategies agree (75% of 8 = 6)
RESULTS = "results_2m.csv"
# SHARED_FEED=0 (default): this bot logs in to Quotex with its own account (fill email/password above).
# SHARED_FEED=1: do NOT log in to Quotex. Read the candles that the 1-minute bot already saves in candle_cache.json
# (run both bots from the SAME folder). This way only ONE Quotex login is used. Set SHARED_FEED=0 to log in by itself.
SHARED_FEED = os.environ.get("SHARED_FEED", "0") == "1"
SHARED_CACHE_PATH = os.environ.get("SHARED_CACHE_PATH", "candle_cache.json")
BRAND = os.environ.get("BRAND_NAME", "VX SIGNALS")
_grp = _cfg("GROUP_CHAT_ID", MY_GROUP_ID)
GROUP_IDS = [int(x) for x in _grp.replace(" ", "").split(",") if x.lstrip("-").isdigit()]   # one or more groups, comma separated
GROUP_CHAT_ID = GROUP_IDS[0] if GROUP_IDS else None
SHOW_RESULTS = os.environ.get("SHOW_RESULTS", "0") == "1"   # default OFF: no result messages, no result tracking
REF_LINK = os.environ.get("REF_LINK", "").strip()            # optional Quotex link shown under the signal
TZ = timezone(timedelta(minutes=int(os.environ.get("TZ_OFFSET_MIN", "330"))))  # 330 = India (IST)

client = None
state = {"i": 0}


# ---------------- [ADAPTER] Quotex connection ----------------
async def get_client():
    global client
    last = ""
    for attempt in range(1, 4):
        if client is None:
            client = Quotex(email=EMAIL, password=PASSWORD, lang="en")
            client.set_account_mode("PRACTICE")
        try:
            ok, msg = await client.connect()
        except Exception as e:
            ok, msg = False, str(e)
        if ok:
            return client
        last = msg
        print(f"Quotex connect attempt {attempt}/3 failed: {msg}")
        client = None
        for name in ("session.json", os.path.join("sessions", "session.json")):  # drop a stale saved login
            if os.path.exists(name):
                try:
                    os.remove(name)
                    print("removed old saved session:", name)
                except OSError:
                    pass
        await asyncio.sleep(20 * attempt)
    raise RuntimeError(f"Quotex connect failed: {last}")


def _norm(x):
    return re.sub(r"[^a-z0-9]", "", str(x).lower())


async def get_payout(asset):
    """Quotex payout % for this asset (e.g. 85), or None if the library cannot tell."""
    try:
        c = await get_client()
    except Exception:
        return None
    want = {_norm(asset), _norm(pretty(asset))}
    try:                                    # method 1
        fn = getattr(c, "get_payout_by_asset", None)
        if fn:
            r = fn(asset)
            r = await r if inspect.isawaitable(r) else r
            if isinstance(r, (int, float)) and r > 0:
                return float(r)
    except Exception:
        pass
    try:                                    # method 2: full payment table
        fn = getattr(c, "get_payment", None)
        if fn:
            r = fn()
            r = await r if inspect.isawaitable(r) else r
            if isinstance(r, dict):
                for k, val in r.items():
                    if _norm(k) in want:
                        if isinstance(val, dict):
                            for key in ("payment", "profit", "payout", "profit_1M", "1M", "1m"):
                                if isinstance(val.get(key), (int, float)):
                                    return float(val[key])
                            nested = val.get("profit")
                            if isinstance(nested, dict):
                                for v2 in nested.values():
                                    if isinstance(v2, (int, float)):
                                        return float(v2)
                        elif isinstance(val, (int, float)):
                            return float(val)
    except Exception:
        pass
    return None


async def fetch_latest(asset):
    """One request = the latest ~12 candles (all Quotex gives per call)."""
    if SHARED_FEED:                         # no Quotex login: reload what the 1-minute bot saved
        load_shared()
        return []
    c = await get_client()
    for offset in (7200, 3600, 1800):
        try:
            chunk = await c.get_candles(asset, time.time(), offset, PERIOD)
        except Exception:
            chunk = None
        if chunk:
            return chunk
    return []


CACHE = {}  # asset -> {candle_time: candle}


async def collect_job(context: ContextTypes.DEFAULT_TYPE):
    """Every minute, save the newest candles for every asset so history builds up."""
    for asset in ASSETS:
        try:
            data = await fetch_latest(asset)
            if not data:
                print(f"no candles returned for {asset} (name wrong or asset closed)")
                continue
            d = CACHE.setdefault(asset, {})
            for x in data:
                d[x["time"]] = x   # newer copy overwrites the forming candle
            for t in sorted(d)[:-300]:
                del d[t]
        except Exception as e:
            print("collect error", asset, e)
        await asyncio.sleep(0.5)
    save_cache()


CACHE_FILE = "candle_cache_2m.json"


def save_cache():
    try:
        with open(CACHE_FILE, "w") as f:
            json.dump({a: list(d.values()) for a, d in CACHE.items()}, f)
    except Exception as e:
        print("cache save error", e)


def load_cache():
    """Reload saved candles after a restart, only if they are recent (no big gap)."""
    try:
        with open(CACHE_FILE) as f:
            data = json.load(f)
    except Exception:
        return
    now = time.time()
    for asset, candles in data.items():
        candles = [c for c in candles if c["time"] > now - 7200]
        if candles and now - max(c["time"] for c in candles) < 600:   # saved less than 10 min ago
            CACHE[asset] = {c["time"]: c for c in candles}
    print("Loaded saved candles:", {a: len(d) for a, d in CACHE.items()})


def load_shared():
    """Read the 1-minute bot's candle file into CACHE. If the file is half-written, keep the old data."""
    try:
        with open(SHARED_CACHE_PATH) as f:
            data = json.load(f)
    except Exception:
        return False
    for asset, candles in data.items():
        d = CACHE.setdefault(asset, {})
        for c in candles:
            d[c["time"]] = c
        for t in sorted(d)[:-300]:
            del d[t]
    return True


def shared_age():
    """Seconds since the 1-minute bot last saved its candle file (None if the file is missing)."""
    try:
        return time.time() - os.path.getmtime(SHARED_CACHE_PATH)
    except OSError:
        return None


async def shared_job(context: ContextTypes.DEFAULT_TYPE):
    load_shared()


def cached(asset):
    d = CACHE.get(asset, {})
    return [d[t] for t in sorted(d)]


def cached_tf(asset, now=None):
    """Join the saved 1-minute candles into COMPLETED 2-minute candles (aligned to even minutes)."""
    now = time.time() if now is None else now
    d = CACHE.get(asset, {})
    buckets = {}
    for t, x in d.items():
        t = int(t)
        buckets.setdefault(t - t % TF_SEC, {})[t] = x
    out = []
    for b in sorted(buckets):
        parts = buckets[b]
        if b + TF_SEC > now:                       # still forming
            continue
        need = [b + k * PERIOD for k in range(TF_SEC // PERIOD)]
        if any(t not in parts for t in need):      # a 1-min candle is missing: skip this 2-min candle
            continue
        cs = [parts[t] for t in need]
        out.append({"time": b,
                    "open": float(cs[0]["open"]),
                    "high": max(float(c["high"]) for c in cs),
                    "low": min(float(c["low"]) for c in cs),
                    "close": float(cs[-1]["close"])})
    return out
# ---------------------------------------------------------------


def to_df(candles):
    df = pd.DataFrame(candles)
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col])
    return df


def votes(df):
    c, h, l, o = df["close"], df["high"], df["low"], df["open"]
    v = {}
    # trend followers
    e9, e21 = c.ewm(span=9, adjust=False).mean(), c.ewm(span=21, adjust=False).mean()
    v["EMA"] = 1 if e9.iloc[-1] > e21.iloc[-1] else -1
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    sig = macd.ewm(span=9, adjust=False).mean()
    v["MACD"] = 1 if macd.iloc[-1] > sig.iloc[-1] else -1
    # directional movement (ADX/DI)
    up_m, dn_m = h.diff(), -l.diff()
    pdm = up_m.where((up_m > dn_m) & (up_m > 0), 0.0)
    mdm = dn_m.where((dn_m > up_m) & (dn_m > 0), 0.0)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean().replace(0, 1e-12)
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / atr
    mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / atr
    v["DI"] = 1 if pdi.iloc[-1] > mdi.iloc[-1] + 3 else -1 if mdi.iloc[-1] > pdi.iloc[-1] + 3 else 0
    # momentum: last 3 candles
    v["MOM3"] = 1 if (c.iloc[-1] > c.iloc[-2] > c.iloc[-3]) else -1 if (c.iloc[-1] < c.iloc[-2] < c.iloc[-3]) else 0
    # reversal / oscillator strategies
    d = c.diff()
    upr = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dnr = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + upr / dnr.replace(0, 1e-12))
    r = rsi.iloc[-1]
    v["RSI"] = 1 if r < 40 else -1 if r > 60 else 0
    ma, sd = c.rolling(20).mean(), c.rolling(20).std()
    lo, hi = ma - 2 * sd, ma + 2 * sd
    pb = (c.iloc[-1] - lo.iloc[-1]) / max(hi.iloc[-1] - lo.iloc[-1], 1e-12)
    v["BB"] = 1 if pb < 0.15 else -1 if pb > 0.85 else 0
    ll, hh = l.rolling(14).min(), h.rolling(14).max()
    kv = (100 * (c - ll) / (hh - ll).replace(0, 1e-12)).iloc[-1]
    v["STOCH"] = 1 if kv < 30 else -1 if kv > 70 else 0
    wr = -100 + kv                      # Williams %R mirrors stochastic %K, so use CCI instead below
    tp = (h + l + c) / 3
    cci = ((tp - tp.rolling(20).mean()) / (0.015 * tp.rolling(20).apply(lambda x: abs(x - x.mean()).mean(), raw=False))).iloc[-1]
    v["CCI"] = 1 if cci < -80 else -1 if cci > 80 else 0
    return v


def log_result(row):
    new = not os.path.exists(RESULTS)
    with open(RESULTS, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time_utc", "asset", "direction", "entry", "exit", "result", "votes"])
        w.writerow(row)


def pretty(asset):
    base = asset.replace("_otc", "")
    name = f"{base[:3]}/{base[3:]}" if len(base) == 6 else base
    return name + (" (OTC)" if asset.endswith("_otc") else "")


def make_chart(df, asset, direction, tf_label=TF_LABEL):
    d = df.tail(45).reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(7, 4), dpi=110)
    fig.patch.set_facecolor("#0e1117"); ax.set_facecolor("#0e1117")
    for i, r in d.iterrows():
        col = "#2ecc71" if r["close"] >= r["open"] else "#e74c3c"
        ax.plot([i, i], [r["low"], r["high"]], color=col, linewidth=1)
        ax.add_patch(plt.Rectangle((i - 0.32, min(r["open"], r["close"])), 0.64,
                                   max(abs(r["close"] - r["open"]), 1e-9), color=col))
    ax.plot(d["close"].ewm(span=9, adjust=False).mean(), color="#f1c40f", linewidth=1, label="EMA 9")
    ax.plot(d["close"].ewm(span=21, adjust=False).mean(), color="#3498db", linewidth=1, label="EMA 21")
    y = d["close"].iloc[-1]
    ax.annotate("▼" if direction == "PUT" else "▲", (len(d) - 1, y),
                color="#e74c3c" if direction == "PUT" else "#2ecc71", fontsize=14, ha="center")
    ax.set_title(f"{pretty(asset)} | TF: {tf_label}", color="white", fontsize=10, loc="left")
    ax.tick_params(colors="#8b949e", labelsize=7)
    ax.yaxis.tick_right()
    for sp in ax.spines.values():
        sp.set_color("#30363d")
    ax.grid(color="#21262d", linewidth=0.5)
    ax.legend(loc="upper left", fontsize=7, facecolor="#0e1117", labelcolor="white", frameon=False)
    plt.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png"); plt.close(fig); buf.seek(0)
    return buf


def analysis_text(v, direction):
    want = 1 if direction == "CALL" else -1
    agree = [k for k, x in v.items() if x == want]
    trend = [k for k in ("EMA", "MACD", "DI") if k in agree]
    osc = [k for k in ("RSI", "BB", "STOCH", "CCI") if k in agree]
    word = "bullish" if want == 1 else "bearish"
    parts = []
    if trend:
        parts.append(f"{', '.join(trend)} confirm {word} trend")
    if "MOM3" in agree:
        parts.append(f"last candles show {word} momentum")
    if osc:
        parts.append(f"{', '.join(osc)} support a move {'up' if want == 1 else 'down'}")
    return ("; ".join(parts) or "mixed indicators") + "."


async def check_result(context: ContextTypes.DEFAULT_TYPE):
    """Entry = open of the entry-minute candle, exit = close of the candle that ends at expiry."""
    d = context.job.data
    t_in = int(d["entry_ts"])
    t_out = t_in + EXPIRY - 60              # open time of the last candle before expiry
    entry_p = exit_p = None
    for _ in range(4):                      # candle may be published a few seconds late
        try:
            cs = {int(x["time"]): x for x in await fetch_latest(d["asset"])}
            if t_in in cs and t_out in cs:
                entry_p, exit_p = float(cs[t_in]["open"]), float(cs[t_out]["close"])
                break
        except Exception as e:
            print("result fetch error", e)
        await asyncio.sleep(10)
    if entry_p is None:
        if SHOW_RESULTS:
            await context.bot.send_message(d["chat"], f"❔ {pretty(d['asset'])}: result not available (Quotex did not return the candles). Not counted.")
        return
    if exit_p == entry_p:
        res = "TIE"
    else:
        win = exit_p > entry_p if d["dir"] == "CALL" else exit_p < entry_p
        res = "WIN" if win else "LOSS"
    try:
        log_result([datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    d["asset"], d["dir"], entry_p, exit_p, res, d["votes"]])
    except Exception as e:
        await context.bot.send_message(d["chat"], f"⚠️ could not save result: {e} (close results_v2.csv if it is open in Excel)")
    if SHOW_RESULTS:
        icon = {"WIN": "✅", "LOSS": "❌", "TIE": "➖"}[res]
        await context.bot.send_message(
            d["chat"], f"{icon} {pretty(d['asset'])} {d['dir']}: {res} (entry {entry_p}, exit {exit_p})")


async def signal_job(context: ContextTypes.DEFAULT_TYPE):
    chat = context.job.chat_id
    if SHARED_FEED:
        load_shared()
        age_f = shared_age()
        if age_f is None or age_f > 180:
            try:
                await context.bot.send_message(chat, "⚠️ No fresh candle data. Start the 1-minute bot (same folder) and keep it running. This 2-min bot uses its data and does not log in to Quotex itself.")
            except Exception:
                pass
            return
    asset, payout = None, None
    checked = []
    for _ in range(len(ASSETS)):               # next asset with enough candles and a payout of PAYOUT_MIN% or more
        cand = ASSETS[state["i"] % len(ASSETS)]
        state["i"] += 1
        if len(cached_tf(cand)) < NEED:
            continue
        p = await get_payout(cand) if PAYOUT_MIN > 0 else None
        checked.append(f"{pretty(cand)} {p:.0f}%" if p is not None else f"{pretty(cand)} ?")
        if PAYOUT_MIN == 0 or p is None or p >= PAYOUT_MIN:
            asset, payout = cand, p
            break
    if asset is None:
        try:
            if PAYOUT_MIN > 0:
                await context.bot.send_message(chat, f"⏭ No asset has a payout of {PAYOUT_MIN}%+ with enough candles right now ({', '.join(checked) or 'still collecting candles'}).")
            else:
                await context.bot.send_message(chat, "⏳ Still collecting candles. Signals start automatically once a pair has enough.")
        except Exception:
            pass
        return
    try:
        try:                                   # refresh this pair right now so the data is current
            fresh = await fetch_latest(asset)
            d = CACHE.setdefault(asset, {})
            for x in fresh:
                d[x["time"]] = x
        except Exception as e:
            print("refresh error", asset, e)
        cs = cached_tf(asset)
        if len(cs) < NEED:
            await context.bot.send_message(chat, f"⏳ {pretty(asset)}: warming up, {len(cs)}/{NEED} candles collected. Signals start automatically.")
            return
        df = to_df(cs)
        v = votes(df)
    except Exception as e:
        await context.bot.send_message(chat, f"⚠️ {asset}: data error - {e}")
        return
    net = sum(v.values())
    last = cs[-1]
    age = int(time.time() - last["time"])
    info = f"price {float(last['close'])}, last M2 candle opened {age}s ago, {len(cs)} candles"
    detail = ", ".join(f"{k}:{'+' if x > 0 else '-' if x < 0 else '0'}" for k, x in v.items())
    if abs(net) < MIN_NET and not FORCE_SIGNAL:
        await context.bot.send_message(chat, f"⚪ {pretty(asset)}: no clear signal, skip ({detail})\n{info}")
        return
    if net != 0:
        direction = "CALL" if net > 0 else "PUT"
    else:                                   # tie: follow trend, then momentum, then last candle
        tb = v["EMA"] or v["MACD"] or (1 if float(df["close"].iloc[-1]) >= float(df["open"].iloc[-1]) else -1)
        direction = "CALL" if tb > 0 else "PUT"
    want = 1 if direction == "CALL" else -1
    agree = sum(1 for x in v.values() if x == want)
    strength = "STRONG 💪" if abs(net) >= MIN_NET else "MEDIUM" if abs(net) == 2 else "WEAK ⚠️"
    pct = round(100 * agree / len(v))
    if PAYOUT_MIN > 0 and payout is None and not state.get("warned_payout"):
        state["warned_payout"] = True
        try:
            await context.bot.send_message(chat, "ℹ️ Could not read the payout % from Quotex, so the payout filter is not applied. Check each asset's payout in Quotex before trading.")
        except Exception:
            pass
    if MIN_AGREE_PCT and pct < MIN_AGREE_PCT:
        # not strong enough: nothing is posted to the group or members, only a short note to the owner
        try:
            await context.bot.send_message(chat, f"⏭ {pretty(asset)}: skipped, only {agree}/{len(v)} strategies agree ({pct}%), need {MIN_AGREE_PCT}%.")
        except Exception:
            pass
        return
    now = time.time()
    entry_ts = (int(now // TF_SEC) + 1) * TF_SEC + (TF_SEC if (TF_SEC - now % TF_SEC) < 8 else 0)   # next even minute
    entry_clock = datetime.fromtimestamp(entry_ts, TZ).strftime("%H:%M:%S")
    expiry_clock = datetime.fromtimestamp(entry_ts + EXPIRY, TZ).strftime("%H:%M:%S")
    sig_icon = "🔴 PUT" if direction == "PUT" else "🟢 CALL"
    caption = (f"🔷 {BRAND}\n"
               "━━━━━━━━━━━━━━━\n"
               f"🆔 Asset: {pretty(asset)}\n"
               f"⏰ Entry Time: {entry_clock}\n"
               f"⏳ Expiry: {EXPIRY_MIN} Minute{'s' if EXPIRY_MIN > 1 else ''} (until {expiry_clock})\n"
               f"🎯 Signal: {sig_icon}\n"
               f"📊 Strategies agreeing: {agree}/{len(v)} ({pct}%)\n"
               +
               f"💡 Analysis: {analysis_text(v, direction)}\n"
               "⚠️ No signal is guaranteed.")
    if REF_LINK:
        caption += f"\n🔗 {REF_LINK}"
    try:
        chart_bytes = (await asyncio.to_thread(make_chart, df, asset, direction)).getvalue()
    except Exception as e:
        print("chart error", e)
        chart_bytes = None
    for rcpt in recipients(chat):
        try:
            if chart_bytes:
                await context.bot.send_photo(rcpt, photo=io.BytesIO(chart_bytes), caption=caption)
            else:
                await context.bot.send_message(rcpt, caption)
        except Exception as e:
            print("send failed to", rcpt, e)
            if rcpt != chat and rcpt in GROUP_IDS:
                try:
                    await context.bot.send_message(chat, f"⚠️ Could not post the signal in the group {rcpt}: {e}")
                except Exception:
                    pass
    data = {"chat": chat, "asset": asset, "dir": direction, "entry_ts": entry_ts,
            "votes": ";".join(f"{k}:{x}" for k, x in v.items())}
    if SHOW_RESULTS:
        context.job_queue.run_once(check_result, (entry_ts - now) + EXPIRY + 8, data=data)


SUBS_FILE = "subscribers.json"


def load_subs():
    try:
        with open(SUBS_FILE) as f:
            d = json.load(f)
    except Exception:
        d = {}
    d.setdefault("approved", [])
    d.setdefault("pending", [])
    return d


def save_subs(d):
    with open(SUBS_FILE, "w") as f:
        json.dump(d, f)


def recipients(owner_chat):
    out = [owner_chat]
    out += [g for g in GROUP_IDS if g not in out]
    out += [u for u in load_subs()["approved"] if u not in out]
    return out


def is_owner(update: Update):
    uid = update.effective_user.id if update.effective_user else None
    return OWNER_CHAT_ID is None or uid == OWNER_CHAT_ID


def allowed(update: Update):
    return is_owner(update)


async def chat_id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):          # owner only, so group members get no reply
        return
    await update.message.reply_text(f"This chat's ID: {update.effective_chat.id}")


async def testgroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    if not GROUP_IDS:
        await update.message.reply_text("No group number is set. Check MY_GROUP_ID in quotex_signal_bot.py.")
        return
    for g in GROUP_IDS:
        try:
            await context.bot.send_message(g, "✅ Test message from the signal bot. If you can read this, signals will post here.")
            await update.message.reply_text(f"✅ Posted a test message in group {g}. Check the group.")
        except Exception as e:
            await update.message.reply_text(f"❌ Could not post in group {g}:\n{e}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_owner(update):
        chat = update.effective_chat.id
        for j in context.job_queue.get_jobs_by_name("signals"):
            j.schedule_removal()
        # fire at second 76 of every 4-minute cycle slot, i.e. 16s into an odd minute (~44s before the even-minute entry)
        wait = (FIRE_SEC + 60 - time.time() % TF_SEC) % TF_SEC
        if wait < 5:
            wait += TF_SEC
        context.job_queue.run_repeating(signal_job, INTERVAL, first=wait, chat_id=chat, name="signals")
        n = len(load_subs()["approved"])
        await update.message.reply_text(f"✅ Signals started (PRACTICE account), one every 4 min, 2-minute candles and 2-minute expiry. Sending to you, {n} approved member(s)"
                                        + (f" and {len(GROUP_IDS)} group(s)." if GROUP_IDS else ".") + " /stop to stop. /users to see members.")
        return
    subs = load_subs()
    if uid in subs["approved"]:
        await update.message.reply_text("✅ You are approved. Signals will arrive here while the owner has them running. Send /stop to unsubscribe.")
        return
    if uid not in subs["pending"]:
        subs["pending"].append(uid)
        save_subs(subs)
    await update.message.reply_text("🔒 Access request sent. You will get signals here once the owner approves you.")
    u = update.effective_user
    name = f"{u.full_name}" + (f" (@{u.username})" if u.username else "")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Approve", callback_data=f"ok:{uid}"),
                                InlineKeyboardButton("❌ Reject", callback_data=f"no:{uid}")]])
    if OWNER_CHAT_ID is not None:
        await context.bot.send_message(OWNER_CHAT_ID, f"New access request: {name}\nID: {uid}", reply_markup=kb)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if OWNER_CHAT_ID is None or q.from_user.id != OWNER_CHAT_ID:
        await q.answer("Only the owner can do this.", show_alert=True)
        return
    action, uid = q.data.split(":")
    uid = int(uid)
    subs = load_subs()
    if uid in subs["pending"]:
        subs["pending"].remove(uid)
    if action == "ok":
        if uid not in subs["approved"]:
            subs["approved"].append(uid)
        save_subs(subs)
        await q.edit_message_text(f"✅ Approved {uid}")
        try:
            await context.bot.send_message(uid, "✅ You are approved. Signals will arrive here while the owner has them running. No signal is guaranteed. /stop to unsubscribe.")
        except Exception:
            pass
    else:
        save_subs(subs)
        await q.edit_message_text(f"❌ Rejected {uid}")
        try:
            await context.bot.send_message(uid, "Your access request was not approved.")
        except Exception:
            pass
    await q.answer()


async def users_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    subs = load_subs()
    txt = f"Approved ({len(subs['approved'])}): " + (", ".join(map(str, subs["approved"])) or "none")
    txt += f"\nPending ({len(subs['pending'])}): " + (", ".join(map(str, subs["pending"])) or "none")
    txt += "\nRemove someone with /remove ID"
    await update.message.reply_text(txt)


async def remove_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    try:
        uid = int(context.args[0])
    except Exception:
        await update.message.reply_text("Use: /remove 123456789")
        return
    subs = load_subs()
    for k in ("approved", "pending"):
        if uid in subs[k]:
            subs[k].remove(uid)
    save_subs(subs)
    await update.message.reply_text(f"Removed {uid}.")
    try:
        await context.bot.send_message(uid, "Your access to the signals was removed by the owner.")
    except Exception:
        pass


async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_owner(update):
        jobs = context.job_queue.get_jobs_by_name("signals")
        for j in jobs:
            j.schedule_removal()
        await update.message.reply_text("⏹ Signals stopped for everyone." if jobs else "Signals were not running.")
        return
    uid = update.effective_user.id
    subs = load_subs()
    for k in ("approved", "pending"):
        if uid in subs[k]:
            subs[k].remove(uid)
    save_subs(subs)
    await update.message.reply_text("You are unsubscribed. Send /start to request access again.")


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    if not os.path.exists(RESULTS):
        await update.message.reply_text("No results yet.")
        return
    df = pd.read_csv(RESULTS)
    n, w = len(df), int((df["result"] == "WIN").sum())
    lines = [f"Signals: {n}  Wins: {w}  Losses: {n - w}", f"Win rate: {100 * w / n:.1f}%", ""]
    per = {}
    for _, row in df.iterrows():
        want = 1 if row["direction"] == "CALL" else -1
        for item in str(row.get("votes", "")).split(";"):
            if ":" not in item:
                continue
            k, x = item.split(":")
            if int(x) == want:
                p = per.setdefault(k, [0, 0])
                p[0] += 1
                p[1] += row["result"] == "WIN"
    if per:
        lines.append("Win rate when each strategy agreed:")
        for k, (t, ww) in sorted(per.items()):
            lines.append(f"{k}: {100 * ww / t:.0f}% ({ww}/{t})")
    try:
        nets = df["votes"].astype(str).apply(lambda t: abs(sum(int(i.split(":")[1]) for i in t.split(";") if ":" in i)))
        for label, mask in (("Votes net 3+", nets >= 3), ("Votes net 2", nets == 2), ("Votes net 0-1", nets <= 1)):
            sub = df[mask]
            if len(sub):
                lines.append(f"{label}: {100 * (sub['result'] == 'WIN').mean():.0f}% ({int((sub['result'] == 'WIN').sum())}/{len(sub)})")
    except Exception:
        pass
    lines.append("\nBreak-even is about 54% at 85% payout. Judge only after a few hundred signals.")
    await update.message.reply_text("\n".join(lines))


async def post_init(app: Application):
    # connect once at startup so the PIN prompt happens here, not during a signal
    if SHARED_FEED:
        load_shared()
        print("2-min bot: SHARED_FEED on - using the 1-minute bot's", SHARED_CACHE_PATH, "(no Quotex login here). Candles loaded:", {a: len(d) for a, d in CACHE.items()})
        app.job_queue.run_repeating(shared_job, 30, first=2, name="shared")
        return
    load_cache()
    print("Connecting to Quotex... enter the email PIN here if asked.")
    try:
        await get_client()
        print("Quotex connected.")
    except Exception as e:
        print("Could not connect to Quotex yet:", e, "- will keep retrying every minute.")
    app.job_queue.run_repeating(collect_job, 60, first=2, name="collector")


def main():
    app = (Application.builder().token(BOT_TOKEN)
           .connect_timeout(30).read_timeout(30).write_timeout(30).pool_timeout(30)
           .get_updates_connect_timeout(30).get_updates_read_timeout(30)
           .post_init(post_init).build())
    async def on_error(update, context):
        print("BOT ERROR:", context.error)
    app.add_error_handler(on_error)
    app.add_handler(CommandHandler("id", chat_id_cmd))
    app.add_handler(CommandHandler("testgroup", testgroup, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("users", users_cmd, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("remove", remove_cmd, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(CommandHandler("start", start, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("stop", stop, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("stats", stats, filters=filters.ChatType.PRIVATE))
    app.run_polling(bootstrap_retries=-1)


if __name__ == "__main__":
    main()
