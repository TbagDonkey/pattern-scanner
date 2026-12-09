"""Pattern detection: double/triple tops & bottoms, (inverse) head & shoulders, rectangles, RSI divergences.

Bearish ("top") patterns are detected directly; bullish ones are found by flipping the chart upside down
(high -> -low, low -> -high) and running the same code, so both sides follow identical rules.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .indicators import atr as _atr, ema as _ema, rsi as _rsi
from .timeframes import Bars

ACTIVE = ("forming", "confirmed", "near_target")
NAMES = {
    ("double", "bear"): "Double Top", ("double", "bull"): "Double Bottom",
    ("triple", "bear"): "Triple Top", ("triple", "bull"): "Triple Bottom",
    ("hs", "bear"): "Head & Shoulders", ("hs", "bull"): "Inverse H&S",
    ("rect", "range"): "Rectangle", ("rect", "bull"): "Rectangle", ("rect", "bear"): "Rectangle",
    ("flag", "bull"): "Bull Flag", ("flag", "bear"): "Bear Flag",
    ("pennant", "bull"): "Bull Pennant", ("pennant", "bear"): "Bear Pennant",
}

DEFAULTS = {
    "pivot": 5,             # bars each side for a swing high/low
    "eq_atr": 0.75,         # double/triple top highs must match within this many ATR
    "min_height_atr": 2.0,  # pattern height (top to neckline) in ATR
    "min_sep": 6,           # bars between the two tops
    "max_sep": 120,
    "head_min_atr": 0.4,    # head must clear both shoulders by this much
    "shoulder_sym": 0.6,    # |LS - RS| as a fraction of pattern height
    "hs_break_atr": 0.1,    # H&S confirms on a wick through the neckline by this much (no close needed)
    "rect_tol_atr": 1.0,    # range highs (and lows) must sit within this band
    "rect_min_height_atr": 3.0,
    "rect_min_bars": 25,
    "rect_min_swings": 5,      # at least 3 touches of one edge and 2 of the other
    "eq_height": 0.25,         # ...and within 25% of the pattern's height (stops lower highs in a flag counting)
    "min_impulse_ratio": 0.3,  # reversal height must be >= 30% of the move into it, else it's a consolidation
    "impulse_lookback": 3.0,   # the move into it is measured over 3x the pattern's width
    "flag_pivot": 2,           # finer swings inside a flag
    "pole_min_atr": 6.0,       # the pole must be a strong move...
    "pole_max_bars": 30,       # ...made quickly
    "flag_min_bars": 4,
    "flag_max_bars": 40,
    "flag_max_retrace": 0.5,   # a flag that retraces more than this of the pole is no longer a flag
    "near_target": 0.15,    # 'near target' once 85% of the measured move is done
    "fresh_bars": 3,        # an event is alertable if it happened in the last N closed candles
    "rsi_len": 14, "rsi_ob": 70, "rsi_os": 30,
    "div_min_sep": 5, "div_max_sep": 80,
}


@dataclass
class Swing:
    i: int
    p: float
    k: str  # "H" or "L"


def find_swings(h, l, o, c, n: int) -> list[Swing]:
    N = len(h)
    ev: list[tuple[int, int, str, float]] = []
    for i in range(n, N - n):
        if h[i] == h[i - n:i + n + 1].max() and (n == 0 or h[i] > h[i - n:i].max()):
            ev.append((i, 0, "H", h[i]))
        if l[i] == l[i - n:i + n + 1].min() and (n == 0 or l[i] < l[i - n:i].min()):
            ev.append((i, 0, "L", l[i]))
    # Outside bars can be both; a green candle made its low first.
    ev = [(i, (0 if (k == "L") == (c[i] >= o[i]) else 1), k, p) for i, _, k, p in ev]
    ev.sort()
    out: list[Swing] = []
    for i, _, k, p in ev:
        if out and out[-1].k == k:
            if (k == "H" and p > out[-1].p) or (k == "L" and p < out[-1].p):
                out[-1] = Swing(i, p, k)
            continue
        out.append(Swing(i, p, k))
    return out


def _flip(sw: list[Swing]) -> list[Swing]:
    return [Swing(s.i, -s.p, "H" if s.k == "L" else "L") for s in sw]


def _walk(h, l, c, start, neck_fn, pre_inv, post_inv, height, mode, buf, near, max_wait, max_life):
    """Follow a bearish pattern forward bar by bar. Returns its current status and when it last changed."""
    n = len(c)
    r = {"status": "forming", "ev": start - 1, "ck": None, "target": None, "neck_break": None, "ext": None}
    k = start
    while k < n:
        if r["status"] == "forming":
            if h[k] > pre_inv:
                r.update(status="invalidated", ev=k)
                return r
            nk = neck_fn(k)
            broke = (c[k] < nk - buf) if mode == "close" else (l[k] < nk - buf)
            if broke:
                r.update(status="confirmed", ev=k, ck=k, target=nk - height, neck_break=nk, ext=l[k])
            elif k - start > max_wait:
                r.update(status="expired", ev=k)
                return r
            else:
                k += 1
                continue
        if k != r["ck"] and h[k] > post_inv:
            r.update(status="invalidated", ev=k)
            return r
        r["ext"] = min(r["ext"], l[k])
        if l[k] <= r["target"]:
            r.update(status="target_hit", ev=k)
            return r
        if r["status"] == "confirmed" and l[k] <= r["target"] + near * (r["neck_break"] - r["target"]):
            r.update(status="near_target", ev=k)
        if k - r["ck"] > max_life:
            r.update(status="stale", ev=k)
            return r
        k += 1
    return r


def _impulse(l, first_i, span, look):
    """Size of the move into a pattern: first top minus the lowest low over `look` x the pattern's width before it."""
    lo = max(0, first_i - max(10, int(span * look)))
    return l[lo:first_i + 1].min()


