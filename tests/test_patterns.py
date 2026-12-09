"""Offline tests: build synthetic charts with a known pattern and check the detectors find it."""
import numpy as np

from scanner.patterns import analyse
from scanner.timeframes import Bars, Clock, HOUR, DAY, resample

T0 = 1_700_000_000_000 // (4 * HOUR) * (4 * HOUR)


def path(waypoints, noise=0.15, seed=1):
    """waypoints: list of (bar_index, price). Returns Bars with a gentle wiggle."""
    rng = np.random.default_rng(seed)
    xs, ys = zip(*waypoints)
    n = xs[-1] + 1
    mid = np.interp(np.arange(n), xs, ys)
    c = mid + rng.normal(0, noise, n)
    o = np.concatenate([[c[0]], c[:-1]])
    h = np.maximum(o, c) + np.abs(rng.normal(0, noise, n))
    l = np.minimum(o, c) - np.abs(rng.normal(0, noise, n))
    t = T0 + np.arange(n) * 4 * HOUR
    return Bars(t, o, h, l, c, np.ones(n))


def names(res):
    return {(p["name"], p["status"]) for p in res["patterns"]}


def test_double_top_confirmed():
    b = path([(0, 80), (40, 100), (60, 90), (80, 100.2), (95, 88), (100, 87)])
    res = analyse(b, {"fresh_bars": 30})
    dts = [p for p in res["patterns"] if p["name"] == "Double Top"]
    assert dts, names(res)
    p = dts[0]
    assert p["status"] in ("confirmed", "near_target"), p["status"]
    assert 89 < p["neck"] < 91
    assert 78 < p["target"] < 82  # measured move ~10 below a ~90 neckline


def test_double_bottom_mirror():
    b = path([(0, 120), (40, 100), (60, 110), (80, 99.8), (95, 112), (100, 113)])
    res = analyse(b, {"fresh_bars": 30})
    db = [p for p in res["patterns"] if p["name"] == "Double Bottom"]
    assert db and db[0]["status"] in ("confirmed", "near_target"), names(res)
    assert db[0]["target"] > db[0]["neck"]


def test_inverse_hs_and_clone():
    b = path([(0, 130), (30, 100), (45, 115), (65, 90), (85, 115.5), (105, 101), (125, 122), (130, 123)])
    res = analyse(b, {"fresh_bars": 30})
    ihs = [p for p in res["patterns"] if p["name"] == "Inverse H&S"]
    assert ihs, names(res)
    p = ihs[0]
    assert p["status"] in ("confirmed", "near_target", "target_hit")
    assert p["head"] < p["right_shoulder"]
    assert p["invalid"] == p["right_shoulder"]  # once confirmed, losing the RS low invalidates
    assert abs(p["clone_at_rs"] - 100) < 4      # clone neckline anchored on the left shoulder low


def test_hs_invalidated():
    b = path([(0, 70), (30, 100), (45, 85), (65, 110), (85, 85.5), (105, 99), (120, 84), (130, 104)])
    res = analyse(b, {"fresh_bars": 40})
    hs = [p for p in res["patterns"] if p["name"] == "Head & Shoulders"]
    assert hs and hs[0]["status"] == "invalidated", names(res)


def test_rectangle_breakout():
    wp = [(0, 80), (20, 100)]
    x = 20
    for _ in range(3):
        wp += [(x + 10, 90), (x + 20, 100)]
        x += 20
    wp += [(x + 10, 90.3), (x + 25, 108), (x + 28, 109)]
    b = path(wp, noise=0.1)
    res = analyse(b, {"fresh_bars": 30})
    rect = [p for p in res["patterns"] if p["type"] == "rect"]
    assert rect, names(res)
    r = rect[0]
    assert r["dir"] == "bull" and r["status"] in ("confirmed", "near_target", "target_hit"), r
    assert abs(r["target_up"] - (r["top"] + r["height"])) < 1e-9


