"""Discord webhook alerts."""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request

from .timeframes import TV_INTERVAL, label

STATUS_TEXT = {
    "forming": "FORMING",
    "confirmed": "CONFIRMED — neckline broken",
    "near_target": "NEAR TARGET — watch for reversal",
    "target_hit": "TARGET HIT — trade over",
    "invalidated": "INVALIDATED",
}
COLOUR = {"bear": 0xE74C3C, "bull": 0x2ECC71, "range": 0x95A5A6,
          "near_target": 0xF1C40F, "invalidated": 0x7F8C8D, "target_hit": 0x3498DB, "div": 0x9B59B6}


def fmt(p) -> str:
    if p is None or (isinstance(p, float) and math.isnan(p)):
        return "–"
    a = abs(p)
    if a >= 1000:
        return f"{p:,.1f}"
    d = 2 if a >= 1 else min(10, 3 - int(math.floor(math.log10(a))) if a > 0 else 2)
    return f"{p:.{max(d, 2)}f}"


def tv_url(sym: str, tf: str) -> str:
    return f"https://www.tradingview.com/chart/?symbol={sym}&interval={TV_INTERVAL[tf]}"


def pattern_embed(rec: dict) -> dict:
    p = rec["p"]
    st = rec["status"]
    d = p["dir"]
    arrow = {"bear": "🔴", "bull": "🟢", "range": "⚪"}[d]
    name = p["name"] + ("" if p["type"] != "rect" or d == "range" else (" breakout ↑" if d == "bull" else " breakdown ↓"))
    lines = []
    if p["type"] == "rect":
        lines.append(f"**Range** {fmt(p['bottom'])} – {fmt(p['top'])}  ({p['height_pct']:.1f}%)")
        if d == "range":
            lines.append(f"**Targets** ↑ {fmt(p['target_up'])}  ·  ↓ {fmt(p['target_down'])}")
        else:
            lines.append(f"**Target** {fmt(p['target'])}  ·  **Stop beyond** {fmt(p['invalid'])}")
    elif p["type"] in ("flag", "pennant"):
        brk = p["neck_info"]["at_break"] if p["neck_info"]["at_break"] is not None else p["neck"]
        lines.append(f"**{'Breakout' if st != 'forming' else 'Break'} line** {fmt(brk)}  ·  **Pole** {p['height_pct']:.1f}%"
                     + ("  (close beyond it triggers)" if st == "forming" else ""))
        lines.append(f"**Target** {fmt(p['target'])}  ·  **Invalidation** {fmt(p['invalid'])} (flag extreme)")
    else:
        neck = p["neck_info"]["at_break"] if p["neck_info"] and p["neck_info"]["at_break"] is not None else p["neck"]
        lines.append(f"**Neckline** {fmt(neck)}  ·  **Height** {p['height_pct']:.1f}%")
        lines.append(f"**Target** {fmt(p['target'])}  ·  **Invalidation** {fmt(p['invalid'])}"
                     + ("  (right shoulder)" if p["type"] == "hs" and st != "forming" else ""))
        if p["type"] == "hs":
            lines.append(f"**Cloned neckline** {fmt(p['clone_now'])} now (early-entry / invalidation line)")
    if p.get("gp") and st in ("confirmed", "near_target"):
        lines.append(f"**Fib 0.618–0.65** {fmt(p['gp'][0])} – {fmt(p['gp'][1])}")
    c = rec.get("conf")
    if c:
        tick = "✅" if c["n"] == c["of"] else "⚠️" if c["n"] > 1 else "❗"
        lines.append(f"\n**Confluence {c['n']}/{c['of']}** {tick}  ·  {c['bias']}")
        for h in c["hit"]:
            lines.append(f"✔ {h['venue']}" + ("" if h["status"] == st else f" ({h['status'].replace('_', ' ')})"))
        for m in c["miss"]:
            lines.append(f"✖ {m}")
    flags = []
    for s_ in rec.get("stacks") or []:
        flags.append(f"🔥 **{s_}**")
    if p.get("is_div"):
        flags.append("🔥 Pattern itself is an RSI divergence")
    if p.get("counter_trend"):
        flags.append("⚠️ Counter-trend on this timeframe: consider smaller size")
    if rec.get("context") and not rec.get("stacks"):
        flags.append(f"🧭 {rec['context']}")
    if flags:
        lines.append("\n" + "\n".join(flags))
    if rec.get("tv"):
        lines.append(f"\n[Open on TradingView]({tv_url(rec['tv'], rec['tf'])})")
    colour = 0xE67E22 if rec.get("stacks") else COLOUR.get(st, COLOUR[d])
    return {"title": ("🔥 STACK · " if rec.get("stacks") else "") + f"{arrow} {name} · {rec['coin']} · {label(rec['tf'])} — {STATUS_TEXT[st]}",
            "description": "\n".join(lines)[:4000], "color": colour,
            "footer": {"text": f"Primary: {rec['venue_label']}"},
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(rec["ev_t"] / 1000))}