def _reversal_ok(top_price, height, l, first_i, span, cfg):
    """A reversal must be big relative to the leg it reverses; small ones are consolidations (flags, channels)."""
    base = _impulse(l, first_i, span, cfg["impulse_lookback"])
    leg = top_price - base
    return leg > 0 and height >= cfg["min_impulse_ratio"] * leg


def _tops(sw, h, l, c, a, cfg):
    """Bearish patterns in (possibly flipped) price space."""
    out = []
    N = len(c)
    for j in range(len(sw)):
        s = sw[j]
        if s.k != "H" or s.i == 0:
            continue
        # the leg into the first top: previous swing low, or the lowest low before it if none yet
        prior = sw[j - 1] if j > 0 else Swing(int(np.argmin(l[:s.i])), float(l[:s.i].min()), "L")
        # ---- double top: H1 L H2
        if j + 2 < len(sw):
            h1, lo, h2 = sw[j], sw[j + 1], sw[j + 2]
            at = a[h2.i]
            top = max(h1.p, h2.p)
            height = top - lo.p
            sep = h2.i - h1.i
            if (abs(h1.p - h2.p) <= min(cfg["eq_atr"] * at, cfg["eq_height"] * height)
                    and min(h1.p, h2.p) - lo.p >= cfg["min_height_atr"] * at
                    and cfg["min_sep"] <= sep <= cfg["max_sep"] and prior.p < lo.p
                    and _reversal_ok(h1.p, height, l, h1.i, sep, cfg)):
                w = _walk(h, l, c, h2.i + 1, lambda k, v=lo.p: v, top, top, height, "close", 0.0,
                          cfg["near_target"], max(20, sep * 2), max(30, sep * 2))
                out.append(dict(type="double", piv=[(h1, "T1"), (lo, "N"), (h2, "T2")], neck=lo.p, top=top,
                                height=height, walk=w, is_div=None, div_pair=(h1.i, h2.i) if h2.p > h1.p else None))
        # ---- triple top: H1 L1 H2 L2 H3
        if j + 4 < len(sw):
            p = sw[j:j + 5]
            at = a[p[4].i]
            highs = [p[0].p, p[2].p, p[4].p]
            neck = min(p[1].p, p[3].p)
            top = max(highs)
            sep = p[4].i - p[0].i
            if (max(highs) - min(highs) <= min(cfg["eq_atr"] * 1.25 * at, cfg["eq_height"] * 1.25 * (top - neck))
                    and min(highs) - neck >= cfg["min_height_atr"] * at
                    and cfg["min_sep"] * 2 <= sep <= cfg["max_sep"] * 2 and prior.p < neck
                    and _reversal_ok(p[0].p, top - neck, l, p[0].i, sep, cfg)):
                w = _walk(h, l, c, p[4].i + 1, lambda k, v=neck: v, top, top, top - neck, "close", 0.0,
                          cfg["near_target"], max(20, sep), max(30, sep * 2))
                hi_i = max((p[0], p[2]), key=lambda x: x.p).i
                out.append(dict(type="triple", piv=[(p[0], "T1"), (p[1], "N1"), (p[2], "T2"), (p[3], "N2"), (p[4], "T3")],
                                neck=neck, top=top, height=top - neck, walk=w,
                                div_pair=(hi_i, p[4].i) if p[4].p > max(p[0].p, p[2].p) else None))
        # ---- head & shoulders: LS N1 HD N2 RS
        if j + 4 < len(sw):
            ls, n1, hd, n2, rs = sw[j:j + 5]
            at = a[rs.i]
            slope = (n2.p - n1.p) / (n2.i - n1.i)
            neck_fn = (lambda k, b=n1.p, i0=n1.i, m=slope: b + m * (k - i0))
            height = hd.p - neck_fn(hd.i)
            span_l, span_r = hd.i - ls.i, rs.i - hd.i
            if (hd.p - max(ls.p, rs.p) >= cfg["head_min_atr"] * at and height >= cfg["min_height_atr"] * at
                    and ls.p > neck_fn(ls.i) and rs.p > neck_fn(rs.i)
                    and abs(ls.p - rs.p) <= cfg["shoulder_sym"] * height
                    and 1 / 3 <= span_l / max(span_r, 1) <= 3 and rs.i - ls.i <= cfg["max_sep"] * 2
                    and prior.p < neck_fn(prior.i)
                    and _reversal_ok(hd.p, height, l, ls.i, rs.i - ls.i, cfg)):
                w = _walk(h, l, c, rs.i + 1, neck_fn, hd.p, rs.p, height, "touch", cfg["hs_break_atr"] * at,
                          cfg["near_target"], max(20, rs.i - ls.i), max(30, (rs.i - ls.i) * 2))
                clone = (lambda k, b=ls.p, i0=ls.i, m=slope: b + m * (k - i0))
                out.append(dict(type="hs", piv=[(ls, "LS"), (n1, "N1"), (hd, "HD"), (n2, "N2"), (rs, "RS")],
                                neck_fn=neck_fn, clone_fn=clone, top=hd.p, rs=rs.p, height=height, walk=w, div_pair=None))
    return out


