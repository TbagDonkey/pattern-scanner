"""SETUPS.csv: one row per live 2h+ setup with entry zone, stop and target, for Google Sheets (IMPORTDATA) or GitHub.

Rules (Terry's):
- Target = measured move from the neckline. Stop = slightly beyond the highs / right shoulder / opposite range edge.
- Confirmed: enter on the pullback, ideally the 0.618-0.65 of the move off the neckline; before price has
  extended, the zone is the neckline retest. H&S: part on the break, add toward the right shoulder.
- Forming H&S: the cloned neckline is the early (pre-confirmation) entry.
- Forming double/triple: entry on the neckline break.
- Range not yet broken: one row each way, entry on the break, stop beyond the opposite edge.
Flags and pennants are left out (confluence only); they show up in the Stacks column of the setup they support.
"""
from __future__ import annotations

import csv
import math
import time

from .notify import tv_url
from .timeframes import ORDER, label

COLUMNS = ["Coin", "TF", "Setup", "Side", "Status", "Price", "Entry from", "Entry to", "Entry type", "In zone",
           "Stop", "Target", "R:R", "% to entry", "% to target", "Div", "Counter-trend", "Conf", "Stacks",
           "Since (UTC)", "Chart", "Updated (UTC)"]
REVERSALS = ("double", "triple", "hs", "rect")
STATUS = {"forming": "Forming", "confirmed": "Confirmed", "near_target": "Near target"}


def _r(x):
    """Round to 5 significant figures so the sheet can sort numbers without showing float noise."""
    if x is None or (isinstance(x, float) and math.isnan(x)) or x == 0:
        return x
    return round(x, max(0, 4 - int(math.floor(math.log10(abs(x))))))


def _when(ms):
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ms / 1000)) if ms else ""


def _plans(q: dict, status: str) -> list[dict]:
    """Entry zone / stop / target for one pattern. More than one plan for an unbroken range (one each way)."""
    t, d = q["type"], q["dir"]
    if t == "rect" and d == "range":
        h = q["top"] - q["bottom"]
        return [dict(side="Long", lo=q["top"], hi=q["top"], kind="Range break up", stop=q["bottom"], target=q["top"] + h),
                dict(side="Short", lo=q["bottom"], hi=q["bottom"], kind="Range break down", stop=q["top"],
                     target=q["target_down"])]
    side = "Long" if d == "bull" else "Short"
    target, stop = q.get("target"), q.get("invalid")
    if t == "rect":
        edge = q["top"] if d == "bull" else q["bottom"]
    elif t == "hs" and q.get("neck_info") and q["neck_info"].get("at_break") is not None:
        edge = q["neck_info"]["at_break"]
    else:
        edge = q["neck"]
    if status == "forming":
        if t == "hs" and q.get("clone_now") is not None:
            # stop for the cloned-neckline entry is the head until the right shoulder is in
            return [dict(side=side, lo=q["clone_now"], hi=q["clone_now"], kind="Cloned neckline (early)",
                         stop=stop, target=target)]
        return [dict(side=side, lo=edge, hi=edge, kind="Neckline break", stop=stop, target=target)]
    gp = q.get("gp")
    if gp:
        kind = "Break + add at 0.618–0.65" if t == "hs" else "Fib 0.618–0.65"
        return [dict(side=side, lo=gp[0], hi=gp[1], kind=kind, stop=stop, target=target)]
    return [dict(side=side, lo=edge, hi=edge, kind="Neckline retest", stop=stop, target=target)]


def _sane(pl: dict) -> bool:
    """Drop rows whose levels don't line up (stop-entry-target order), so a stale record can't mislead."""
    lo, hi, stop, tgt = pl["lo"], pl["hi"], pl["stop"], pl["target"]
    if None in (lo, hi, stop, tgt) or any(isinstance(v, float) and math.isnan(v) for v in (lo, hi, stop, tgt)):
        return False
    if tgt <= 0:
        return False
    return stop < lo <= hi < tgt if pl["side"] == "Long" else tgt < lo <= hi < stop


def build(state: dict, now: int, main_tfs: list[str], stop_buffer_pct: float = 0.3,
          range_max_tf: str = "3d") -> list[dict]:
    """Every live 2h+ setup as a row (CSV columns plus _raw values used by the Discord board)."""
    px = state.get("px", {})
    rank = {tf: i for i, tf in enumerate(ORDER)}
    rows = []
    for rec in state["patterns"].values():
        q = rec.get("p")
        if not q or rec["status"] not in STATUS or rec["tf"] not in main_tfs or q["type"] not in REVERSALS:
            continue
        if q["type"] == "rect" and q["dir"] == "range" and rank[rec["tf"]] > rank.get(range_max_tf, 99):
            continue  # unbroken weekly / monthly ranges: stops too far away to be a plan
        price = (px.get(rec["coin"]) or {}).get("c")
        for pl in _plans(q, rec["status"]):
            if not _sane(pl):
                continue
            buf = 1 + stop_buffer_pct / 100 * (1 if pl["side"] == "Short" else -1)
            stop = pl["stop"] * buf
            mid = (pl["lo"] + pl["hi"]) / 2
            rr = abs(pl["target"] - mid) / abs(mid - stop) if mid != stop else None
            if price:
                if pl["lo"] <= price <= pl["hi"]:
                    to_entry = 0.0
                else:
                    near = pl["lo"] if abs(price - pl["lo"]) < abs(price - pl["hi"]) else pl["hi"]
                    to_entry = (near - price) / price * 100
                to_tgt = (pl["target"] - price) / price * 100
                zone_tol = 0.003 * price
                in_zone = "YES" if pl["lo"] - zone_tol <= price <= pl["hi"] + zone_tol else ""
                # already through the target or the stop: not a live trade any more
                if (pl["side"] == "Long" and (price >= pl["target"] or price <= stop)) or \
                        (pl["side"] == "Short" and (price <= pl["target"] or price >= stop)):
                    continue
            else:
                to_entry = to_tgt = None
                in_zone = ""
            c = rec.get("conf")
            rows.append(dict(zip(COLUMNS, [
                rec["coin"], label(rec["tf"]), q["name"], pl["side"], STATUS[rec["status"]], _r(price),
                _r(pl["lo"]), _r(pl["hi"]), pl["kind"], in_zone, _r(stop), _r(pl["target"]),
                round(rr, 2) if rr else None, round(to_entry, 2) if to_entry is not None else None,
                round(to_tgt, 2) if to_tgt is not None else None,
                "YES" if q.get("is_div") else "", "YES" if q.get("counter_trend") else "",
                f"{c['n']}/{c['of']}" if c else "", " | ".join(rec.get("stacks") or []),
                _when(rec.get("ev_t")), tv_url(rec["tv"], rec["tf"]) if rec.get("tv") else "", _when(now)])) | {
                "_rank": rank[rec["tf"]], "_dist": abs(to_entry) if to_entry is not None else 1e9,
                "_dir": q["dir"], "_lo": pl["lo"], "_hi": pl["hi"], "_stop": stop, "_target": pl["target"],
                "_to_entry": to_entry})
    # highest timeframe first, then whatever is closest to its entry
    rows.sort(key=lambda r: (-r["_rank"], r["_dist"]))
    return rows


def write(path: str, rows: list[dict]) -> int:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return len(rows)