def div_embed(rec: dict) -> dict:
    d = rec["div"]
    arrow = "🟢" if d["dir"] == "bull" else "🔴"
    kind = "Bullish" if d["dir"] == "bull" else "Bearish"
    lines = [f"RSI {d['rsi_a']:.0f} → {d['rsi_b']:.0f} while price {fmt(d['p_a'])} → {fmt(d['p_b'])}",
             f"🧭 {rec['context']}"]
    if rec.get("tv"):
        lines.append(f"[Open on TradingView]({tv_url(rec['tv'], rec['tf'])})")
    return {"title": f"{arrow} {kind} RSI div · {rec['coin']} · {label(rec['tf'])}",
            "description": "\n".join(lines), "color": COLOUR["div"],
            "footer": {"text": rec["venue_label"]},
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(d["t_b"] / 1000))}


class Discord:
    def __init__(self, hooks: dict[str, str | None], dry_run: bool = False, log=print):
        self.hooks = hooks
        self.dry = dry_run or not any(hooks.values())
        self.log = log
        self.queue: dict[str, list[dict]] = {}

    _instances: list = []

    def add(self, channel: str, embed: dict):
        if channel == "tradfi" and not self.hooks.get(channel):
            return  # stocks / indexes only go to their own channel (they're still in LOG_TRADFI.md)
        if not self.hooks.get(channel):  # missing webhook: fall back to confirmed, then any channel that exists
            channel = next((c for c in ("confirmed", *self.hooks) if self.hooks.get(c)), channel)
        self.queue.setdefault(channel, []).append(embed)
        if self not in Discord._instances:
            Discord._instances.append(self)

    @classmethod
    def flush_all(cls):
        for d in cls._instances:
            d.flush()

    def flush(self):
        for ch, embeds in self.queue.items():
            url = self.hooks.get(ch)
            for i in range(0, len(embeds), 10):  # Discord takes up to 10 embeds per message
                batch = embeds[i:i + 10]
                if self.dry or not url:
                    for e in batch:
                        self.log(f"[{ch}] {e['title']}\n    " + e["description"].replace("\n", "\n    "))
                    continue
                self._post(url, {"username": "Pattern Scanner", "embeds": batch})
                time.sleep(1.2)
        self.queue.clear()

    def _post(self, url: str, payload: dict):
        data = json.dumps(payload).encode()
        for _ in range(4):
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json",
                                                                 "User-Agent": "pattern-scanner"})
            try:
                urllib.request.urlopen(req, timeout=20).read()
                return
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    try:
                        wait = float(json.loads(e.read()).get("retry_after", 2))
                    except Exception:
                        wait = 2
                    time.sleep(min(wait, 30) + 0.5)
                    continue
                self.log(f"discord error {e.code}: {e.read()[:200]!r}")
                return
            except Exception as e:
                self.log(f"discord error: {e}")
                time.sleep(2)
