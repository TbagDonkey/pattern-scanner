"""One scan run: refresh watchlist, scan timeframes whose candle just closed, track setups, alert Discord, write LOG.md."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import yaml

from . import board, report, sheet, stacks
from .confluence import cluster, same_pattern, score
from .exchanges import Hub
from .notify import Discord, div_embed, pattern_embed
from .patterns import ACTIVE, DEFAULTS, analyse
from .timeframes import ORDER, TF_MS, label, now_ms

CHANNELS = ("forming", "confirmed", "momentum", "log", "tradfi")
RANK = {"forming": 0, "confirmed": 1, "near_target": 2}
TERMINAL = ("target_hit", "invalidated", "expired", "stale")
T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:6.1f}s]", *a, flush=True)


def load_state(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"version": 1, "last_open": {}, "watchlist": {}, "venues": {}, "patterns": {}, "divs": {}}


def save_state(path, st):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(st, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def det_cfg(cfg, tf):
    d = dict(cfg.get("detection", {}))
    piv = d.pop("pivot_by_tf", {})
    d["pivot"] = piv.get(tf, d.get("pivot", DEFAULTS["pivot"]))
    return d


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--dry-run", action="store_true", help="print alerts instead of posting to Discord")
    ap.add_argument("--all", action="store_true", help="scan every timeframe now, not just ones that closed")
    ap.add_argument("--coins", help="comma list overriding the watchlist, e.g. BTC,ETH,SOL")
    ap.add_argument("--tfs", help="comma list of timeframes to scan")
    args = ap.parse_args(argv)

    with open(args.config) as f:
        cfg = yaml.safe_load(f)
    st_path = cfg.get("state_file", "state/state.json")
    if args.dry_run:  # never touch the real state or log when testing
        st_path = "/tmp/pattern-scanner-dry/state.json"
        cfg["log_file"] = "/tmp/pattern-scanner-dry/LOG.md"
        cfg.setdefault("sheet", {})["file"] = "/tmp/pattern-scanner-dry/SETUPS.csv"
        os.makedirs("/tmp/pattern-scanner-dry", exist_ok=True)
    st = load_state(st_path)
    now = now_ms()
    budget = cfg.get("max_runtime_minutes", 18) * 60
    main_tfs = cfg["channels"]["main_tfs"]
    ltf_tfs = cfg["channels"]["ltf_tfs"]

    tf_cfg = cfg.get("tradfi") or {}
    MARKETS = [  # (market, LOG file, CSV file, board webhook env, board state key, board title, log title)
        ("crypto", cfg.get("log_file", "LOG.md"), (cfg.get("sheet") or {}).get("file", "SETUPS.csv"),
         "DISCORD_WEBHOOK_SETUPS", "board", "📋 Live setups (2h+)", "Pattern scanner log"),
        ("tradfi", tf_cfg.get("log_file", "LOG_TRADFI.md"), tf_cfg.get("sheet_file", "SETUPS_TRADFI.csv"),
         "DISCORD_WEBHOOK_TRADFI_SETUPS", "board_tradfi", "📈 Stocks & indexes: live setups (2h+)",
         "Stocks & indexes log"),
    ]
    if args.dry_run:
        MARKETS = [(m, f"/tmp/pattern-scanner-dry/{os.path.basename(a)}", f"/tmp/pattern-scanner-dry/{os.path.basename(b)}",
                    c, d, e, f) for m, a, b, c, d, e, f in MARKETS]

    def write_outputs(state, meta):
        """Per market: LOG*.md, SETUPS*.csv and the live setups board in Discord (edited in place every run)."""
        sc = cfg.get("sheet") or {}
        for market, log_file, csv_file, env, key, title, log_title in MARKETS:
            sub = {**state, "patterns": {k: r for k, r in state["patterns"].items()
                                         if r.get("market", "crypto") == market}}
            report.write(log_file, sub, meta, main_tfs, title=log_title)
            rows = sheet.build(sub, meta["now"], sc.get("tfs", main_tfs), sc.get("stop_buffer_pct", 0.3),
                               sc.get("range_plans_max_tf", "3d"))
            sheet.write(csv_file, rows)
            try:
                board.sync(os.environ.get(env), board.render(rows, meta["now"], sc.get("board_messages", 8), title),
                           state, log=log, dry_run=args.dry_run, key=key)
            except Exception as e:  # the board must never stop the scan from saving its state
                log(f"board error: {type(e).__name__} {e}")
            log(f"{market} setups: {len(rows)}")
    discord = Discord({ch: os.environ.get(f"DISCORD_WEBHOOK_{ch.upper()}") for ch in CHANNELS},
                      dry_run=args.dry_run, log=log)
    errors: list[str] = []
    if not args.dry_run and not any(discord.hooks.values()):
        log("no Discord webhook secrets set yet; skipping so the first real run still alerts")
        return 0

    # ---------- exchanges
    hub = Hub(cfg, log=log).probe()
    reach = {v.id: v.reachable for v in hub.venues.values()}
    for v in hub.venues.values():
        log(f"venue {v.label:16s} {'OK  ' + str(len(v.index)) + ' markets' if v.reachable else 'DOWN ' + str(v.error)}")
    if reach != st.get("venues"):
        up = [v.label for v in hub.venues.values() if v.reachable]
        down = [f"{v.label} — {str(v.error)[:60]}" for v in hub.venues.values() if not v.reachable]
        discord.add("log", {"title": "🛰️ Scanner venue status", "color": 0x34495E,
                             "description": "**Reachable**\n" + ("\n".join(up) or "none") +
                                            ("\n\n**Unavailable from this runner**\n" + "\n".join(down) if down else "")})
        st["venues"] = reach
    if not any(reach.values()):
        log("no exchange reachable; aborting")
        discord.flush()
        save_state(st_path, st)
        return 1

    # ---------- watchlist (refreshed daily)
    wl = st.get("watchlist") or {}
    scfg = cfg["screener"]
    if args.coins:
        coins, source = [c.strip().upper() for c in args.coins.split(",")], "manual list"
    else:
        if not wl.get("coins") or wl.get("v") != 2 or now - wl.get("updated", 0) > scfg.get("refresh_hours", 24) * 3600_000:
            coins, source = hub.screen(scfg)
            coins = [c for c in coins if c not in set(scfg.get("exclude", []))]
            coins = list(dict.fromkeys(scfg.get("include", []) + coins))[: scfg.get("max_coins", 200)]
            if coins:
                st["watchlist"] = wl = {"coins": coins, "source": source, "updated": now, "v": 2}
            log(f"watchlist refreshed: {len(coins)} coins from {source}")
        coins, source = wl.get("coins", []), wl.get("source", "?")
    # stocks / indexes / commodities are scanned too, but logged and alerted separately
    tradfi = {c for c in coins if hub.is_tradfi(c)}
    if not cfg.get("tradfi", {}).get("enabled", True):
        coins = [c for c in coins if c not in tradfi]
    for r in st["patterns"].values():
        r["market"] = "tradfi" if hub.is_tradfi(r["coin"]) else "crypto"
    log(f"stocks/indexes in the watchlist: {', '.join(sorted(tradfi)[:40]) or 'none'}")

    # ---------- which timeframes closed since the last run
    tfs = [t.strip() for t in args.tfs.split(",")] if args.tfs else cfg["timeframes"]
    due = [tf for tf in tfs if args.all or st["last_open"].get(tf) != hub.clock.last_closed_open(tf, now)]
    log(f"due timeframes: {due or 'none'}  ({len(coins)} coins)")
    if not due:
        write_outputs(st, dict(now=now, coins=len(coins), source=source, due=[],
                      venues=[(v.label, v.reachable) for v in hub.venues.values()]))
        save_state(st_path, st)
        return 0

    perp_order, spot_order = cfg["scan"]["perp"], cfg["scan"]["spot"]
    order = perp_order + spot_order
    lookback = cfg.get("lookback", {})
    labels = {v.id: v.label for v in hub.venues.values()}
    kinds = {v.id: v.type for v in hub.venues.values()}

    def pick(coin, ids):
        for i in ids:
            v = hub.venues.get(i)
            if v and v.reachable and coin in v.index:
                return v
        return None

    # ---------- scan: one perp + one spot market per coin, one worker thread per exchange
    jobs: dict[str, list] = {}
    for coin in coins:
        for v in filter(None, (pick(coin, perp_order), pick(coin, spot_order))):
            jobs.setdefault(v.exchange, []).append((v, coin))
    results: dict[tuple, dict] = {}  # (coin, tf) -> {venue_id: analyse result}
    incomplete = set()

    def run(exchange_jobs):
        done = 0
        for v, coin in exchange_jobs:
            if time.time() - T0 > budget:
                incomplete.add(v.exchange)
                break
            try:
                charts = hub.charts(v, coin, due, lookback, now)
            except Exception as e:
                log(f"{v.label} {coin}: {type(e).__name__} {str(e)[:120]}")
                errors.append(f"{v.label} {coin}: {type(e).__name__}")
                continue
            for tf, bars in charts.items():
                res = analyse(bars, det_cfg(cfg, tf))
                if res["n"]:
                    results.setdefault((coin, tf), {})[v.id] = res
            done += 1
        log(f"{exchange_jobs[0][0].exchange}: scanned {done}/{len(exchange_jobs)}")

    with ThreadPoolExecutor(max(1, len(jobs))) as pool:
        list(pool.map(run, jobs.values()))

    # ---------- latest close per coin (freshest candle across the scanned timeframes) for SETUPS.csv
    px = st.setdefault("px", {})
    for (coin, tf), per_venue in results.items():
        for vid in order:
            res = per_venue.get(vid)
            if res and res.get("last_close"):
                if res["last_t"] + TF_MS[tf] > px.get(coin, {}).get("t", 0):
                    px[coin] = {"c": res["last_close"], "t": res["last_t"] + TF_MS[tf]}
                break

    # ---------- track setups
    idx: dict[tuple, list] = {}
    for pid, rec in st["patterns"].items():
        idx.setdefault((rec["coin"], rec["tf"], rec["p"]["type"]), []).append(pid)

    def match(coin, tf, p):
        for pid in idx.get((coin, tf, p["type"]), []):
            rec = st["patterns"][pid]
            if abs(rec["p"]["first_t"] - p["first_t"]) <= 2 * TF_MS[tf] and (p["type"] == "rect" or rec["p"]["dir"] == p["dir"]):
                return pid
        return None

    def htf_context(coin):
        ctx_tfs = cfg["alerts"].get("ltf_context_tfs", ["2h", "4h", "12h", "1d"])
        live = [r for r in st["patterns"].values() if r["coin"] == coin and r["tf"] in ctx_tfs and r["status"] in ACTIVE]
        live.sort(key=lambda r: -ORDER.index(r["tf"]))
        return live

    fresh = cfg.get("detection", {}).get("fresh_bars", DEFAULTS["fresh_bars"])
    pending = []  # (rec, cluster, coin, tf)
    cands = []  # (rec, alert, cluster, coin, tf) for every setup that is new or changed this run
    for tf in sorted(due, key=lambda t: -ORDER.index(t)):
        piv = det_cfg(cfg, tf)["pivot"]
        for coin in coins:
            per_venue = results.get((coin, tf))
            if not per_venue:
                continue
            for cl in cluster(per_venue, order, tf, cfg["confluence"]["tolerance"]):
                p = cl["primary"]
                v = hub.venues[cl["primary_venue"]]
                n = per_venue[v.id]["n"]
                S = p["status"]
                pid = match(coin, tf, p)
                alert = None
                if pid:
                    rec = st["patterns"][pid]
                    old = rec["status"]
                    if S == old or old in TERMINAL or (S in ACTIVE and old in ACTIVE and RANK[S] < RANK[old]):
                        if old in ACTIVE and S == old:
                            rec["p"] = p
                        continue
                    rec["status"] = S
                    if S in ("confirmed", "near_target", "target_hit") or (S == "invalidated" and rec.get("alerted") and cfg["alerts"].get("invalidated", False)):
                        alert = S
                else:
                    pid = f"{coin}-{tf}-{p['type']}-{p['dir'] if p['type'] != 'rect' else 'r'}-{p['first_t']}"
                    rec = {"id": pid, "coin": coin, "tf": tf, "status": S, "seen": now, "alerted": [],
                           "market": "tradfi" if coin in tradfi else "crypto"}
                    st["patterns"][pid] = rec
                    idx.setdefault((coin, tf, p["type"]), []).append(pid)
                    if p["ev_i"] < n - 1 - fresh - piv:
                        rec.update(p=p, ev_t=p["ev_t"], venue=v.id, venue_label=v.label, updated=now,
                                   tv=v.tv_symbol(coin) or f"BYBIT:{coin}USDT.P")
                        continue  # old news: track quietly
                    if S in ("confirmed", "near_target"):
                        alert = S
                    elif S == "forming" and p["type"] in cfg["alerts"]["forming_types"] \
                            and tf in cfg["alerts"]["forming_tfs"]:
                        alert = S
                rec.update(p=p, ev_t=p["ev_t"], venue=v.id, venue_label=v.label,
                           tv=v.tv_symbol(coin) or hub.venues[order[0]].tv_symbol(coin) or f"BYBIT:{coin}USDT.P",
                           updated=now)
                cands.append((rec, alert, cl, coin, tf))

    # ---------- stacks + LTF gating, once every setup of this run is in state
    max_steps = cfg["alerts"].get("stack_max_tf_steps", 5)
    for rec, alert, cl, coin, tf in cands:
        stk = []
        if rec["status"] in ACTIVE:
            live = [r for r in st["patterns"].values() if r["coin"] == coin and r["status"] in ACTIVE and "p" in r]
            stk = stacks.find(rec, live, max_steps)
        seen = set(rec.get("stack_seen", []))
        fresh_stk = [txt for _, txt in stk if txt not in seen]
        rec["stacks"] = [txt for _, txt in stk]
        if alert and tf in ltf_tfs and cfg["alerts"].get("ltf_require_htf", True) and not stk:
            ctx = None if cfg["alerts"].get("ltf_only_stacks", True) else htf_context(coin)
            if not ctx:
                alert = None
            else:
                r0 = ctx[0]
                rec["context"] = f"HTF: {r0['p']['name']} {label(r0['tf'])} {r0['status'].replace('_', ' ')}"
        if alert and not stk and rec["p"]["type"] in ("flag", "pennant") and \
                ORDER.index(tf) < ORDER.index(cfg["alerts"].get("flag_min_tf", "4h")):
            alert = None  # small flags matter only as part of a bigger play
        if not alert and fresh_stk:
            alert = "stack"
        if alert:
            rec["stack_seen"] = sorted(seen | set(fresh_stk))
            pending.append((rec, cl, coin, tf))

    # ---------- confluence: check the remaining exchanges only for setups that are about to alert
    need: dict[str, list] = {}
    for rec, cl, coin, tf in pending:
        for v in hub.reachable(cfg["confluence"].get("venues")):
            if coin in v.index and v.id not in (results.get((coin, tf)) or {}):
                need.setdefault(v.exchange, []).append((v, coin, tf))
    need = {k: list(dict.fromkeys(x)) for k, x in need.items()}

    def confirm(items):
        for v, coin, tf in items:
            if time.time() - T0 > budget + 120:
                break
            try:
                bars = hub.charts(v, coin, [tf], lookback, now).get(tf)
            except Exception as e:
                log(f"confluence {v.label} {coin} {tf}: {type(e).__name__}")
                continue
            if bars is not None and len(bars):
                res = analyse(bars, det_cfg(cfg, tf))
                if res["n"]:
                    for q in res["patterns"]:
                        q["_close"] = res["last_close"]
                    results.setdefault((coin, tf), {})[v.id] = res

    if need:
        with ThreadPoolExecutor(len(need)) as pool:
            list(pool.map(confirm, need.values()))

    min_bars = 30
    for rec, cl, coin, tf in pending:
        per_venue = results.get((coin, tf), {})
        with_data = [vid for vid in order if vid in per_venue and per_venue[vid]["n"] >= min_bars]
        members = dict(cl["members"])
        for vid in with_data:
            if vid in members:
                continue
            for q in per_venue[vid]["patterns"]:
                if same_pattern(cl["primary"], q, tf, cfg["confluence"]["tolerance"]):
                    members[vid] = q
                    break
        rec["conf"] = score({"members": members}, with_data, labels, kinds)
        rec["alerted"].append(rec["status"])
        e = pattern_embed({**rec, "status": rec["status"]})
        ch = ("confirmed" if rec.get("stacks") and cfg["alerts"].get("stacks_to_confirmed", True)
              else "momentum" if tf in ltf_tfs else "forming" if rec["status"] == "forming" else "confirmed")
        if coin in tradfi:
            ch = "tradfi"
        discord.add(ch, e)

    # ---------- LTF RSI divergences, only where they matter for a live HTF setup
    for tf in [t for t in due if t in cfg["alerts"]["div_tfs"]]:
        for coin in coins:
            per_venue = results.get((coin, tf))
            if not per_venue:
                continue
            vid = next((x for x in order if x in per_venue), None)
            for d in per_venue[vid]["divs"]:
                key = f"{coin}-{tf}-{d['dir']}-{d['t_b']}"
                if key in st["divs"]:
                    continue
                st["divs"][key] = now
                ctx = None
                for r in htf_context(coin):
                    pd = r["p"]["dir"]
                    if pd == d["dir"] and r["status"] in ("forming", "confirmed"):
                        ctx = f"Entry confluence: {r['p']['name']} {label(r['tf'])} {r['status']}"
                    elif pd not in ("range", d["dir"]) and r["status"] == "near_target":
                        ctx = f"Reversal at target: {r['p']['name']} {label(r['tf'])} near target"
                    if ctx:
                        break
                if ctx:
                    v = hub.venues[vid]
                    discord.add("tradfi" if coin in tradfi else "momentum", div_embed({"div": d, "coin": coin, "tf": tf, "context": ctx,
                                                  "venue_label": v.label, "tv": v.tv_symbol(coin)}))

    # ---------- housekeeping
    if not incomplete:
        for tf in due:
            st["last_open"][tf] = hub.clock.last_closed_open(tf, now)
    else:
        log(f"time budget hit on {incomplete}; timeframes will be rescanned next run")
    keep_ms = cfg.get("retention_days", 7) * 86400_000
    for pid in list(st["patterns"]):
        r = st["patterns"][pid]
        if r["status"] in TERMINAL and now - r.get("updated", now) > (keep_ms if r.get("alerted") else 86400_000):
            del st["patterns"][pid]
    st["divs"] = {k: t for k, t in st["divs"].items() if now - t < 3 * 86400_000}

    n_alerts = sum(len(x) for x in discord.queue.values())
    live = sum(1 for r in st["patterns"].values() if r["status"] in ACTIVE)
    day = time.strftime("%Y-%m-%d", time.gmtime(now / 1000))
    if errors or incomplete or st.get("heartbeat_day") != day:
        st["heartbeat_day"] = day
        desc = (f"Scanned {', '.join(label(t) for t in due)} on {len(coins)} coins ({source}).\n"
                f"{n_alerts} alerts · {live} live setups · {time.time() - T0:.0f}s")
        if incomplete:
            desc += "\n⚠️ Ran out of time; those timeframes will be rescanned next run."
        if errors:
            desc += f"\n⚠️ {len(errors)} fetch errors, e.g. " + "; ".join(errors[:5])
        discord.add("log", {"title": "📋 Scanner run" + (" — daily check-in" if not (errors or incomplete) else ""),
                            "description": desc[:4000], "color": 0x34495E})
    discord.flush()
    write_outputs(st, dict(now=now, coins=len(coins), source=source, due=due,
                  venues=[(v.label, v.reachable) for v in hub.venues.values()]))
    save_state(st_path, st)
    log(f"done: {n_alerts} alerts, {live} live setups tracked")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        tb = traceback.format_exc()
        print(tb, flush=True)
        hook = os.environ.get("DISCORD_WEBHOOK_LOG")
        if hook:
            Discord({"log": hook}).add("log", {"title": "❌ Scanner crashed", "color": 0xC0392B,
                                               "description": "```" + tb[-1800:] + "```"})
            Discord.flush_all()
        raise