def _rects(sw, h, l, c, a, cfg):
    out = []
    e = len(sw) - 1
    while e >= 3:
        best = None
        for s in range(e - 3, max(-1, e - 12), -1):
            win = sw[s:e + 1]
            hs = [x.p for x in win if x.k == "H"]
            ls = [x.p for x in win if x.k == "L"]
            at = a[sw[e].i]
            if len(hs) < 2 or len(ls) < 2:
                continue
            if max(hs) - min(hs) > cfg["rect_tol_atr"] * at or max(ls) - min(ls) > cfg["rect_tol_atr"] * at:
                break
            if np.mean(hs) - np.mean(ls) < cfg["rect_min_height_atr"] * at:
                break
            if sw[e].i - sw[s].i >= cfg["rect_min_bars"] and e - s + 1 >= cfg["rect_min_swings"]:
                best = s
        if best is None:
            e -= 1
            continue
        win = sw[best:e + 1]
        top = max(x.p for x in win if x.k == "H")
        bot = min(x.p for x in win if x.k == "L")
        span = sw[e].i - sw[best].i
        out.append(dict(type="rect", piv=[(x, x.k) for x in win], top=top, bot=bot, height=top - bot,
                        walk=_walk_rect(h, l, c, sw[e].i + 1, top, bot, cfg["near_target"], span + 20, span * 3 + 40)))
        e = best - 1
    return out


