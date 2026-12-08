"""Exchange access through ccxt: reachability checks, symbol matching across venues, candle downloads, watchlist."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import ccxt

from .timeframes import Bars, Clock, TF_MS, base_for, ratio, resample

PER_CALL = {"bybit": 1000, "binance": 1500, "okx": 300, "bitget": 1000, "gate": 1000, "mexc": 1000,
            "hyperliquid": 5000, "coinbase": 300, "kraken": 720}
STABLES = {"USDT", "USDC", "USDE", "FDUSD", "DAI", "TUSD", "USDD", "PYUSD", "BUSD", "USD1", "RLUSD", "USDS"}


NON_CRYPTO_WORDS = {"equity", "equities", "stock", "stocks", "tradfi", "tradifi", "commodity", "commodities", "fx", "forex",
                    "metal", "metals", "rwa", "xstock", "xstocks"}


def is_crypto(m: dict) -> bool:
    """False for stock / commodity / FX perps that exchanges list next to crypto (OKX, Bitget, Binance, Hyperliquid)."""
    info = m.get("info") or {}
    cat = info.get("instCategory")                        # OKX: 1 crypto, 3 equity, 4 commodity, 5 FX, 6 debt
    if cat not in (None, "", "1", 1):
        return False
    if str(info.get("isRwa", "")).upper() in ("YES", "TRUE", "1"):  # Bitget RWA / stock futures
        return False
    ut = str(info.get("underlyingType", "")).upper()      # Binance: COIN / INDEX / PREMARKET are crypto
    if ut and ut not in ("COIN", "INDEX", "PREMARKET"):
        return False
    for k in ("symbolType", "contractType", "underlyingSubType", "marketType", "productType"):
        v = info.get(k)
        for x in (v if isinstance(v, list) else [v]):
            if isinstance(x, str) and set(re.split(r"[^a-z]+", x.lower())) & NON_CRYPTO_WORDS:
                return False
    if ":" in str(m.get("id", "")) or ":" in str(m.get("base", "")):  # Hyperliquid HIP-3 dexes (xyz:TSLA)
        return False
    return True


def norm_base(base: str) -> str:
    """1000PEPE / kPEPE / 1000000MOG -> PEPE / MOG so the same coin matches on every exchange."""
    b = re.sub(r"^(10+|1M)(?=[A-Z])", "", base)
    b = re.sub(r"^k(?=[A-Z]{2,})", "", b)
    return b.upper()


class Venue:
    def __init__(self, spec: dict):
        self.id = spec["id"]
        self.exchange = spec["exchange"]
        self.type = spec["type"]  # "swap" or "spot"
        self.quotes = spec.get("quote", ["USDT"])
        self.label = spec.get("label", self.id)
        self.tv = spec.get("tv")
        self.tv_suffix = spec.get("tv_suffix", "")
        self.reachable = False
        self.error = None
        self.index: dict[str, dict] = {}  # norm base -> market
        self.native: set[str] = set()

    def tv_symbol(self, coin: str) -> str | None:
        m = self.index.get(coin)
        if not m or not self.tv:
            return None
        return f"{self.tv}:{m['base']}{m['quote']}{self.tv_suffix}"


class Hub:
    def __init__(self, cfg: dict, log=print):
        self.cfg = cfg
        self.log = log
        self.clock = Clock(cfg.get("anchors"))
        self.venues = {v["id"]: Venue(v) for v in cfg["venues"]}
        self.ex: dict[str, ccxt.Exchange] = {}
        self.ex_error: dict[str, str] = {}
        self.prefer_resample = set(cfg.get("resample_always", ["2d", "3d"]))
        scr = cfg.get("screener", {})
        self.non_crypto = {c.upper() for c in scr.get("tradfi", scr.get("non_crypto", []))}
        self.flagged: set[str] = set()   # coins an exchange marks as stocks / indexes / commodities / FX
        self.crypto: set[str] = set()    # coins listed as crypto on at least one venue

    def is_tradfi(self, coin: str) -> bool:
        """Stocks, indexes, commodities, FX: listed in config, or flagged by an exchange and never listed as crypto."""
        return coin in self.non_crypto or (coin in self.flagged and coin not in self.crypto)

    # ---------- setup
    def _make(self, name: str):
        klass = getattr(ccxt, name)
        return klass({"enableRateLimit": True, "timeout": 20000})

    def probe(self):
        names = sorted({v.exchange for v in self.venues.values()})

        def load(name):
            try:
                ex = self._make(name)
                ex.load_markets()
                return name, ex, None
            except Exception as e:  # geo-blocks surface here (403 / 451 / ExchangeNotAvailable)
                return name, None, f"{type(e).__name__}: {str(e)[:160]}"

        with ThreadPoolExecutor(len(names)) as pool:
            for name, ex, err in pool.map(load, names):
                if ex:
                    self.ex[name] = ex
                else:
                    self.ex_error[name] = err
        for v in self.venues.values():
            ex = self.ex.get(v.exchange)
            if not ex:
                v.error = self.ex_error.get(v.exchange)
                continue
            self._index(v, ex)
            v.reachable = bool(v.index)
            if not v.reachable:
                v.error = "no matching markets"
            tfs = set((ex.timeframes or {}).keys()) or {"15m", "30m", "1h", "2h", "4h", "12h", "1d", "1w", "1M"}
            v.native = tfs & set(TF_MS)
        return self

    def _index(self, v: Venue, ex):
        for m in ex.markets.values():
            if m.get("active") is False:
                continue
            if v.type == "swap":
                if not (m.get("swap") and m.get("linear")) or m.get("settle") not in v.quotes:
                    continue
            elif not m.get("spot") or m.get("quote") not in v.quotes:
                continue
            key = norm_base(m["base"])
            if key in STABLES:
                continue
            crypto = is_crypto(m)
            (self.crypto if crypto else self.flagged).add(key)
            cur = v.index.get(key)
            if cur is not None and crypto != is_crypto(cur):
                if crypto:
                    v.index[key] = m   # same ticker as a stock on this venue: the crypto market wins
                continue
            # prefer the first quote listed in config (e.g. USDT over USDC)
            if cur is None or v.quotes.index(m["quote"] if v.type == "spot" else m["settle"]) < \
                    v.quotes.index(cur["quote"] if v.type == "spot" else cur["settle"]):
                v.index[key] = m

    def reachable(self, ids=None):
        return [v for v in self.venues.values() if v.reachable and (ids is None or v.id in ids)]

    def first_reachable(self, ids):
        for i in ids:
            v = self.venues.get(i)
            if v and v.reachable:
                return v
        return None

    # ---------- data
    def _call(self, fn, *a, **k):
        for attempt in range(4):
            try:
                return fn(*a, **k)
            except (ccxt.RateLimitExceeded, ccxt.DDoSProtection, ccxt.RequestTimeout, ccxt.NetworkError) as e:
                if isinstance(e, ccxt.ExchangeNotAvailable) and attempt >= 1:
                    raise
                time.sleep(2 * 2 ** attempt)
        return fn(*a, **k)

    def fetch_raw(self, v: Venue, symbol: str, tf: str, n: int, now: int) -> Bars:
        ex = self.ex[v.exchange]
        per = PER_CALL.get(v.exchange, 500)
        if n + 1 <= per:
            rows = self._call(ex.fetch_ohlcv, symbol, tf, None, n + 1)
        else:
            since = now - (n + 2) * TF_MS[tf]
            try:
                rows = self._call(ex.fetch_ohlcv, symbol, tf, since, per,
                                  {"paginate": True, "paginationCalls": min(10, n // per + 2)})
            except Exception:
                rows = self._call(ex.fetch_ohlcv, symbol, tf, None, per)
        rows = sorted({int(r[0]): r for r in rows if r and r[4] is not None}.values(), key=lambda r: r[0])
        return Bars.from_ccxt(rows).closed_only(self.clock, tf, now)

    def charts(self, v: Venue, coin: str, tfs: list[str], lookback: dict, now: int) -> dict[str, Bars]:
        """Download what is needed once per base timeframe and build every requested timeframe from it."""
        m = v.index.get(coin)
        if not m:
            return {}
        plan: dict[str, int] = {}
        build: dict[str, str] = {}
        for tf in tfs:
            try:
                b = base_for(tf, v.native, self.prefer_resample)
            except ValueError:
                continue
            build[tf] = b
            plan[b] = max(plan.get(b, 0), lookback.get(tf, 300) * ratio(tf, b) + ratio(tf, b))
        raw = {}
        for b, n in plan.items():
            try:
                raw[b] = self.fetch_raw(v, m["symbol"], b, n, now)
            except (ccxt.BadSymbol, ccxt.BadRequest):
                raw[b] = Bars([], [], [], [], [], [])
        out = {}
        for tf, b in build.items():
            bars = raw[b] if tf == b else resample(raw[b], tf, self.clock, now)
            out[tf] = bars.tail(lookback.get(tf, 300))
        return out

    # ---------- watchlist
    def screen(self, scfg: dict) -> tuple[list[str], str]:
        """Coins above the volume threshold on the first source that answers. Returns (coins, source label)."""
        for src in scfg.get("sources", []):
            v = self.venues.get(src["venue"])
            if not v or not v.reachable:
                continue
            ex = self.ex[v.exchange]
            try:
                params = {"type": v.type}
                if v.type == "swap":
                    params["subType"] = "linear"
                try:
                    tick = self._call(ex.fetch_tickers, None, params)
                except Exception:
                    tick = self._call(ex.fetch_tickers, [m["symbol"] for m in v.index.values()])
            except Exception as e:
                self.log(f"screener {v.id} failed: {e}")
                continue
            vol = {}
            by_symbol = {m["symbol"]: k for k, m in v.index.items()}
            for sym, t in tick.items():
                coin = by_symbol.get(sym)
                if not coin:
                    continue
                qv = t.get("quoteVolume")
                if qv is None and t.get("baseVolume") and t.get("last"):
                    qv = t["baseVolume"] * t["last"]
                if qv and qv >= src.get("min_quote_volume", 8_000_000):
                    vol[coin] = max(vol.get(coin, 0), qv)
            if vol:
                coins = sorted(vol, key=vol.get, reverse=True)
                return coins, f"{v.label} ≥ {src.get('min_quote_volume', 8_000_000) / 1e6:.0f}M 24h volume"
        return list(scfg.get("fallback_coins", [])), "fallback list (no screener source reachable)"
