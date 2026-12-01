"""Season awards: Pickup of the Season, Trade of the Season, and Worst Drop.

The rule behind every award: a player only counts for a team in the weeks he was in that
team's STARTING lineup after the move. Bench points never won anyone a game.
Kickers and defenses are left out so weekly streaming doesn't crowd the awards.
"""
import datetime as dt
import zlib
from zoneinfo import ZoneInfo

BENCH = {"BN", "IR", "IR+", None}
SKIP_POS = {"K", "DEF"}
TOP_N = 3
ET = ZoneInfo("America/New_York")

# Light teasing only: the joke is always on the move, never the person.
DROP_ROASTS = [
    "{team} let {player} walk. {new} said thank you, {pts} points' worth.",
    "Somewhere, {team} is still looking for Yahoo's undo button.",
    "{player} has put up {pts} points since {team} cut him. The receipt is in the mail.",
    "Bold move by {team}. Bold, and wrong by about {pts} points.",
    "{team}'s trash, {new}'s treasure.",
    "{team} dropped {player} so {new} wouldn't have to work as hard this year.",
]
PICKUP_CHEERS = [
    "Best free money spent all season.",
    "The waiver wire giveth.",
    "{team} was paying attention when nobody else was.",
]
TRADE_LINES = [
    "FleeceGuard's official fleece of the season.",
    "{loser} would like a word with the league office.",
    "{winner} called it. The scoreboard agreed.",
]


def _pick(options, seed, **kw):
    """Same comment every time for the same player, so it doesn't change on every refresh."""
    return options[zlib.crc32(seed.encode()) % len(options)].format(**kw)


def _date(ts):
    return dt.datetime.fromtimestamp(ts, ET).date()


def _weeks_after(week_ends, day):
    """Finished weeks whose games were still to come (or ongoing) when the move happened."""
    return [w for w, end in week_ends.items() if end >= day]


def _started_points(rosters, weeks, team_key, pkey):
    return sum(r[pkey]["pts"] for w in weeks
               if (r := rosters.get(w, {}).get(team_key, {})) and pkey in r
               and r[pkey]["slot"] not in BENCH)


def _points_elsewhere(rosters, weeks, not_team, pkey):
    """Started points for every team except not_team. Returns (total, best team key)."""
    by_team = {}
    for w in weeks:
        for tk, r in rosters.get(w, {}).items():
            if tk != not_team and pkey in r and r[pkey]["slot"] not in BENCH:
                by_team[tk] = by_team.get(tk, 0) + r[pkey]["pts"]
    if not by_team:
        return 0.0, None
    return sum(by_team.values()), max(by_team, key=by_team.get)