def _walk_rect(h, l, c, start, top, bot, near, max_wait, max_life):
    height = top - bot
    r = {"status": "forming", "ev": start - 1, "ck": None, "dir": "range", "target": None, "ext": None}
    for k in range(start, len(c)):
        if r["status"] == "forming":
            if c[k] > top:
                r.update(status="confirmed", ev=k, ck=k, dir="bull", target=top + height, ext=h[k])
            elif c[k] < bot:
                r.update(status="confirmed", ev=k, ck=k, dir="bear", target=bot - height, ext=l[k])
            elif k - start > max_wait:
                r.update(status="expired", ev=k)
                return r
            continue
        up = r["dir"] == "bull"
        if (c[k] < bot) if up else (c[k] > top):  # stop beyond the opposite edge
            r.update(status="invalidated", ev=k)
            return r
        r["ext"] = max(r["ext"], h[k]) if up else min(r["ext"], l[k])
        if (h[k] >= r["target"]) if up else (l[k] <= r["target"]):
            r.update(status="target_hit", ev=k)
            return r
        edge = top if up else bot
        if r["status"] == "confirmed" and abs(r["target"] - ((h[k] if up else l[k]))) <= near * height and \
                ((h[k] - edge) if up else (edge - l[k])) > 0:
            r.update(status="near_target", ev=k)
        if k - r["ck"] > max_life:
            r.update(status="stale", ev=k)
            return r
    return r


def _line(i0, p0, i1, p1):
    m = (p1 - p0) / (i1 - i0) if i1 != i0 else 0.0
    return (lambda k: p0 + m * (k - i0)), m


