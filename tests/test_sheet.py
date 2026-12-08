import csv
import json

from scanner import board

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
    n = sheet.write(str(out), sheet.build(st, 0, ["2h", "4h", "12h", "1d"]))
    rows = list(csv.DictReader(open(out)))
    assert n == 3 and [r["TF"] for r in rows] == ["1D", "1D", "4h"]
    assert {r["Side"] for r in rows[:2]} == {"Long", "Short"}
    a = rows[2]
    assert a["Entry type"] == "Fib 0.618–0.65" and float(a["Stop"]) < 8 and float(a["Target"]) == 12


def _many(n):
    pats = {}
    for i in range(n):
        tf = ["2h", "4h", "12h", "1d", "1w"][i % 5]
        pats[str(i)] = _rec(f"C{i}", tf, "confirmed", dict(type="double", dir="bull", name="Double Bottom", neck=10,
                                                          invalid=8, target=12, gp=[10.2, 10.3]))
        pats[str(i)]["stacks"] = ["bull flag 1h"] if i % 3 == 0 else []
    return {"px": {f"C{i}": {"c": 10.25 if i % 4 == 0 else 11.0} for i in range(n)}, "patterns": pats}


def test_board_fits_discord_limits():
    rows = sheet.build(_many(400), 1_700_000_000_000, ["2h", "4h", "12h", "1d", "1w"])
    msgs = board.render(rows, 1_700_000_000_000, max_messages=8)
    assert 1 < len(msgs) <= 8
    for m in msgs:
        assert len(m["embeds"]) <= 10
        assert sum(len(e["title"]) + len(e["description"]) + len(json.dumps(e.get("footer", ""))) for e in m["embeds"]) <= 6000
        assert all(len(e["description"]) <= 4096 for e in m["embeds"])
    assert "📍 **IN ZONE**" in msgs[0]["embeds"][1]["description"]
    assert msgs[0]["embeds"][1]["title"].startswith("1W")


def test_board_edits_in_place(monkeypatch):
    calls = []
    ids = iter(range(100))

    def fake(method, url, payload=None, log=print):
        calls.append(method)
        return {"id": str(next(ids))} if method == "POST" else {}
    monkeypatch.setattr(board, "_call", fake)
    st = _many(20)
    p1 = board.render(sheet.build(st, 1, ["2h", "4h", "12h", "1d", "1w"]), 1000)
    board.sync("https://discord/webhook", p1, st)
    assert calls == ["POST"] * len(p1)
    calls.clear()
    p2 = board.render(sheet.build(st, 2, ["2h", "4h", "12h", "1d", "1w"]), 2000)
    board.sync("https://discord/webhook", p2, st)
    assert calls == ["PATCH"] * len(p2)      # same number of messages: edited, not reposted
    calls.clear()
    board.sync("https://discord/webhook", p2, st)
    assert calls == []                       # nothing changed: no calls


def test_crypto_filter():
    import importlib.util
    import os
    import sys
    if importlib.util.find_spec("ccxt") is None:  # offline: use the fake exchange module
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "fake_ccxt"))
    from scanner.exchanges import is_crypto
    assert is_crypto({"id": "BTC-USDT-SWAP", "base": "BTC", "info": {"instCategory": "1"}})
    assert not is_crypto({"id": "TSLA-USDT-SWAP", "base": "TSLA", "info": {"instCategory": "3"}})
    assert not is_crypto({"id": "XAUUSDT", "base": "XAU", "info": {"isRwa": "YES"}})
    assert not is_crypto({"id": "AAPLUSDT", "base": "AAPL", "info": {"underlyingType": "EQUITY"}})
    assert not is_crypto({"id": "NVDAUSDT", "base": "NVDA", "info": {"contractType": "TRADIFI_PERPETUAL"}})
    assert is_crypto({"id": "ETHUSDT", "base": "ETH", "info": {"underlyingType": "COIN", "contractType": "PERPETUAL"}})
    assert not is_crypto({"id": "xyz:TSLA", "base": "XYZ:TSLA", "info": {}})


def test_no_htf_range_plans():
    st = {"px": {"A": {"c": 9.0}}, "patterns": {
        "w": _rec("A", "1w", "forming", dict(type="rect", dir="range", name="Rectangle", top=10, bottom=8,
                                             target=None, target_down=6, invalid=float("nan"))),
        "d": _rec("A", "1d", "forming", dict(type="rect", dir="range", name="Rectangle", top=10, bottom=8,
                                             target=None, target_down=6, invalid=float("nan")))}}
    rows = sheet.build(st, 0, ["1d", "1w"])
    assert {r["TF"] for r in rows} == {"1D"}