def test_bearish_divergence():
    # strong rally into a high, pullback, weaker grind to a marginally higher high
    wp = [(0, 50), (30, 100), (45, 92), (75, 101), (80, 99)]
    b = path(wp, noise=0.05)
    res = analyse(b, {"fresh_bars": 6, "pivot": 3})
    assert any(d["dir"] == "bear" for d in res["divs"]), res["divs"]


def test_resample_3d_and_week():
    clock = Clock({"2d": "1970-01-01", "3d": "1970-01-01"})
    n = 60
    t = (T0 // DAY) * DAY + np.arange(n) * DAY
    c = np.arange(n, dtype=float)
    d = Bars(t, c, c + 1, c - 1, c, np.ones(n))
    now = int(t[-1] + DAY)
    w = resample(d, "1w", clock, now)
    assert all(((x - 4 * DAY) % (7 * DAY)) == 0 for x in w.t)  # Monday opens
    d3 = resample(d, "3d", clock, now)
    assert all(x % (3 * DAY) == 0 for x in d3.t)
    assert d3.h[0] == d3.c[0] + 1 and d3.o[0] == d3.c[0] - 2


def test_random_walks_do_not_crash_and_stay_sane():
    total = 0
    for seed in range(60):
        rng = np.random.default_rng(seed)
        n = 300
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.012, n)))
        o = np.concatenate([[c[0]], c[:-1]])
        h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.004, n)))
        l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.004, n)))
        res = analyse(Bars(T0 + np.arange(n) * 4 * HOUR, o, h, l, c, np.ones(n)))
        for p in res["patterns"]:
            assert p["status"] in ("forming", "confirmed", "near_target", "target_hit", "invalidated", "expired", "stale")
            if p["type"] != "rect" and p["status"] in ("confirmed", "near_target"):
                assert (p["target"] < p["neck"]) == (p["dir"] == "bear")
        total += len(res["patterns"])
    assert total < 60 * 8, total  # live setups per chart should be a handful, not noise


def test_bull_flag_after_impulse_is_not_a_double_top():
    # ICPUSDT 1h, 8 Dec 2026: 1.355 -> 1.665 impulse, then a falling channel with lower highs (bull flag)
    wp = [(0, 1.45), (20, 1.36), (35, 1.52), (45, 1.47), (70, 1.665), (78, 1.615), (88, 1.648),
          (100, 1.598), (110, 1.632), (112, 1.629)]
    b = path(wp, noise=0.008, seed=2)
    old = analyse(b, {"fresh_bars": 40, "min_impulse_ratio": 0, "eq_height": 99})
    assert any(p["name"] == "Double Top" for p in old["patterns"])  # the v1 rules fell for it
    res = analyse(b, {"fresh_bars": 40})
    assert not [p for p in res["patterns"] if p["name"] in ("Double Top", "Triple Top", "Head & Shoulders")], \
        [(p["name"], p["status"]) for p in res["patterns"]]


def test_huge_weekly_pattern_target_stays_positive():
    b = path([(0, 2), (30, 9), (45, 5), (65, 12), (85, 9.2), (105, 5.2), (125, 8.8), (140, 2.5), (150, 2.2)], noise=0.05)
    res = analyse(b, {"fresh_bars": 60})
    for p in res["patterns"]:
        assert p["target"] is None or p["target"] > 0, (p["name"], p["target"])


def _flag_path(breakout):
    wp = [(0, 1.40), (20, 1.38), (40, 1.665), (46, 1.62), (52, 1.650), (58, 1.605), (64, 1.640), (70, 1.592),
          (75, 1.605)]
    if breakout:
        wp += [(80, 1.70), (84, 1.72)]
    return path(wp, noise=0.003, seed=4)


