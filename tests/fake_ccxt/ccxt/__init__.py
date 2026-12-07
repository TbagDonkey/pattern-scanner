"""Minimal stand-in for ccxt so a whole run can be tested offline. Bybit/Binance/OKX/Hyperliquid act geo-blocked."""
import time

import numpy as np


class BaseError(Exception): ...
class ExchangeError(BaseError): ...
class BadRequest(ExchangeError): ...
class BadSymbol(BadRequest): ...
class NetworkError(BaseError): ...
class ExchangeNotAvailable(NetworkError): ...
class RequestTimeout(NetworkError): ...
class DDoSProtection(NetworkError): ...
class RateLimitExceeded(DDoSProtection): ...


TFMS = {"15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000,
        "6h": 21_600_000, "12h": 43_200_000, "1d": 86_400_000, "1w": 604_800_000}
COINS = ["BTC", "ETH", "SOL", "1000PEPE"]


def series(seed, tf, n, now, wobble=0):
    """Same chart on every exchange (tiny per-exchange noise) with a double top over the last ~130 bars."""
    ms = TFMS[tf]
    end = now // ms * ms - ms
    t = end - np.arange(n)[::-1] * ms
    e = n - 1
    wp_x = [0, e - 130, e - 60, e - 40, e - 20, e - 3, e]
    wp_y = [80, 80, 100, 90, 100.1, 89, 88.5]
    mid = np.interp(np.arange(n), wp_x, wp_y)
    c = mid + np.random.default_rng(seed).normal(0, 0.12, n) + np.random.default_rng(wobble).normal(0, 0.02, n)
    o = np.concatenate([[c[0]], c[:-1]])
    h = np.maximum(o, c) + 0.1
    l = np.minimum(o, c) - 0.1
    return [[int(t[i]), o[i], h[i], l[i], c[i], 1.0] for i in range(n)]


class Exchange:
    blocked = False
    spot_quote = "USDT"
    has_swap = True
    timeframes = {k: k for k in ["15m", "30m", "1h", "2h", "4h", "12h", "1d", "1w"]}

    def __init__(self, cfg=None):
        self.markets = {}

    def load_markets(self):
        if self.blocked:
            raise ExchangeNotAvailable(f"{type(self).__name__} 451 Unavailable For Legal Reasons")
        for b in COINS:
            if self.has_swap:
                s = f"{b}/USDT:USDT"
                self.markets[s] = dict(symbol=s, base=b, quote="USDT", settle="USDT", swap=True, linear=True, spot=False, active=True)
            s = f"{b}/{self.spot_quote}"
            self.markets[s] = dict(symbol=s, base=b, quote=self.spot_quote, settle=None, swap=False, linear=None, spot=True, active=True)
        return self.markets

    def fetch_ohlcv(self, symbol, tf, since=None, limit=None, params=None):
        now = int(time.time() * 1000)
        seed = sum(map(ord, symbol.split("/")[0]))
        wob = sum(map(ord, type(self).__name__))
        return series(seed, tf, min(limit or 300, 1000), now, wob)

    def fetch_tickers(self, symbols=None, params=None):
        return {s: {"quoteVolume": 50_000_000, "last": 1} for s in self.markets}


class bybit(Exchange): blocked = True
class binance(Exchange): blocked = True
class okx(Exchange): blocked = True
class hyperliquid(Exchange): blocked = True
class bitget(Exchange): pass


class coinbase(Exchange):
    has_swap = False
    spot_quote = "USD"
    timeframes = {k: k for k in ["15m", "30m", "1h", "2h", "6h", "1d"]}


class kraken(Exchange):
    has_swap = False
    spot_quote = "USD"