def build_awards(season):
    names, rosters, moves = season["teams"], season["rosters"], season["moves"]
    # Only weeks that have finished count
    week_ends = {w: e for w, e in season["week_ends"].items() if w in rosters}
    nm = lambda k: names.get(k, "Unknown team")  # noqa: E731

    # ---- first add / first drop per (team, player); re-adds don't double count ----
    adds, drops = {}, {}
    trades = []
    for tx in sorted(moves, key=lambda t: t["ts"]):
        if tx["type"] == "trade":
            trades.append(tx)
            continue
        for m in tx["moves"]:
            if m["pos"] in SKIP_POS or not m["pkey"]:
                continue
            if m["type"] == "add" and m["src_type"] in ("freeagents", "waivers"):
                adds.setdefault((m["dst"], m["pkey"]), (tx, m))
            elif m["type"] == "drop" and m["src"]:
                drops.setdefault((m["src"], m["pkey"]), (tx, m))

    # ---- Pickup of the Season ----
    pickups = []
    for (team, pkey), (tx, m) in adds.items():
        pts = _started_points(rosters, _weeks_after(week_ends, _date(tx["ts"])), team, pkey)
        if pts > 0:
            cost = f"for ${tx['faab']}" if tx.get("faab") not in (None, "") else "as a free agent"
            pickups.append({"team": nm(team), "player": m["name"], "pos": m["pos"],
                            "pts": round(pts), "how": cost, "date": _date(tx["ts"])})
    pickups.sort(key=lambda r: -r["pts"])
    pickups_no_qb = [r for r in pickups if r["pos"] != "QB"][:TOP_N]
    pickups = pickups[:TOP_N]
    for r in pickups + pickups_no_qb:
        r["comment"] = _pick(PICKUP_CHEERS, r["player"], team=r["team"])

    # ---- Worst Drop ----
    worst = []
    for (team, pkey), (tx, m) in drops.items():
        pts, best = _points_elsewhere(rosters, _weeks_after(week_ends, _date(tx["ts"])), team, pkey)
        if pts > 0:
            worst.append({"team": nm(team), "player": m["name"], "pos": m["pos"],
                          "pts": round(pts), "new": nm(best), "date": _date(tx["ts"])})
    worst.sort(key=lambda r: -r["pts"])
    worst_no_qb = [r for r in worst if r["pos"] != "QB"][:TOP_N]
    worst = worst[:TOP_N]
    for r in worst + worst_no_qb:
        r["comment"] = _pick(DROP_ROASTS, r["player"] + r["team"], team=r["team"],
                             player=r["player"], new=r["new"], pts=r["pts"])

    # ---- Trade of the Season: biggest gap in starter points each side got back ----
    trade_rows = []
    for tx in trades:
        weeks = _weeks_after(week_ends, _date(tx["ts"]))
        if not weeks:
            continue                       # too new: no finished week since
        got, pts = {}, {}
        for m in tx["moves"]:
            if not m["dst"] or m["pos"] in SKIP_POS:
                continue
            got.setdefault(m["dst"], []).append(m["name"])
            pts[m["dst"]] = pts.get(m["dst"], 0) + _started_points(rosters, weeks, m["dst"], m["pkey"])
        if len(got) != 2:
            continue
        a, b = sorted(got, key=lambda k: -pts.get(k, 0))
        trade_rows.append({"winner": nm(a), "loser": nm(b), "winner_got": got[a],
                           "loser_got": got[b], "winner_pts": round(pts.get(a, 0)),
                           "loser_pts": round(pts.get(b, 0)),
                           "margin": round(pts.get(a, 0) - pts.get(b, 0)),
                           "date": _date(tx["ts"]), "weeks": len(weeks)})
    trade_rows.sort(key=lambda r: -r["margin"])
    for r in trade_rows[:TOP_N]:
        r["comment"] = _pick(TRADE_LINES, r["winner"] + r["loser"], winner=r["winner"],
                             loser=r["loser"])

    # QBs score the most points, so they tend to win on raw totals. The no-QB lists give
    # everyone else a shot; trades are left as they are.
    return {"pickups": pickups, "drops": worst, "trades": trade_rows[:TOP_N],
            "pickups_no_qb": pickups_no_qb, "drops_no_qb": worst_no_qb,
            "moves_counted": len(moves), "weeks": len(week_ends),
            "since": _date(min(t["ts"] for t in moves)) if moves else None}


def whatsapp_text(a):
    """Short version for the group chat: just the winners."""
    lines = ["🏆 FleeceGuard Season Awards"]
    if a["pickups"]:
        p = a["pickups"][0]
        lines.append(f"Pickup of the Season: {p['player']} to {p['team']}, "
                     f"{p['pts']} points as a starter. {p['comment']}")
    if a["trades"]:
        t = a["trades"][0]
        lines.append(f"Trade of the Season: {t['winner']} over {t['loser']} "
                     f"({t['winner_pts']} to {t['loser_pts']} in starter points). {t['comment']}")
    if a["drops"]:
        d = a["drops"][0]
        lines.append(f"Worst Drop: {d['team']} cut {d['player']}. {d['comment']}")
    # Only add the no-QB winners when they're different players from the overall winners
    for label, full, no_qb in (("Pickup of the Season (non-QB)", "pickups", "pickups_no_qb"),
                               ("Worst Drop (non-QB)", "drops", "drops_no_qb")):
        if a[no_qb] and (not a[full] or a[no_qb][0] is not a[full][0]):
            r = a[no_qb][0]
            what = (f"{r['player']} to {r['team']}, {r['pts']} points as a starter"
                    if "Pickup" in label else f"{r['team']} cut {r['player']}")
            lines.append(f"{label}: {what}. {r['comment']}")
    return "\n".join(lines)
