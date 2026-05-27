"""
ORB Scalping Bot – Binance USD-M Futures | Top 10 Crypto
═══════════════════════════════════════════════════════════

Stratégie : Opening Range Breakout (ORB) – Mode Scalping

Architecture :
  • 1 thread par symbole (10 threads simultanés)
  • 6 sessions ORB par jour (toutes les 4h, UTC)
  • ORB = 5 premières minutes de chaque session
  • Breakout → entrée market + SL/TP automatiques sur Binance
  • Filtres : volume et RSI pour éviter les faux breakouts
  • 1 trade max par session par symbole (pas de re-entrée)
"""

import os
import math
import time
import logging
import threading
from datetime import datetime, timezone, timedelta
from logging.handlers import RotatingFileHandler

import requests
import ccxt
import pandas as pd
from dotenv import load_dotenv

import config as cfg

# ──────────────────────────────────────────────────────────────────────────────
# LOGGING
# ──────────────────────────────────────────────────────────────────────────────
load_dotenv()

def setup_logging() -> logging.Logger:
    fmt = "%(asctime)s [%(levelname)s] [%(threadName)-8s] %(message)s"
    fh  = RotatingFileHandler(cfg.LOG_FILE, maxBytes=5*1024*1024,
                              backupCount=3, encoding="utf-8")
    sh  = logging.StreamHandler()
    for h in (fh, sh):
        h.setFormatter(logging.Formatter(fmt))
    lg = logging.getLogger("orb")
    lg.setLevel(getattr(logging, cfg.LOG_LEVEL))
    lg.addHandler(fh)
    lg.addHandler(sh)
    return lg

log = setup_logging()


# ──────────────────────────────────────────────────────────────────────────────
# TELEGRAM
# ──────────────────────────────────────────────────────────────────────────────
_tg_token:   str = os.getenv("TELEGRAM_BOT_TOKEN", "")
_tg_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")


def _tg_api(method: str, payload: dict) -> dict:
    """Appel brut à l'API Telegram Bot."""
    url = f"https://api.telegram.org/bot{_tg_token}/{method}"
    try:
        r = requests.post(url, json=payload, timeout=8)
        return r.json()
    except Exception as e:
        log.debug(f"Telegram API error: {e}")
        return {}


def tg_resolve_chat_id() -> str:
    """
    Si TELEGRAM_CHAT_ID est vide, récupère automatiquement
    le dernier chat_id depuis getUpdates.
    L'utilisateur doit d'abord envoyer un message à son bot.
    """
    global _tg_chat_id
    if _tg_chat_id:
        return _tg_chat_id
    if not _tg_token:
        return ""
    data = _tg_api("getUpdates", {"limit": 1, "offset": -1})
    results = data.get("result", [])
    if results:
        msg = results[-1].get("message") or results[-1].get("channel_post", {})
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if chat_id:
            _tg_chat_id = chat_id
            log.info(f"Telegram chat_id détecté automatiquement : {chat_id}")
    return _tg_chat_id


def tg(message: str, silent: bool = False) -> None:
    """Envoie un message Telegram. Ne bloque pas le bot si Telegram est down."""
    if not _tg_token or not _tg_chat_id:
        return
    payload = {
        "chat_id": _tg_chat_id,
        "text": message,
        "parse_mode": "HTML",
        "disable_notification": silent,
    }
    threading.Thread(target=_tg_api, args=("sendMessage", payload),
                     daemon=True).start()


