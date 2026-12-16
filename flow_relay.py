"""Posts the Flow dashboard's chart pattern and divergence alerts to Discord.

Flow (TbagDonkey/Flow) leaves its alerts in `outbox` in patterns.json (`patterns` branch) and scan.json (`scan` branch).
The Discord webhooks are secrets of this repo, so this job does the posting. Run by .github/workflows/flow-alerts.yml.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

RAW = "https://raw.githubusercontent.com/TbagDonkey/Flow/"
SRC = (os.environ.get("FLOW_URL") or f"{RAW}patterns/patterns.json {RAW}scan/scan.json").split()
STATE = os.environ.get("FLOW_STATE") or "state/flow_sent.json"
HOOKS = {c: os.environ.get(f"DISCORD_WEBHOOK_{c.upper()}") or "" for c in ("confirmed", "forming", "momentum")}
HOUR = 3600 * 1000
MAX_AGE = {"momentum": 2 * HOUR}  # older alerts are no use any more: 6 hours for patterns, 2 for divergences
HELLO = ("✅ **Flow dashboard alerts are connected**\nWatchlist, 2h and up. Patterns forming go to the forming channel, breaks and results come here, "
         "RSI divergences go to the momentum channel.\n"
         "BREAK = lower-timeframe close · CONFIRMED = the pattern's own candle closed · FAKEOUT = it closed back inside")


def post(channel: str, text: str) -> bool:
    hook = HOOKS.get(channel) or HOOKS["confirmed"]
    data = json.dumps({"username": "Flow", "content": text, "allowed_mentions": {"parse": []}}).encode()
    for _ in range(4):
        req = urllib.request.Request(hook, data=data, headers={"Content-Type": "application/json", "User-Agent": "flow-relay"})
        try:
            urllib.request.urlopen(req, timeout=20).read()
            return True
        except urllib.error.HTTPError as e:
            if e.code != 429:
                print("Discord refused the message: HTTP", e.code)
                return False
            time.sleep(5)
        except Exception as e:  # never print the error text, it can hold the webhook address
            print("Discord could not be reached:", type(e).__name__)
            return False  # it may have arrived, so do not send it twice in one run
    return False


def main() -> int:
    if not HOOKS["confirmed"]:
        print("DISCORD_WEBHOOK_CONFIRMED is not set")
        return 1
    now, box, failed = int(time.time() * 1000), [], False
    for src in SRC:
        try:
            with urllib.request.urlopen(f"{src}?t={now}", timeout=60) as r:
                box += json.load(r).get("outbox") or []
        except Exception as e:  # one list being down must not hold up the other
            print("Could not read", src.rsplit("/", 1)[-1], type(e).__name__)
            failed = True
    first = not os.path.exists(STATE)
    sent = {} if first else json.load(open(STATE))
    new = [m for m in box if f"{m['k']}|{m['t']}" not in sent and now - m["t"] < MAX_AGE.get(m["ch"], 6 * HOUR)]
    groups: list[tuple[str, list[dict], str]] = []
    for m in sorted(new, key=lambda m: (m["ch"], m["t"])):
        text = f"{m['text']}\n-# found <t:{m['t'] // 1000}:R>"  # Discord shows this as "20 minutes ago"
        if groups and groups[-1][0] == m["ch"] and len(groups[-1][2]) + len(text) + 2 <= 1950:
            groups[-1] = (m["ch"], groups[-1][1] + [m], groups[-1][2] + "\n\n" + text)
        else:
            groups.append((m["ch"], [m], text))
    ok = 0
    if first:
        if not post("confirmed", HELLO):
            return 1
        sent["hello"] = now
    for ch, ms, text in groups:
        if post(ch, text[:2000]):
            ok += len(ms)
            for m in ms:
                sent[f"{m['k']}|{m['t']}"] = now
        else:
            failed = True
        time.sleep(1.2)
    if first or ok:
        sent = {k: v for k, v in sent.items() if k == "hello" or v > now - 72 * HOUR}
        with open(STATE, "w") as f:
            json.dump(sent, f, indent=0)
    print(f"{len(box)} alerts in Flow, {len(new)} new, {ok} posted in {len(groups)} messages" + (", first run" if first else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
