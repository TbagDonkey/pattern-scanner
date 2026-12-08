"""LOG.md: the at-a-glance log of every live setup, rewritten each run and readable on GitHub from a phone."""
from __future__ import annotations

import time

from .notify import fmt, tv_url
from .timeframes import ORDER, label

SECTIONS = [("near_target", "🎯 Near target — watch for reversal"), ("confirmed", "✅ Confirmed (neckline broken)"),
            ("forming", "⏳ Forming"), ("closed", "📕 Closed in the last 72h")]


def _when(ms):
    return time.strftime("%d %b %H:%M", time.gmtime(ms / 1000))


def write(path: str, state: dict, meta: dict, main_tfs: list[str], title: str = "Pattern scanner log"):
    pats = list(state["patterns"].values())
    now = meta["now"]
    rank = {tf: i for i, tf in enumerate(ORDER)}
    out = [f"# {title}", "",
           f"Updated **{_when(now)} UTC** · {meta['coins']} coins ({meta['source']}) · "
           f"timeframes scanned this run: {', '.join(label(t) for t in meta['due']) or 'none'}", "",
           "Venues: " + " · ".join(f"{'🟢' if ok else '🔴'} {name}" for name, ok in meta["venues"]), ""]
    stk = [p for p in pats if p.get("stacks") and p["status"] in ("forming", "confirmed", "near_target")]
    if stk:
        stk.sort(key=lambda p: (-rank[p["tf"]], -p["ev_t"]))
        out += [f"## 🔥 Stacks ({len(stk)})", "", "| Coin | TF | Setup | Status | Why | Chart |", "|---|---|---|---|---|---|"]
        for p in stk[:60]:
            chart = f"[TV]({tv_url(p['tv'], p['tf'])})" if p.get("tv") else ""
            out.append(f"| {p['coin']} | {label(p['tf'])} | {p['p']['name']} | {p['status'].replace('_', ' ')} | "
                       f"{'<br>'.join(p['stacks'])} | {chart} |")
        out.append("")
    for key, title in SECTIONS:
        if key == "closed":
            rows = [p for p in pats if p["status"] in ("target_hit", "invalidated") and now - p["ev_t"] < 72 * 3600_000]
        else:
            rows = [p for p in pats if p["status"] == key and (p["tf"] in main_tfs or p.get("alerted"))]
        if not rows:
            continue
        rows.sort(key=lambda p: (-rank[p["tf"]], -p["ev_t"]))
        out += [f"## {title} ({len(rows)})", "",
                "| Coin | TF | Pattern | Since | Neck / range | Target | Invalid | Conf | Chart |",
                "|---|---|---|---|---|---|---|---|---|"]
        for p in rows[:150]:
            q = p["p"]
            d = {"bear": "🔴", "bull": "🟢", "range": "⚪"}[q["dir"]]
            ni = q.get("neck_info") or {}
            neck = (f"{fmt(q['bottom'])}–{fmt(q['top'])}" if q["type"] == "rect"
                    else fmt(ni["at_break"]) if q["type"] == "hs" and ni.get("at_break") is not None else fmt(q["neck"]))
            tgt = (f"↑{fmt(q['target_up'])} ↓{fmt(q['target_down'])}" if q["type"] == "rect" and q["dir"] == "range"
                   else fmt(q["target"]))
            c = p.get("conf")
            conf = f"{c['n']}/{c['of']}" if c else "–"
            flags = ("🔥" if q.get("is_div") else "") + ("⚠️" if q.get("counter_trend") else "")
            st = "" if key != "closed" else (" 🎯" if p["status"] == "target_hit" else " ❌")
            chart = f"[TV]({tv_url(p['tv'], p['tf'])})" if p.get("tv") else ""
            out.append(f"| {p['coin']} | {label(p['tf'])} | {d} {q['name']}{flags}{st} | {_when(p['ev_t'])} | {neck} | "
                       f"{tgt} | {fmt(q['invalid'])} | {conf} | {chart} |")
        out.append("")
    out += ["---", "🔥 pattern is itself an RSI divergence · ⚠️ counter-trend on that timeframe · "
            "Conf = exchanges/markets showing the same pattern (checked when an alert fires)"]
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")
