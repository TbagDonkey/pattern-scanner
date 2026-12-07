"""Group the same pattern found on several exchanges / markets and score how many agree."""
from __future__ import annotations

from .timeframes import TF_MS


def _rel(x, close):
    return x / close if close else 0.0


def same_pattern(a: dict, b: dict, tf: str, tol: float, bars: int = 2) -> bool:
    if a["type"] != b["type"]:
        return False
    win = TF_MS[tf] * bars
    ca, cb = a["_close"], b["_close"]
    if a["type"] == "rect":
        overlap = min(a["last_pivot_t"], b["last_pivot_t"]) >= max(a["first_t"], b["first_t"]) - win
        return (overlap and abs(_rel(a["top"], ca) - _rel(b["top"], cb)) <= tol
                and abs(_rel(a["bottom"], ca) - _rel(b["bottom"], cb)) <= tol)
    if a["dir"] != b["dir"]:
        return False
    return (abs(a["first_t"] - b["first_t"]) <= win and abs(a["last_pivot_t"] - b["last_pivot_t"]) <= win
            and abs(_rel(a["neck"], ca) - _rel(b["neck"], cb)) <= tol)


def cluster(per_venue: dict[str, dict], order: list[str], tf: str, tol: float) -> list[dict]:
    """per_venue: venue_id -> analyse() result. Returns clusters {primary, members{venue: pattern}}."""
    clusters: list[dict] = []
    for vid in sorted(per_venue, key=lambda x: order.index(x) if x in order else 99):
        res = per_venue[vid]
        for p in res["patterns"]:
            p["_close"] = res.get("last_close") or 1.0
            for cl in clusters:
                if vid not in cl["members"] and same_pattern(cl["primary"], p, tf, tol):
                    cl["members"][vid] = p
                    break
            else:
                clusters.append({"primary_venue": vid, "primary": p, "members": {vid: p}})
    return clusters


def score(cl: dict, venues_with_data: list[str], labels: dict[str, str], kinds: dict[str, str]) -> dict:
    hit = [v for v in venues_with_data if v in cl["members"]]
    miss = [v for v in venues_with_data if v not in cl["members"]]
    kinds_hit = {kinds[v] for v in hit}
    kinds_all = {kinds[v] for v in venues_with_data}
    if kinds_all == {"swap", "spot"}:
        bias = "perps + spot aligned" if kinds_hit == {"swap", "spot"} else \
            "perps only (leverage-driven, weaker)" if kinds_hit == {"swap"} else "spot only (perps disagree)"
    else:
        bias = "perps only checked" if kinds_all == {"swap"} else "spot only checked"
    return {
        "n": len(hit), "of": len(venues_with_data), "bias": bias,
        "hit": [{"venue": labels[v], "status": cl["members"][v]["status"]} for v in hit],
        "miss": [labels[v] for v in miss],
    }
