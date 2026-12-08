"""Stacks: combinations of setups on the same coin that make a trade stronger than either pattern alone.

Each rule compares a new or changed setup (the child) with the other live setups on that coin at the same or a
higher timeframe (the parents, up to `max_steps` timeframes higher):

  continuation  flag / pennant in the direction of a confirmed reversal that hasn't reached its target
                (ICP: confirmed double bottom + bull flag = the double bottom still has room to run)
  range_edge    bearish setup at the bottom of a live range (breakdown risk) / bullish at the top (breakout)
  range_fade    reversal pattern at the range edge pointing back into the range (long the low / short the high)
  entry         lower-TF reversal pattern in the pullback zone of a confirmed setup going the same way
  reversal      opposite-direction pattern forming as a confirmed setup reaches its target
"""
from __future__ import annotations

from .notify import fmt
from .timeframes import ORDER, label

CONT = ("flag", "pennant")
REV = ("double", "triple", "hs")


def find(rec: dict, live: list[dict], max_steps: int = 5) -> list[tuple[str, str]]:
    C = rec["p"]
    price = C.get("_close")
    if price is None or C["dir"] == "range":
        return []
    ci = ORDER.index(rec["tf"])
    ctf = label(rec["tf"])
    out = []
    for r in live:
        if r["id"] == rec["id"]:
            continue
        pi = ORDER.index(r["tf"])
        if pi < ci or pi - ci > max_steps:
            continue
        P, ptf, pst = r["p"], label(r["tf"]), r["status"]
        if P["type"] == "rect" and P["dir"] == "range" and pst == "forming":
            span = P["top"] - P["bottom"]
            if span <= 0:
                continue
            pos = (price - P["bottom"]) / span
            rng = f"{ptf} range {fmt(P['bottom'])}–{fmt(P['top'])}"
            if C["dir"] == "bear" and pos <= 0.3:
                out.append(("range_edge", f"{C['name']} {ctf} at the bottom of the {rng}: breakdown risk, "
                                          f"range target ↓ {fmt(P['target_down'])}"))
            elif C["dir"] == "bull" and pos >= 0.7:
                out.append(("range_edge", f"{C['name']} {ctf} at the top of the {rng}: breakout risk, "
                                          f"range target ↑ {fmt(P['target_up'])}"))
            elif C["type"] in REV and C["dir"] == "bull" and pos <= 0.3:
                out.append(("range_fade", f"{C['name']} {ctf} at the low of the {rng}: long back to {fmt(P['top'])}"))
            elif C["type"] in REV and C["dir"] == "bear" and pos >= 0.7:
                out.append(("range_fade", f"{C['name']} {ctf} at the high of the {rng}: short back to {fmt(P['bottom'])}"))
            continue
        if P["dir"] not in ("bull", "bear") or P.get("target") is None:
            continue
        room = abs(P["target"] - price) / price * 100
        if pst in ("confirmed", "near_target") and P["dir"] == C["dir"]:
            if (P["dir"] == "bull") != (P["target"] > price):
                continue  # already past the target
            if C["type"] in CONT:
                out.append(("continuation", f"{C['name']} {ctf} inside {pst.replace('_', ' ')} {P['name']} {ptf}: "
                                            f"target {fmt(P['target'])} still {room:.1f}% away"))
            elif C["type"] in REV and pi > ci and pst == "confirmed":
                edge = P["neck"] if P["type"] != "rect" else (P["top"] if P["dir"] == "bull" else P["bottom"])
                lo, hi = sorted([edge, P["invalid"]])
                gp = P.get("gp")
                in_gp = gp and gp[0] * 0.997 <= price <= gp[1] * 1.003
                if lo <= price <= hi or in_gp:
                    out.append(("entry", f"{C['name']} {ctf} in the pullback zone of confirmed {P['name']} {ptf}"
                                         + (" (at the 0.618–0.65)" if in_gp else "") + f": target {fmt(P['target'])}"))
        elif pst == "near_target" and P["dir"] != C["dir"] and C["type"] in REV + CONT:
            out.append(("reversal", f"{C['name']} {ctf} at the {P['name']} {ptf} target {fmt(P['target'])}: "
                                    f"reversal setup"))
    return out