def _flags(sw, fine, h, l, c, a, cfg):
    """Bear flags / pennants in (possibly flipped) price space: a sharp pole down, then a small rising channel
    (flag) or a converging triangle (pennant), confirmed when price closes back below the lower line."""
    out = []
    N = len(c)
    fp = cfg["flag_pivot"]
    for j in range(1, len(sw)):
        bot, top = sw[j], sw[j - 1]
        if bot.k != "L" or top.k != "H":
            continue
        pole, pb, at = top.p - bot.p, bot.i - top.i, a[bot.i]
        if pole < cfg["pole_min_atr"] * at or not (2 <= pb <= cfg["pole_max_bars"]):
            continue
        max_len = min(cfg["flag_max_bars"], max(12, pb * 4))
        fh = [x for x in fine if x.k == "H" and x.i > bot.i]
        fl = [x for x in fine if x.k == "L" and x.i > bot.i]
        r = None
        lines = None
        hi = bot.p
        for k in range(bot.i + 1, min(N, bot.i + max_len + 1)):
            hi = max(hi, h[k])
            if hi - bot.p > cfg["flag_max_retrace"] * pole:
                lines = None
                break
            kh = [x for x in fh if x.i + fp <= k - 1]
            kl = [x for x in fl if x.i + fp <= k - 1]
            if not kh or not kl or k - bot.i < cfg["flag_min_bars"]:
                continue
            if min(x.p for x in kl) < bot.p - 0.25 * at:  # a lower low means the pole is still extending
                lines = None
                continue
            # support: from the pole end, the shallowest line that stays under every low (like TradingView)
            sl = min((x.p - bot.p) / (x.i - bot.i) for x in kl)
            lower = (lambda q, b=bot.p, i0=bot.i, m=sl: b + m * (q - i0))
            # resistance: from the highest high, the line that stays over every later high
            hm = max(kh, key=lambda x: x.p)
            later = [x for x in kh if x.i > hm.i]
            su = max((x.p - hm.p) / (x.i - hm.i) for x in later) if later else sl
            upper = (lambda q, b=hm.p, i0=hm.i, m=su: b + m * (q - i0))
            flat = 0.05 * at
            if sl < -flat:
                lines = None
                continue
            # converging = pennant, roughly parallel = flag
            kind = "pennant" if (sl > flat and su < 0.5 * sl) else "flag" if su >= -flat else None
            if kind is None or upper(k) <= lower(k):
                lines = None
                continue
            lines = (kind, lower, upper, sl, su, len(kh), len(kl))
            # breakout needs a flag with two swings on the breakout side and a clean close through the line
            if len(kl) >= 2 and c[k] < lower(k) - 0.1 * a[k]:
                brk = lower(k)
                r = dict(kind=kind, ck=k, brk=brk, target=brk - pole, invalid=hi, lower=lower, upper=upper)
                break
        if r is None and lines is None:
            continue
        if r is None:
            if k < N - 1:  # ran out of time without breaking
                continue
            kind, lower, upper, sl, su, nh, nl = lines
            if nh < 2 or nl < 2:  # not a flag until both lines have two touches
                continue
            out.append(dict(type=kind, piv=[(top, "P0"), (bot, "P1")], pole=pole, status="forming", ev=bot.i,
                            ck=None, target=lower(N - 1) - pole, invalid=hi, neck_now=lower(N - 1),
                            upper_now=upper(N - 1), brk=None, ext=None, width=N - 1 - bot.i))
            continue
        # follow the breakout
        st, ev, ext = "confirmed", r["ck"], l[r["ck"]]
        life = max(20, (r["ck"] - bot.i) * 3)
        for k in range(r["ck"] + 1, N):
            if c[k] > r["invalid"]:
                st, ev = "invalidated", k
                break
            ext = min(ext, l[k])
            if l[k] <= r["target"]:
                st, ev = "target_hit", k
                break
            if st == "confirmed" and l[k] <= r["target"] + cfg["near_target"] * pole:
                st, ev = "near_target", k
            if k - r["ck"] > life:
                st, ev = "stale", k
                break
        out.append(dict(type=r["kind"], piv=[(top, "P0"), (bot, "P1")], pole=pole, status=st, ev=ev, ck=r["ck"],
                        target=r["target"], invalid=r["invalid"], neck_now=r["lower"](N - 1),
                        upper_now=r["upper"](N - 1), brk=r["brk"], ext=ext, width=r["ck"] - bot.i))
    return out


def find_divergences(sw, rsi, n_bars, cfg, fresh_only=True):
    """Regular RSI divergences between the last two swing highs (bearish) and last two swing lows (bullish)."""
    out = []
    window = cfg["pivot"] + cfg["fresh_bars"]
    for kind, d in (("H", "bear"), ("L", "bull")):
        pts = [s for s in sw if s.k == kind]
        if len(pts) < 2:
            continue
        a, b = pts[-2], pts[-1]
        if fresh_only and b.i < n_bars - 1 - window:
            continue
        if not (cfg["div_min_sep"] <= b.i - a.i <= cfg["div_max_sep"]):
            continue
        ra, rb = rsi[a.i], rsi[b.i]
        if np.isnan(ra) or np.isnan(rb):
            continue
        if d == "bear" and b.p > a.p and rb < ra and max(ra, rb) >= cfg["rsi_ob"]:
            out.append(dict(dir="bear", a=a, b=b, ra=ra, rb=rb))
        if d == "bull" and b.p < a.p and rb > ra and min(ra, rb) <= cfg["rsi_os"]:
            out.append(dict(dir="bull", a=a, b=b, ra=ra, rb=rb))
    return out