# ──────────────────────────────────────────────────────────────────────────────
# EXCHANGE
# ──────────────────────────────────────────────────────────────────────────────
def create_exchange() -> ccxt.binanceusdm:
    if cfg.USE_TESTNET:
        key, secret = (os.getenv("BINANCE_TESTNET_API_KEY", ""),
                       os.getenv("BINANCE_TESTNET_API_SECRET", ""))
    else:
        key, secret = (os.getenv("BINANCE_API_KEY", ""),
                       os.getenv("BINANCE_API_SECRET", ""))

    ex = ccxt.binanceusdm({
        "apiKey": key, "secret": secret,
        "options": {
            "defaultType": "future",
            # Les clés testnet futures ne fonctionnent que sur l'endpoint futures.
            # load_markets() essaie aussi de fetcher /sapi/v1/capital (spot mainnet)
            # → on désactive ce fetch pour éviter l'AuthenticationError.
            "fetchCurrencies": False,
            # "demo" remplace set_sandbox_mode() déprécié pour les futures Binance.
            **({"demo": True} if cfg.USE_TESTNET else {}),
        },
        "enableRateLimit": True,
    })
    return ex


# ──────────────────────────────────────────────────────────────────────────────
# VALIDATION DE LA CONNEXION AU DÉMARRAGE
# ──────────────────────────────────────────────────────────────────────────────
def validate_connection(ex: ccxt.binanceusdm) -> bool:
    """
    Teste si les clés API ont les droits de trading futures.
    Retourne True si OK, False sinon (→ bot repasse en DRY_RUN automatiquement).
    """
    try:
        ex.fetch_balance()
        return True
    except ccxt.AuthenticationError as e:
        log.error(f"Clé API invalide (code -2008) : {e}")
        log.error("→ Vérifiez BINANCE_TESTNET_API_KEY dans votre .env")
    except ccxt.PermissionDenied as e:
        log.error(f"Permission refusée (code -2015) : {e}")
        log.error("→ Sur testnet.binancefuture.com : activez 'Enable Futures Trading'")
        log.error("→ Et désactivez toute restriction IP sur la clé API")
    except ccxt.ExchangeError as e:
        log.error(f"Erreur API lors de la validation : {e}")
    return False


# ──────────────────────────────────────────────────────────────────────────────
# PRECISION – correction du bug price_prec=0
# ──────────────────────────────────────────────────────────────────────────────
def tick_to_decimals(tick: float) -> int:
    """Convertit un tick size (ex: 0.01) en nombre de décimales (ex: 2)."""
    if tick <= 0 or tick >= 1:
        return 0
    return max(0, -int(math.floor(math.log10(tick))))


def fmt_price(ex: ccxt.binanceusdm, symbol: str, price: float) -> float:
    """Arrondit un prix selon la précision du marché (via CCXT)."""
    return float(ex.price_to_precision(symbol, price))


def fmt_qty(ex: ccxt.binanceusdm, symbol: str, qty: float) -> float:
    """Arrondit une quantité selon la précision du marché (via CCXT)."""
    return float(ex.amount_to_precision(symbol, qty))


