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