def analyse(bars: Bars, cfg_over: dict | None = None) -> dict:
    """Run every detector on one chart. Returns patterns (real prices) plus divergences and trend."""
    cfg = {**DEFAULTS, **(cfg_over or {})}
    N = len(bars)
    res = {"patterns": [], "divs": [], "trend": None, "n": N}
    if N < cfg["pivot"] * 2 + 20:
        return res
    h, l, o, c, t = bars.h, bars.l, bars.o, bars.c, bars.t
    a = _atr(h, l, c, 14)
    r = _rsi(c, cfg["rsi_len"])
    sw = find_swings(h, l, o, c, cfg["pivot"])

    e12, e25, e200 = _ema(c, 12)[-1], _ema(c, 25)[-1], _ema(c, 200)[-1]
    if not np.isnan(e200):
        res["trend"] = "up" if (c[-1] > e200 and e12 > e25) else "down" if (c[-1] < e200 and e12 < e25) else "mixed"

    raw = [(p, "bear") for p in _tops(sw, h, l, c, a, cfg)]
    raw += [(p, "bull") for p in _tops(_flip(sw), -l, -h, -c, a, cfg)]
    sign = {"bear": 1.0, "bull": -1.0}

    pats = []
    for p, d in raw:
        w = p["walk"]
        s = sign[d]
        piv = [dict(t=int(t[x.i]), p=float(x.p * s), role=role, i=x.i) for x, role in p["piv"]]
        last_i = p["piv"][-1][0].i
        if p["type"] == "hs":
            neck_now = p["neck_fn"](N - 1) * s
            neck_break = (w["neck_break"] * s) if w["neck_break"] is not None else None
            neck_desc = dict(now=neck_now, at_break=neck_break, slope=(p["neck_fn"](1) - p["neck_fn"](0)) * s)
            invalid = (p["rs"] if w["status"] != "forming" else p["top"]) * s
            extra = dict(clone_now=float(p["clone_fn"](N - 1) * s), clone_at_rs=float(p["clone_fn"](last_i) * s),
                         right_shoulder=float(p["rs"] * s), head=float(p["top"] * s))
        else:
            neck_now = p["neck"] * s
            neck_desc = dict(now=neck_now, at_break=neck_now, slope=0.0)
            invalid = p["top"] * s
            extra = {}
        target = (w["target"] * s) if w["target"] is not None else (neck_now - p["height"] * s)
        if d == "bear" and target < neck_now * 0.25:  # a measured move bigger than price: take it as a % move
            target = neck_now * neck_now / p["top"]
        gp = None
        if w["ext"] is not None:
            # fib from the post-break extreme back to the invalidation (the highs; the right shoulder for H&S)
            ext, top = w["ext"], (p["rs"] if p["type"] == "hs" else p["top"])
            gp = sorted([float((ext + (top - ext) * 0.618) * s), float((ext + (top - ext) * 0.65) * s)])
        is_div = None
        if p.get("div_pair"):
            i1, i2 = p["div_pair"]
            is_div = bool(r[i2] < r[i1]) if d == "bear" else bool(r[i2] > r[i1])
        pats.append(dict(type=p["type"], dir=d, name=NAMES[(p["type"], d)], pivots=piv, first_t=piv[0]["t"],
                         last_pivot_t=piv[-1]["t"], neck=float(neck_now), neck_info=neck_desc,
                         target=float(target), invalid=float(invalid), height=float(p["height"]),
                         height_pct=float(p["height"] / abs(p["top"]) * 100) if p["top"] else 0.0,
                         status=w["status"], ev_i=int(w["ev"]), ev_t=int(t[min(max(w["ev"], 0), N - 1)]),
                         confirm_t=int(t[w["ck"]]) if w["ck"] is not None else None, gp=gp, is_div=is_div, **extra))

    fine = find_swings(h, l, o, c, cfg["flag_pivot"])
    for f, d in [(f, "bear") for f in _flags(sw, fine, h, l, c, a, cfg)] + \
                [(f, "bull") for f in _flags(_flip(sw), _flip(fine), -l, -h, -c, a, cfg)]:
        s = sign[d]
        piv = [dict(t=int(t[x.i]), p=float(x.p * s), role=role, i=x.i) for x, role in f["piv"]]
        brk = f["brk"] * s if f["brk"] is not None else None
        top_flag = f["invalid"] * s
        pats.append(dict(type=f["type"], dir=d, name=NAMES[(f["type"], d)], pivots=piv, first_t=piv[0]["t"],
                         last_pivot_t=piv[-1]["t"], neck=float(f["neck_now"] * s),
                         neck_info=dict(now=float(f["neck_now"] * s), at_break=float(brk) if brk is not None else None,
                                        slope=0.0),
                         flag_other=float(f["upper_now"] * s), target=float(f["target"] * s), invalid=float(top_flag),
                         height=float(f["pole"]), height_pct=float(f["pole"] / abs(f["piv"][0][0].p) * 100),
                         status=f["status"], ev_i=int(f["ev"]), ev_t=int(t[min(max(f["ev"], 0), N - 1)]),
                         confirm_t=int(t[f["ck"]]) if f["ck"] is not None else None, gp=None, is_div=None,
                         bars_in_flag=int(f["width"])))

    for p in _rects(sw, h, l, c, a, cfg):
        w = p["walk"]
        piv = [dict(t=int(t[x.i]), p=float(x.p), role=role, i=x.i) for x, role in p["piv"]]
        d = w["dir"]
        gp = None
        if w["ext"] is not None:
            edge_far = p["bot"] if d == "bull" else p["top"]  # fib from the opposite edge to the extreme
            ext = w["ext"]
            gp = sorted([float(ext - (ext - edge_far) * 0.618), float(ext - (ext - edge_far) * 0.65)])
        pats.append(dict(type="rect", dir=d, name="Rectangle", pivots=piv, first_t=piv[0]["t"], last_pivot_t=piv[-1]["t"],
                         top=float(p["top"]), bottom=float(p["bot"]),
                         neck=float(p["top"] if d == "bull" else p["bot"] if d == "bear" else (p["top"] + p["bot"]) / 2),
                         neck_info=None, target=float(w["target"]) if w["target"] is not None else None,
                         target_up=float(p["top"] + p["height"]),
                         target_down=float(p["bot"] - p["height"] if p["bot"] - p["height"] > p["bot"] * 0.25
                                           else p["bot"] * p["bot"] / p["top"]),
                         invalid=float(p["bot"] if d == "bull" else p["top"] if d == "bear" else np.nan),
                         height=float(p["height"]), height_pct=float(p["height"] / p["top"] * 100),
                         status=w["status"], ev_i=int(w["ev"]), ev_t=int(t[min(max(w["ev"], 0), N - 1)]),
                         confirm_t=int(t[w["ck"]]) if w["ck"] is not None else None, gp=gp, is_div=None))

    # Keep live patterns and ones that closed within the alert window; drop doubles swallowed by a triple.
    # a swing is only known `pivot` bars after it prints, so the alert window includes that lag
    fresh_from = N - 1 - cfg["fresh_bars"] - cfg["pivot"]
    pats = [p for p in pats if p["status"] in ACTIVE or p["ev_i"] >= fresh_from]
    triples = [p for p in pats if p["type"] == "triple"]
    def inside(dbl):
        ts = {q["t"] for q in dbl["pivots"]}
        return any(tp["dir"] == dbl["dir"] and ts <= {q["t"] for q in tp["pivots"]} for tp in triples)
    pats = [p for p in pats if not (p["type"] == "double" and inside(p))]

    for p in pats:
        p["counter_trend"] = bool(res["trend"] and ((p["dir"] == "bear" and res["trend"] == "up")
                                                     or (p["dir"] == "bull" and res["trend"] == "down")))
        for q in p["pivots"]:
            q.pop("i", None)
    res["patterns"] = pats
    res["divs"] = [dict(dir=d["dir"], t_a=int(t[d["a"].i]), t_b=int(t[d["b"].i]), p_a=float(d["a"].p),
                        p_b=float(d["b"].p), rsi_a=float(d["ra"]), rsi_b=float(d["rb"]))
                   for d in find_divergences(sw, r, N, cfg)]
    res["last_close"] = float(c[-1])
    res["last_t"] = int(t[-1])
    return res