# ──────────────────────────────────────────────────────────────────────────────
# DONNÉES MARCHÉ
# ──────────────────────────────────────────────────────────────────────────────
def fetch_ohlcv(ex: ccxt.binanceusdm, symbol: str, limit: int = 100) -> pd.DataFrame:
    raw = ex.fetch_ohlcv(symbol, cfg.TIMEFRAME, limit=limit)
    df  = pd.DataFrame(raw, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df.set_index("ts", inplace=True)
    return df


def get_balance(ex: ccxt.binanceusdm) -> float:
    return float(ex.fetch_balance()["USDT"]["free"])


# ──────────────────────────────────────────────────────────────────────────────
# INDICATEURS
# ──────────────────────────────────────────────────────────────────────────────
def compute_rsi(closes: pd.Series, period: int = 14) -> float:
    """RSI sur la série de clôtures. Retourne le RSI de la dernière bougie clôturée."""
    s     = closes.iloc[-(period + 15):-1]  # [-1] exclut la bougie courante
    delta = s.diff()
    gain  = delta.clip(lower=0).ewm(com=period - 1, adjust=False).mean()
    loss  = (-delta.clip(upper=0)).ewm(com=period - 1, adjust=False).mean()
    rs    = gain / loss.replace(0, float("nan"))
    return float((100 - 100 / (1 + rs)).iloc[-1])


def volume_ok(df: pd.DataFrame) -> bool:
    if not cfg.USE_VOLUME_FILTER:
        return True
    # Compare le volume de la dernière bougie clôturée à la moyenne
    vols    = df["volume"].iloc[-(cfg.VOLUME_LOOKBACK + 2):-1]
    avg_vol = vols.iloc[:-1].mean()
    last_v  = float(vols.iloc[-1])
    return last_v >= avg_vol * cfg.VOLUME_MIN_RATIO


# ──────────────────────────────────────────────────────────────────────────────
# ORB
# ──────────────────────────────────────────────────────────────────────────────
class ORBRange:
    __slots__ = ("high", "low", "size")

    def __init__(self, high: float, low: float):
        self.high = high
        self.low  = low
        self.size = high - low

    def __repr__(self):
        return f"ORB[{self.low} – {self.high}] size={self.size:.6g}"


def compute_orb(df: pd.DataFrame, session_start: datetime) -> "ORBRange | None":
    end  = session_start + timedelta(minutes=cfg.ORB_DURATION_MINUTES)
    sub  = df[(df.index >= session_start) & (df.index < end)]
    if sub.empty:
        return None
    return ORBRange(float(sub["high"].max()), float(sub["low"].min()))


# ──────────────────────────────────────────────────────────────────────────────
# SIGNAL
# ──────────────────────────────────────────────────────────────────────────────
def detect_signal(df: pd.DataFrame, orb: ORBRange) -> "str | None":
    """Retourne 'long', 'short' ou None (avec filtres RSI + volume)."""
    min_len = max(cfg.RSI_PERIOD + 15, cfg.VOLUME_LOOKBACK + 3)
    if len(df) < min_len:
        return None

    last = df.iloc[-2]  # Dernière bougie CLÔTURÉE

    if cfg.BREAKOUT_CONFIRM == "close":
        long_ok  = float(last["close"]) > orb.high
        short_ok = float(last["close"]) < orb.low
    else:
        long_ok  = float(last["high"]) > orb.high
        short_ok = float(last["low"])  < orb.low

    if not (long_ok or short_ok):
        return None

    if not volume_ok(df):
        return None

    if cfg.USE_RSI_FILTER:
        rsi = compute_rsi(df["close"], cfg.RSI_PERIOD)
        if long_ok  and rsi > cfg.RSI_OVERBOUGHT:
            return None
        if short_ok and rsi < cfg.RSI_OVERSOLD:
            return None

    return "long" if long_ok else "short"


# ──────────────────────────────────────────────────────────────────────────────
# SIZING
# ──────────────────────────────────────────────────────────────────────────────
def compute_qty(balance: float, entry: float, sl: float) -> float:
    """
    Quantité brute (avant arrondi au step).
    qty = (balance × risk%) × leverage / sl_distance
    """
    risk  = balance * cfg.RISK_PER_TRADE_PCT / 100.0
    dist  = abs(entry - sl)
    if dist <= 0:
        return 0.0
    return (risk * cfg.LEVERAGE) / dist


# ──────────────────────────────────────────────────────────────────────────────
# ORDRES
# ──────────────────────────────────────────────────────────────────────────────
def setup_symbol(ex: ccxt.binanceusdm, symbol: str) -> None:
    for fn in (
        lambda: ex.set_leverage(cfg.LEVERAGE, symbol),
        lambda: ex.set_margin_mode("isolated", symbol),
    ):
        try:
            fn()
        except ccxt.ExchangeError:
            pass


def fetch_position_size(ex: ccxt.binanceusdm, symbol: str) -> float:
    """Retourne la taille nette de la position (+ = long, - = short, 0 = flat)."""
    for pos in ex.fetch_positions([symbol]):
        contracts = float(pos.get("contracts") or 0)
        if contracts != 0:
            return contracts if pos["side"] == "long" else -contracts
    return 0.0


def open_trade(ex: ccxt.binanceusdm, symbol: str, side: str,
               qty: float, sl: float, tp: float, tag: str,
               force_dry: bool = False) -> "float | None":
    """
    Ouvre un trade market + SL/TP Binance.
    force_dry=True → simulation même si cfg.DRY_RUN=False (droits insuffisants).
    Retourne le prix d'entrée réel (ou simulé), None si échec.
    """
    order_side = "buy"  if side == "long" else "sell"
    close_side = "sell" if side == "long" else "buy"

    # Arrondi aux précisions du marché
    qty_clean = fmt_qty(ex, symbol, qty)
    sl_clean  = fmt_price(ex, symbol, sl)
    tp_clean  = fmt_price(ex, symbol, tp)

    if cfg.DRY_RUN or force_dry:
        ticker = ex.fetch_ticker(symbol)
        sim_price = float(ticker["last"])
        log.info(
            f"{tag} [SIM] {side.upper()} qty={qty_clean} "
            f"@ ~{sim_price} | SL={sl_clean} | TP={tp_clean}"
        )
        return sim_price

    try:
        order = ex.create_market_order(symbol, order_side, qty_clean)
        entry = float(order.get("average") or order.get("price") or 0)
        log.info(f"{tag} ✅ Entrée {side.upper()} {qty_clean} @ {entry} | SL={sl_clean} | TP={tp_clean}")

        # Stop Loss
        ex.create_order(
            symbol, "STOP_MARKET", close_side, qty_clean,
            params={"stopPrice": sl_clean, "reduceOnly": True},
        )
        # Take Profit
        ex.create_order(
            symbol, "TAKE_PROFIT_MARKET", close_side, qty_clean,
            params={"stopPrice": tp_clean, "reduceOnly": True},
        )
        log.info(f"{tag} SL={sl_clean} | TP={tp_clean} placés")
        return entry

    except ccxt.InsufficientFunds as e:
        log.error(f"{tag} Fonds insuffisants: {e}")
    except ccxt.ExchangeError as e:
        log.error(f"{tag} Erreur open_trade: {e}")
    return None


def close_all(ex: ccxt.binanceusdm, symbol: str, tag: str) -> None:
    """Annule les ordres ouverts + ferme la position au market."""
    if cfg.DRY_RUN:
        log.info(f"{tag} [SIM] Fermeture position")
        return
    try:
        ex.cancel_all_orders(symbol)
    except Exception:
        pass
    try:
        pos_size = fetch_position_size(ex, symbol)
        if pos_size != 0:
            side = "sell" if pos_size > 0 else "buy"
            ex.create_market_order(symbol, side, abs(pos_size),
                                   params={"reduceOnly": True})
            log.info(f"{tag} Position fermée ({side} {abs(pos_size)})")
    except ccxt.ExchangeError as e:
        log.error(f"{tag} Erreur close_all: {e}")


# ──────────────────────────────────────────────────────────────────────────────
# SESSIONS
# ──────────────────────────────────────────────────────────────────────────────
_SESSION_WINDOW = cfg.ORB_DURATION_MINUTES + cfg.SESSION_TRADE_WINDOW  # minutes


def current_session_start(now: datetime) -> "datetime | None":
    for h in sorted(cfg.SESSION_START_HOURS):
        start = now.replace(hour=h, minute=cfg.SESSION_START_MINUTE,
                            second=0, microsecond=0)
        if start <= now < start + timedelta(minutes=_SESSION_WINDOW):
            return start
    return None


def next_session_start(now: datetime) -> datetime:
    today = now.replace(second=0, microsecond=0)
    for h in sorted(cfg.SESSION_START_HOURS):
        c = today.replace(hour=h, minute=cfg.SESSION_START_MINUTE)
        if c > now:
            return c
    return (now + timedelta(days=1)).replace(
        hour=min(cfg.SESSION_START_HOURS),
        minute=cfg.SESSION_START_MINUTE, second=0, microsecond=0,
    )


# ──────────────────────────────────────────────────────────────────────────────
# WORKER PAR SYMBOLE
# ──────────────────────────────────────────────────────────────────────────────
def symbol_worker(symbol: str) -> None:
    tag = f"[{symbol.split('/')[0]:<4}]"

    # ── Initialisation (avec retry si la connexion échoue au démarrage) ────────
    ex = None
    for attempt in range(5):
        try:
            ex = create_exchange()
            ex.load_markets()
            break
        except ccxt.AuthenticationError as e:
            log.error(f"{tag} Clé API invalide – vérifiez votre .env : {e}")
            return
        except Exception as e:
            log.warning(f"{tag} Connexion attempt {attempt+1}/5: {e}")
            time.sleep(10 * (attempt + 1))

    if ex is None:
        log.error(f"{tag} Impossible de se connecter – thread arrêté")
        return

    market     = ex.market(symbol)
    price_tick = float(market["precision"]["price"])
    price_decs = tick_to_decimals(price_tick)
    min_notional = float(
        market.get("limits", {}).get("cost", {}).get("min") or 5.0
    )

    setup_symbol(ex, symbol)

    # ── Validation des droits de trading (une seule fois, premier thread) ──────
    # Chaque thread vérifie ses propres clés ; si les droits manquent,
    # le thread continue en DRY_RUN local plutôt que de crasher.
    can_trade = cfg.DRY_RUN or validate_connection(ex)
    if not can_trade:
        log.warning(
            f"{tag} Droits insuffisants → basculement en DRY_RUN pour ce symbole.\n"
            f"      Correctif : testnet.binancefuture.com → API Keys\n"
            f"      ✓ Cochez 'Enable Futures Trading'\n"
            f"      ✓ Désactivez toute restriction IP (ou ajoutez votre IP)"
        )

    log.info(f"{tag} Worker démarré | tick={price_tick} | decs={price_decs} "
             f"| min_notional={min_notional} | {'DRY_RUN' if not can_trade else 'LIVE'}")

    traded_sessions: set[str] = set()

    while True:
        try:
            now        = datetime.now(timezone.utc)
            sess_start = current_session_start(now)

            # ── Hors session (ne devrait pas arriver avec window=4h) ──────────
            if sess_start is None:
                nxt  = next_session_start(now)
                wait = (nxt - now).total_seconds()
                log.warning(f"{tag} Hors session – attente {int(wait//60)}min")
                time.sleep(max(wait - 5, 1))
                continue

            sess_id        = sess_start.strftime("%Y-%m-%d_%H:%M")
            orb_end        = sess_start + timedelta(minutes=cfg.ORB_DURATION_MINUTES)
            trade_deadline = sess_start + timedelta(minutes=_SESSION_WINDOW)

            # ── Session déjà tradée → attendre la suivante ────────────────────
            if sess_id in traded_sessions:
                wait = (trade_deadline - now).total_seconds()
                log.debug(f"{tag} Session {sess_id} déjà tradée – attente {int(wait//60)}min")
                time.sleep(max(wait + 2, 10))
                continue

            log.info(
                f"{tag} Session {sess_start.strftime('%H:%M')} UTC "
                f"| ORB → {orb_end.strftime('%H:%M')} "
                f"| Deadline → {trade_deadline.strftime('%H:%M')}"
            )

            # ── Phase 1 : Attendre la fin de l'ORB ───────────────────────────
            now = datetime.now(timezone.utc)
            if now < orb_end:
                wait = (orb_end - now).total_seconds()
                log.info(f"{tag} Construction ORB... ({int(wait)}s)")
                time.sleep(wait + 2)

            # ── Calcul du range ───────────────────────────────────────────────
            now             = datetime.now(timezone.utc)
            min_since_start = int((now - sess_start).total_seconds() / 60)
            fetch_limit     = max(min_since_start + cfg.ORB_DURATION_MINUTES + 10, 30)

            orb = None
            for attempt in range(3):
                try:
                    df  = fetch_ohlcv(ex, symbol, limit=fetch_limit)
                    orb = compute_orb(df, sess_start)
                    break
                except Exception as e:
                    log.warning(f"{tag} fetch ORB attempt {attempt+1}: {e}")
                    time.sleep(5)

            if orb is None or orb.size == 0:
                log.warning(f"{tag} ORB invalide – session ignorée")
                traded_sessions.add(sess_id)  # évite boucle infinie
                time.sleep(30)
                continue

            log.info(f"{tag} {orb}")
            sym = symbol.split("/")[0]
            if cfg.TG_SESSION:
                tg(f"📊 <b>{sym}</b> – Session {sess_start.strftime('%H:%M')} UTC\n"
                   f"ORB : {orb.low} – {orb.high} (range {orb.size:.6g})", silent=True)

            # ── Phase 2 : Surveillance du breakout ───────────────────────────
            entry_price: "float | None" = None
            trade_side:  "str | None"   = None
            sim_sl:      "float | None" = None
            sim_tp:      "float | None" = None

            while True:
                now = datetime.now(timezone.utc)

                # Deadline → fermeture forcée si position ouverte
                if now >= trade_deadline:
                    if entry_price is not None:
                        if can_trade:
                            close_all(ex, symbol, tag)
                        else:
                            log.info(f"{tag} [SIM] Deadline – fermeture forcée")
                        if cfg.TG_CLOSE:
                            tg(f"⏰ <b>DEADLINE – fermeture forcée</b> — {symbol.split('/')[0]}")
                    break

                try:
                    df = fetch_ohlcv(ex, symbol, limit=cfg.VOLUME_LOOKBACK + 25)
                except Exception as e:
                    log.warning(f"{tag} fetch: {e}")
                    time.sleep(5)
                    continue

                current_price = float(df["close"].iloc[-1])

                # ── Monitoring de la position ouverte ─────────────────────────
                if entry_price is not None:
                    pnl = (
                        (current_price - entry_price) / entry_price * 100
                        if trade_side == "long"
                        else (entry_price - current_price) / entry_price * 100
                    )

                    if not can_trade:
                        # Simulation SL/TP (DRY_RUN ou droits insuffisants)
                        hit_type = None
                        if trade_side == "long":
                            if current_price <= sim_sl:
                                hit_type = "SL"
                            elif current_price >= sim_tp:
                                hit_type = "TP"
                        else:
                            if current_price >= sim_sl:
                                hit_type = "SL"
                            elif current_price <= sim_tp:
                                hit_type = "TP"
                        if hit_type:
                            icon = "🔴" if hit_type == "SL" else "🟢"
                            log.info(f"{tag} [SIM] {icon} {hit_type} @ {current_price:.{price_decs}f} | PnL≈{pnl:+.2f}%")
                            if cfg.TG_CLOSE:
                                tg(f"{icon} <b>{hit_type} atteint [SIM]</b> — {symbol.split('/')[0]}\n"
                                   f"Prix : <code>{current_price:.{price_decs}f}</code>\n"
                                   f"PnL  : <code>{pnl:+.2f}%</code>")
                            traded_sessions.add(sess_id)
                            break
                    else:
                        pos = fetch_position_size(ex, symbol)
                        if pos == 0:
                            icon = "🟢" if pnl > 0 else "🔴"
                            log.info(f"{tag} ✅ Position fermée (SL/TP) | PnL≈{pnl:+.2f}%")
                            if cfg.TG_CLOSE:
                                tg(f"{icon} <b>POSITION FERMÉE</b> — {symbol.split('/')[0]}\n"
                                   f"PnL  : <code>{pnl:+.2f}%</code>")
                            traded_sessions.add(sess_id)
                            break

                    log.debug(
                        f"{tag} {trade_side.upper()} @ {entry_price:.{price_decs}f} "
                        f"| {current_price:.{price_decs}f} | PnL≈{pnl:+.2f}%"
                    )
                    time.sleep(30)
                    continue

                # ── Détection du breakout ──────────────────────────────────────
                signal = detect_signal(df, orb)
                if not signal:
                    log.debug(
                        f"{tag} En attente | {current_price:.{price_decs}f} "
                        f"| ORB [{orb.low:.{price_decs}f}–{orb.high:.{price_decs}f}]"
                    )
                    time.sleep(60)
                    continue

                # ── Signal détecté ────────────────────────────────────────────
                icon = "🟢" if signal == "long" else "🔴"
                if cfg.TG_SIGNAL:
                    tg(f"{icon} <b>SIGNAL {signal.upper()}</b> — {symbol.split('/')[0]}\n"
                       f"Prix : <code>{current_price:.{price_decs}f}</code>\n"
                       f"ORB  : <code>{orb.low:.{price_decs}f}</code> – "
                       f"<code>{orb.high:.{price_decs}f}</code>")

                # ── Calcul SL / TP avec précision correcte ────────────────────
                buf = current_price * cfg.SL_BUFFER_PCT / 100.0
                if signal == "long":
                    raw_sl = orb.low  - buf
                    raw_tp = current_price + (current_price - raw_sl) * cfg.RR_RATIO
                else:
                    raw_sl = orb.high + buf
                    raw_tp = current_price - (raw_sl - current_price) * cfg.RR_RATIO

                sl_price = fmt_price(ex, symbol, raw_sl)
                tp_price = fmt_price(ex, symbol, raw_tp)

                # ── Taille de position ─────────────────────────────────────────
                try:
                    balance = get_balance(ex)
                except Exception:
                    balance = 100.0

                raw_qty  = compute_qty(balance, current_price, sl_price)
                qty      = fmt_qty(ex, symbol, raw_qty)

                # Vérification notionnel minimum
                notional = qty * current_price
                if qty <= 0 or notional < min_notional:
                    log.warning(
                        f"{tag} Notionnel trop faible ({notional:.2f} USDT "
                        f"< {min_notional}) – signal ignoré (balance={balance:.2f})"
                    )
                    time.sleep(60)
                    continue

                # ── Exécution ──────────────────────────────────────────────────
                result = open_trade(ex, symbol, signal, qty, sl_price, tp_price, tag,
                                    force_dry=not can_trade)
                if result is not None:
                    entry_price = result
                    trade_side  = signal
                    sim_sl      = sl_price
                    sim_tp      = tp_price
                    traded_sessions.add(sess_id)
                    mode_label = "LIVE" if can_trade else "SIM"
                    icon = "🟢" if signal == "long" else "🔴"
                    if cfg.TG_TRADE:
                        tg(f"{icon} <b>TRADE OUVERT [{mode_label}]</b> — {symbol.split('/')[0]}\n"
                           f"Direction : <b>{signal.upper()}</b>\n"
                           f"Entrée    : <code>{result:.{price_decs}f}</code>\n"
                           f"SL        : <code>{sl_price:.{price_decs}f}</code>\n"
                           f"TP        : <code>{tp_price:.{price_decs}f}</code>\n"
                           f"Qty       : <code>{qty}</code>  |  RR 1:{cfg.RR_RATIO}")

                time.sleep(60)

        except ccxt.NetworkError as e:
            log.warning(f"{tag} Réseau: {e} – retry 30s")
            time.sleep(30)
        except ccxt.ExchangeError as e:
            log.error(f"{tag} Exchange: {e} – retry 60s")
            if cfg.TG_ERROR:
                tg(f"⚠️ <b>Erreur Exchange</b> — {symbol.split('/')[0]}\n<code>{e}</code>")
            time.sleep(60)
        except Exception as e:
            log.exception(f"{tag} Erreur inattendue: {e}")
            if cfg.TG_ERROR:
                tg(f"🚨 <b>Erreur critique</b> — {symbol.split('/')[0]}\n<code>{e}</code>")
            time.sleep(30)


# ──────────────────────────────────────────────────────────────────────────────
# SUPERVISOR
# ──────────────────────────────────────────────────────────────────────────────
def monitor_threads(threads: dict) -> None:
    while True:
        time.sleep(30)
        for symbol, t in list(threads.items()):
            if not t.is_alive():
                log.warning(f"Thread {symbol.split('/')[0]} mort – relance")
                nt = threading.Thread(
                    target=symbol_worker, args=(symbol,),
                    name=symbol.split("/")[0], daemon=True,
                )
                nt.start()
                threads[symbol] = nt


# ──────────────────────────────────────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────────────────────────────────────
def run() -> None:
    mode_str = ("TESTNET" if cfg.USE_TESTNET else "MAINNET")
    live_str = "DRY RUN" if cfg.DRY_RUN else ">>> ORDRES RÉELS <<<"

    log.info("╔══════════════════════════════════════════════════════╗")
    log.info("║   ORB SCALPING BOT – Binance Futures | Top 10 Crypto ║")
    log.info("╚══════════════════════════════════════════════════════╝")
    log.info(f"Symboles    : {', '.join(s.split('/')[0] for s in cfg.SYMBOLS)}")
    log.info(f"Timeframe   : {cfg.TIMEFRAME} | Levier: {cfg.LEVERAGE}x | RR: 1:{cfg.RR_RATIO}")
    log.info(f"ORB         : {cfg.ORB_DURATION_MINUTES}min | Sessions UTC: {cfg.SESSION_START_HOURS}")
    log.info(f"Risque/trade: {cfg.RISK_PER_TRADE_PCT}% | SL buffer: {cfg.SL_BUFFER_PCT}%")
    log.info(f"Filtres     : Volume={cfg.USE_VOLUME_FILTER} | RSI={cfg.USE_RSI_FILTER}")
    log.info(f"Mode        : {mode_str} | {live_str}")

    # ── Telegram : résolution du chat_id + message de démarrage ──────────────
    if _tg_token:
        chat = tg_resolve_chat_id()
        if chat:
            syms = ", ".join(s.split("/")[0] for s in cfg.SYMBOLS)
            tg(f"🤖 <b>ORB Bot démarré</b>\n"
               f"Symboles : <code>{syms}</code>\n"
               f"Mode     : {mode_str} | {live_str}\n"
               f"Sessions UTC : {cfg.SESSION_START_HOURS}")
            log.info(f"Telegram actif → chat_id {chat}")
        else:
            log.warning("Telegram : chat_id introuvable. "
                        "Envoyez un message à votre bot puis relancez.")

    if not cfg.DRY_RUN and not cfg.USE_TESTNET:
        ans = input("\n⚠  MAINNET RÉEL – Confirmer ? (oui/non) : ").strip().lower()
        if ans != "oui":
            log.info("Annulé.")
            return

    threads: dict = {}
    for symbol in cfg.SYMBOLS:
        t = threading.Thread(
            target=symbol_worker, args=(symbol,),
            name=symbol.split("/")[0], daemon=True,
        )
        t.start()
        threads[symbol] = t
        log.info(f"Thread démarré : {symbol.split('/')[0]}")
        time.sleep(0.5)

    threading.Thread(
        target=monitor_threads, args=(threads,),
        name="Supervisor", daemon=True,
    ).start()

    log.info(f"\n{len(threads)} threads actifs – Ctrl+C pour arrêter\n")
    try:
        while True:
            time.sleep(10)
    except KeyboardInterrupt:
        log.info("\nArrêt. Les positions Binance restent ouvertes – vérifiez l'interface.")
        tg("🛑 <b>ORB Bot arrêté</b> — vérifiez vos positions ouvertes sur Binance.")


if __name__ == "__main__":
    run()
