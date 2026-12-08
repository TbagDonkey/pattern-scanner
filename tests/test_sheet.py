import csv

from scanner import sheet


def _rec(coin, tf, status, p):
    return {"coin": coin, "tf": tf, "status": status, "p": p, "ev_t": 0, "tv": f"BYBIT:{coin}USDT.P"}


def test_setups_csv(tmp_path):
    st = {"px": {"AAA": {"c": 11.0}, "BBB": {"c": 9.0}, "CCC": {"c": 11.0}}, "patterns": {
        "a": _rec("AAA", "4h", "confirmed", dict(type="double", dir="bull", name="Double Bottom", neck=10, invalid=8,
                                                 target=12, gp=[10.2, 10.3])),
        "b": _rec("BBB", "1d", "forming", dict(type="rect", dir="range", name="Rectangle", top=10, bottom=8,
                                               target=None, target_down=6, invalid=float("nan"))),
        "c": _rec("CCC", "1h", "confirmed", dict(type="double", dir="bull", name="Double Bottom", neck=10, invalid=8,
                                                 target=12, gp=None)),   # below 2h: left out
        "d": _rec("AAA", "4h", "confirmed", dict(type="double", dir="bear", name="Double Top", neck=10, invalid=12,
                                                 target=13, gp=None)),   # broken levels: left out
    }}
    out = tmp_path / "s.csv"
    n = sheet.write(str(out), st, {"now": 0}, ["2h", "4h", "12h", "1d"])
    rows = list(csv.DictReader(open(out)))
    assert n == 3 and [r["TF"] for r in rows] == ["1D", "1D", "4h"]
    assert {r["Side"] for r in rows[:2]} == {"Long", "Short"}
    a = rows[2]
    assert a["Entry type"] == "Fib 0.618–0.65" and float(a["Stop"]) < 8 and float(a["Target"]) == 12