def test_bull_flag_forming_then_breaking():
    res = analyse(_flag_path(False), {"fresh_bars": 10})
    fl = [p for p in res["patterns"] if p["type"] in ("flag", "pennant") and p["dir"] == "bull"]
    assert fl and fl[0]["status"] == "forming", [(p["name"], p["status"]) for p in res["patterns"]]
    res = analyse(_flag_path(True), {"fresh_bars": 10})
    fl = [p for p in res["patterns"] if p["type"] in ("flag", "pennant") and p["dir"] == "bull"]
    assert fl and fl[0]["status"] in ("confirmed", "near_target"), [(p["name"], p["status"]) for p in res["patterns"]]
    assert fl[0]["target"] > 1.85  # breakout + pole (~0.28)


def test_bear_pennant():
    wp = [(0, 2.0), (15, 2.02), (35, 1.70), (40, 1.80), (45, 1.72), (50, 1.78), (55, 1.735), (58, 1.76), (62, 1.66), (64, 1.65)]
    res = analyse(path(wp, noise=0.003, seed=5), {"fresh_bars": 10})
    pn = [p for p in res["patterns"] if p["type"] in ("flag", "pennant") and p["dir"] == "bear"]
    assert pn and pn[0]["status"] in ("confirmed", "near_target"), [(p["name"], p["status"]) for p in res["patterns"]]


def _recs(res, tf="1h"):
    out = []
    for i, p in enumerate(res["patterns"]):
        p["_close"] = res["last_close"]
        out.append({"id": str(i), "coin": "ICP", "tf": tf, "status": p["status"], "p": p})
    return out


def test_stack_double_bottom_plus_bull_flag():
    # ICP 1h: double bottom 1.36 / 1.37, neckline ~1.52, rally to 1.665 (target ~1.68 not reached), bull flag
    wp = [(0, 1.75), (30, 1.36), (45, 1.52), (60, 1.37), (80, 1.60), (90, 1.665), (96, 1.625), (102, 1.652),
          (108, 1.612), (114, 1.645), (120, 1.603), (125, 1.615)]
    res = analyse(path(wp, noise=0.003, seed=6), {"fresh_bars": 20})
    from scanner import stacks
    recs = _recs(res)
    names = {(r["p"]["name"], r["status"]) for r in recs}
    assert any(n == "Double Bottom" and st in ("confirmed", "near_target") for n, st in names), names
    flag = next(r for r in recs if r["p"]["type"] in ("flag", "pennant") and r["p"]["dir"] == "bull")
    found = stacks.find(flag, recs)
    assert any(k == "continuation" and "Double Bottom" in txt for k, txt in found), found


def test_stack_bear_pennant_at_range_low():
    from scanner import stacks
    rng = {"id": "r", "coin": "X", "tf": "4h", "status": "forming",
           "p": {"type": "rect", "dir": "range", "name": "Rectangle", "top": 110.0, "bottom": 100.0,
                 "target_up": 120.0, "target_down": 90.0, "target": None}}
    pen = {"id": "p", "coin": "X", "tf": "1h", "status": "forming",
           "p": {"type": "pennant", "dir": "bear", "name": "Bear Pennant", "_close": 101.5, "target": 97.0}}
    found = stacks.find(pen, [rng, pen])
    assert found and found[0][0] == "range_edge" and "breakdown" in found[0][1]


def test_bnb_4h_pennant_still_forming():
    # BNBUSDT 4h, 9 Dec 2026: 574 -> 399 pole, then higher lows 410 / 437 under flat highs 470 / 467.
    # v2 drew the support through the nearest small low, called the dip to 437 a breakdown and said "flag".
    wp = [(0, 520), (10, 545), (14, 530), (20, 574), (29, 399), (32, 422), (34, 411), (45, 470), (51, 437),
          (55, 467), (57, 455), (60, 452)]
    res = analyse(path(wp, noise=1.5, seed=9), {"fresh_bars": 20})
    bear = [p for p in res["patterns"] if p["type"] in ("flag", "pennant") and p["dir"] == "bear"]
    assert bear, [(p["name"], p["status"]) for p in res["patterns"]]
    assert bear[0]["status"] == "forming", (bear[0]["name"], bear[0]["status"])
    assert bear[0]["type"] == "pennant"
