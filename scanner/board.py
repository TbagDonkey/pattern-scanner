"""Live setups board on Discord: a few messages in their own channel, edited in place every run.

Uses the DISCORD_WEBHOOK_SETUPS webhook. Webhooks can edit and delete the messages they posted, so the board
stays as one block at the top of the channel instead of a new list every 15 minutes.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request

from .notify import fmt
from .timeframes import ORDER, label

DESC_MAX = 3900      # Discord: 4096 per embed description
MSG_MAX = 5800       # Discord: 6000 characters across all embeds in one message
EMBEDS_MAX = 10      # Discord: 10 embeds per message
STATUS_ICON = {"Forming": "⏳", "Confirmed": "✅", "Near target": "🏁"}
TF_COLOUR = {"1M": 0x8E44AD, "1W": 0x8E44AD, "3D": 0x2980B9, "2D": 0x2980B9, "1D": 0x2980B9,
             "12h": 0x16A085, "4h": 0x16A085, "2h": 0x7F8C8D}


def _line(r: dict) -> str:
    side = "🟢" if r["Side"] == "Long" else "🔴"
    coin = f"[{r['Coin']}]({r['Chart']})" if r["Chart"] else r["Coin"]
    flags = ("🔥" if r["Div"] else "") + ("⚠️" if r["Counter-trend"] else "")
    zone = " · 📍 **IN ZONE**" if r["In zone"] else ""
    entry = fmt(r["_lo"]) if r["_lo"] == r["_hi"] else f"{fmt(r['_lo'])}–{fmt(r['_hi'])}"
    away = "" if r["_to_entry"] is None or r["In zone"] else f" · {abs(r['_to_entry']):.1f}% away"
    rr = f" · R:R {r['R:R']}" if r["R:R"] else ""
    conf = f" · {r['Conf']}" if r["Conf"] else ""
    stack = " · 🔗 stack" if r["Stacks"] else ""
    return (f"{side} **{coin}** {r['Setup']}{flags} · {STATUS_ICON.get(r['Status'], '')} {r['Status']}{zone}\n"
            f"└ {r['Entry type']}: **{entry}** · SL {fmt(r['_stop'])} · TP {fmt(r['_target'])}{rr}{away}{conf}{stack}")


def render(rows: list[dict], now: int, max_messages: int = 8, title: str = "📋 Live setups (2h+)") -> list[dict]:
    """Rows -> webhook payloads (list of messages, each with up to 10 embeds)."""
    by_tf: dict[str, list[dict]] = {}
    for r in rows:
        by_tf.setdefault(r["TF"], []).append(r)
    embeds = []
    for tf in sorted(by_tf, key=lambda t: -ORDER.index({"1D": "1d", "2D": "2d", "3D": "3d", "1W": "1w"}.get(t, t))):
        lines, part = [_line(r) for r in by_tf[tf]], 1
        n_zone = sum(1 for r in by_tf[tf] if r["In zone"])
        chunk = []
        for ln in lines + [None]:
            if ln is None or sum(len(x) + 1 for x in chunk) + len(ln) > DESC_MAX:
                if chunk:
                    t = f"{tf} · {len(by_tf[tf])} setups" + (f" · {n_zone} in zone" if n_zone else "")
                    embeds.append({"title": t + (f" ({part})" if part > 1 or ln is not None else ""),
                                   "description": "\n".join(chunk), "color": TF_COLOUR.get(tf, 0x34495E)})
                    part += 1
                chunk = []
            if ln is not None:
                chunk.append(ln)
    head = {"title": title,
            "description": (f"Updated <t:{now // 1000}:R> · {len(rows)} setups · "
                            f"{sum(1 for r in rows if r['In zone'])} in zone now\n"
                            "📍 in entry zone · 🔥 pattern is an RSI div · ⚠️ counter-trend · 🔗 stacks with another "
                            "setup · x/y = exchanges showing it · SL includes the buffer beyond the highs")
            if rows else f"Updated <t:{now // 1000}:R> · no live 2h+ setups right now.",
            "color": 0x34495E}
    msgs, cur, size = [], [head], len(head["title"]) + len(head["description"])
    for e in embeds:
        n = len(e["title"]) + len(e["description"])
        if len(cur) >= EMBEDS_MAX or size + n > MSG_MAX:
            msgs.append(cur)
            cur, size = [], 0
        cur.append(e)
        size += n
    msgs.append(cur)
    if len(msgs) > max_messages:
        dropped = sum(e["description"].count("\n└") for m in msgs[max_messages:] for e in m)
        msgs = msgs[:max_messages]
        msgs[-1][-1]["footer"] = {"text": f"+{dropped} lower-timeframe setups not shown (see SETUPS.csv on GitHub)"}
    return [{"username": "Pattern Scanner", "embeds": m, "allowed_mentions": {"parse": []}} for m in msgs]


def _call(method: str, url: str, payload: dict | None = None, log=print):
    data = json.dumps(payload).encode() if payload is not None else None
    for _ in range(4):
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json", "User-Agent": "pattern-scanner"})
        try:
            body = urllib.request.urlopen(req, timeout=20).read()
            time.sleep(0.6)
            return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    wait = float(json.loads(e.read()).get("retry_after", 2))
                except Exception:
                    wait = 2
                time.sleep(min(wait, 30) + 0.5)
                continue
            if e.code == 404:
                return None  # message was deleted in Discord
            log(f"board {method} error {e.code}: {e.read()[:200]!r}")
            return False
        except Exception as e:
            log(f"board {method} error: {e}")
            time.sleep(2)
    return False


def sync(url: str | None, payloads: list[dict], state: dict, log=print, dry_run: bool = False, key: str = "board"):
    """Edit the board messages in place; repost the whole board if the message count changed or one was deleted."""
    if dry_run or not url:
        for p in payloads:
            for e in p["embeds"]:
                log(f"[{key}] {e['title']}\n    " + e["description"].replace("\n", "\n    "))
        return
    url = url.split("?")[0].rstrip("/")
    b = state.setdefault(key, {"ids": [], "hashes": []})
    hashes = [hashlib.sha1(json.dumps(p, sort_keys=True).encode()).hexdigest() for p in payloads]
    if len(b["ids"]) == len(payloads):
        ok = True
        for i, (mid, p, h) in enumerate(zip(b["ids"], payloads, hashes)):
            if b["hashes"][i] == h:
                continue
            r = _call("PATCH", f"{url}/messages/{mid}", p, log)
            if r is None:
                ok = False
                break
            if r is not False:
                b["hashes"][i] = h
        if ok:
            return
    for mid in b["ids"]:  # start over so the board stays in order
        _call("DELETE", f"{url}/messages/{mid}", None, log)
    b["ids"], b["hashes"] = [], []
    for p, h in zip(payloads, hashes):
        r = _call("POST", f"{url}?wait=true", p, log)
        if r:
            b["ids"].append(r["id"])
            b["hashes"].append(h)
