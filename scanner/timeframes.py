"""Timeframe maths: candle boundaries and resampling, aligned the way TradingView draws crypto charts (UTC)."""
from __future__ import annotations

import calendar
from datetime import datetime, timezone

import numpy as np

MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR

TF_MS = {
    "15m": 15 * MIN, "30m": 30 * MIN, "1h": HOUR, "2h": 2 * HOUR, "4h": 4 * HOUR,
    "6h": 6 * HOUR, "12h": 12 * HOUR, "1d": DAY, "2d": 2 * DAY, "3d": 3 * DAY,
    "1w": 7 * DAY, "1M": 30 * DAY,  # 1M is calendar based; 30d only used as an approximation
}
ORDER = ["15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "2d", "3d", "1w", "1M"]
TV_INTERVAL = {"15m": "15", "30m": "30", "1h": "60", "2h": "120", "4h": "240", "6h": "360",
               "12h": "720", "1d": "D", "2d": "2D", "3d": "3D", "1w": "W", "1M": "M"}
LABEL = {"1d": "1D", "2d": "2D", "3d": "3D", "1w": "1W", "1M": "1M"}

WEEK_ANCHOR = 4 * DAY  # 1970-01-05 was a Monday; weekly candles open Monday 00:00 UTC


def label(tf: str) -> str:
    return LABEL.get(tf, tf)


def _anchor_ms(date_str: str | None) -> int:
    if not date_str:
        return 0
    d = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)


class Clock:
    """Knows where each candle opens. 2D/3D anchors are configurable so they can be matched to TradingView."""

    def __init__(self, anchors: dict | None = None):
        anchors = anchors or {}
        self.anchor = {"2d": _anchor_ms(anchors.get("2d")), "3d": _anchor_ms(anchors.get("3d")), "1w": WEEK_ANCHOR}

    def bucket(self, t: int, tf: str) -> int:
        """Open time of the candle of timeframe `tf` that contains timestamp t (ms)."""
        if tf == "1M":
            d = datetime.fromtimestamp(t / 1000, tz=timezone.utc)
            return int(datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp() * 1000)
        ms = TF_MS[tf]
        a = self.anchor.get(tf, 0)
        return (t - a) // ms * ms + a

    def next_open(self, open_t: int, tf: str) -> int:
        if tf == "1M":
            d = datetime.fromtimestamp(open_t / 1000, tz=timezone.utc)
            y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
            return int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp() * 1000)
        return open_t + TF_MS[tf]

    def current_open(self, tf: str, now_ms: int) -> int:
        return self.bucket(now_ms, tf)

    def last_closed_open(self, tf: str, now_ms: int) -> int:
        cur = self.current_open(tf, now_ms)
        if tf == "1M":
            d = datetime.fromtimestamp(cur / 1000, tz=timezone.utc)
            y, m = (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)
            return int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp() * 1000)
        return cur - TF_MS[tf]


class Bars:
    """Columnar OHLCV. t = candle open time in ms (UTC)."""

    __slots__ = ("t", "o", "h", "l", "c", "v")

    def __init__(self, t, o, h, l, c, v):
        self.t = np.asarray(t, dtype=np.int64)
        self.o = np.asarray(o, dtype=float)
        self.h = np.asarray(h, dtype=float)
        self.l = np.asarray(l, dtype=float)
        self.c = np.asarray(c, dtype=float)
        self.v = np.asarray(v, dtype=float)

    @classmethod
    def from_ccxt(cls, rows):
        if not rows:
            return cls([], [], [], [], [], [])
        a = np.asarray(rows, dtype=float)
        return cls(a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5])

    def __len__(self):
        return len(self.t)

    def tail(self, n: int) -> "Bars":
        return Bars(self.t[-n:], self.o[-n:], self.h[-n:], self.l[-n:], self.c[-n:], self.v[-n:])

    def closed_only(self, clock: Clock, tf: str, now_ms: int) -> "Bars":
        """Drop the still-forming candle."""
        if not len(self):
            return self
        keep = np.array([clock.next_open(int(t), tf) <= now_ms for t in self.t])
        return Bars(self.t[keep], self.o[keep], self.h[keep], self.l[keep], self.c[keep], self.v[keep])


def resample(src: Bars, tf: str, clock: Clock, now_ms: int) -> Bars:
    """Build higher-timeframe candles from lower-timeframe ones. Only fully closed candles are returned."""
    if not len(src):
        return src
    keys = np.array([clock.bucket(int(t), tf) for t in src.t], dtype=np.int64)
    out_t, o, h, l, c, v = [], [], [], [], [], []
    start = 0
    n = len(keys)
    for i in range(1, n + 1):
        if i == n or keys[i] != keys[start]:
            k = int(keys[start])
            if clock.next_open(k, tf) <= now_ms:
                out_t.append(k)
                o.append(src.o[start]); h.append(src.h[start:i].max()); l.append(src.l[start:i].min())
                c.append(src.c[i - 1]); v.append(src.v[start:i].sum())
            start = i
    bars = Bars(out_t, o, h, l, c, v)
    # The first group is usually partial (data started mid-candle); drop it so it can't fake a pivot.
    if len(bars) and keys[0] != src.t[0]:
        bars = bars.tail(len(bars) - 1) if len(bars) > 1 else Bars([], [], [], [], [], [])
    return bars


def base_for(tf: str, native: set[str], prefer_resample: set[str]) -> str:
    """Pick the timeframe to download in order to build `tf`."""
    if tf in native and tf not in prefer_resample:
        return tf
    if tf in ("1w", "1M", "2d", "3d"):
        return "1d" if "1d" in native else base_for("1d", native, set())
    target = TF_MS[tf]
    best = None
    for cand in ORDER:
        if cand in native and cand != tf and TF_MS[cand] < target and target % TF_MS[cand] == 0:
            best = cand  # ORDER is ascending, so the last fit is the largest
    if best is None:
        raise ValueError(f"cannot build {tf} from {sorted(native)}")
    return best


def ratio(tf: str, base: str) -> int:
    if tf == base:
        return 1
    if tf == "1M":
        return 31
    return TF_MS[tf] // TF_MS[base]


def now_ms() -> int:
    return calendar.timegm(datetime.now(timezone.utc).utctimetuple()) * 1000
