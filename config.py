# ──────────────────────────────────────────────────────────────────────────────
# CONFIGURATION – ORB Scalping Bot | Binance USD-M Futures | Top 10 Crypto
# ──────────────────────────────────────────────────────────────────────────────

# ── Top 10 Paires (USD-M Futures) ────────────────────────────────────────────
SYMBOLS = [
    "BTC/USDT:USDT",
    "ETH/USDT:USDT",
    "BNB/USDT:USDT",
    "SOL/USDT:USDT",
    "XRP/USDT:USDT",
    "ADA/USDT:USDT",
    "DOGE/USDT:USDT",
    "AVAX/USDT:USDT",
    "DOT/USDT:USDT",
    "LINK/USDT:USDT",
]

# ── Scalping – Timeframe & Levier ────────────────────────────────────────────
TIMEFRAME           = "1m"          # 1m pour scalping
LEVERAGE            = 10            # Levier élevé en scalping (attention au risque)

# ── Sessions ORB récurrentes (UTC) ───────────────────────────────────────────
# Le bot ouvre une fenêtre ORB à chacune de ces heures chaque jour.
# 6 sessions de 4h → couverture 24/7
SESSION_START_HOURS  = [0, 4, 8, 12, 16, 20]   # Heures UTC de départ
SESSION_START_MINUTE = 0

# Durée du range d'ouverture (premières minutes de la session)
ORB_DURATION_MINUTES = 5            # 5 min pour scalping (range court)

# Durée totale de la fenêtre de trading après l'ORB (en minutes)
# 235 = 4h - 5min ORB → chaque bloc de 4h est entièrement couvert (0 gap)
SESSION_TRADE_WINDOW = 235          # Couverture 24/7 sans interruption

# ── Gestion du risque ─────────────────────────────────────────────────────────
RISK_PER_TRADE_PCT   = 10.0         # % du capital risqué par trade
MAX_TRADES_PER_SESSION = 1          # Max 1 trade par session par symbole
SL_BUFFER_PCT        = 0.05         # Buffer SL au-delà du range (% du prix)

# ── Ratio Risque/Récompense ──────────────────────────────────────────────────
RR_RATIO             = 2.0          # TP = RR × distance SL (1:2)

# ── Confirmation de breakout ─────────────────────────────────────────────────
# "close" → clôture au-dessus/en-dessous du range (plus fiable)
# "touch" → entrée dès que le prix touche le niveau (plus réactif)
BREAKOUT_CONFIRM     = "close"

# ── Filtres anti-faux-breakout ────────────────────────────────────────────────
# Volume minimum en % de la moyenne des N dernières bougies pour valider le signal
USE_VOLUME_FILTER    = True
VOLUME_LOOKBACK      = 20           # Nb bougies pour la moyenne de volume
VOLUME_MIN_RATIO     = 1.2          # Le volume doit être 1.2× la moyenne

# RSI – filtre de tendance (ne pas shorter si survendu, ni longer si suracheté)
USE_RSI_FILTER       = True
RSI_PERIOD           = 14
RSI_OVERBOUGHT       = 70           # Pas de LONG si RSI > 70
RSI_OVERSOLD         = 30           # Pas de SHORT si RSI < 30

# ── Trailing Stop ────────────────────────────────────────────────────────────
USE_TRAILING_STOP    = False
TRAILING_STOP_PCT    = 0.5          # 0.5% – serré pour le scalping

# ── Exchanges & Mode ─────────────────────────────────────────────────────────
USE_TESTNET          = True          # True = testnet | False = mainnet REEL
DRY_RUN              = False         # False = ordres réels sur Binance (testnet ici)

# ── Capital max alloué par symbole (USDT) ────────────────────────────────────
# None = pas de limite (utilise le % de risque sur la balance totale)
MAX_CAPITAL_PER_SYMBOL = None

# ── Telegram ─────────────────────────────────────────────────────────────────
# Token et chat_id lus depuis le .env (ne pas les écrire ici en dur)
TG_SIGNAL    = True   # Notifier à chaque signal détecté
TG_TRADE     = True   # Notifier à l'ouverture d'un trade
TG_CLOSE     = True   # Notifier à la fermeture (SL/TP/deadline)
TG_ERROR     = True   # Notifier les erreurs critiques
TG_SESSION   = False  # Notifier le début de chaque session (verbeux)

# ── Logging ──────────────────────────────────────────────────────────────────
LOG_FILE             = "orb_scalper.log"
LOG_LEVEL            = "INFO"        # DEBUG, INFO, WARNING, ERROR
