"""FleeceGuard - league trade checker. Run with: streamlit run app.py"""
import copy
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import streamlit as st

import awards as aw
import backtest as bt
import config as C
import data_sources as ds
import engine as eng
import suggest as sg
import theme
import yahoo as yh

st.set_page_config(page_title="FleeceGuard", page_icon="🛡️", layout="wide",
                   initial_sidebar_state="collapsed")
st.markdown(theme.CSS, unsafe_allow_html=True)
HERE = Path(__file__).parent


@st.cache_data(ttl=60)
def read_json(name):
    p = HERE / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


@st.cache_data(ttl=3600, show_spinner="Loading live stats, injuries, and player values...")
def live_data(completed_weeks):
    return ds.load_live(completed_weeks_hint=completed_weeks)


def yahoo_config():
    """The [yahoo] block from Streamlit Secrets, or None if it isn't set up."""
    try:
        cfg = st.secrets.get("yahoo")
    except Exception:          # no secrets at all (e.g. running on a laptop)
        return None
    return dict(cfg) if cfg else None


@st.cache_data(ttl=900, show_spinner="Loading the league from Yahoo...")
def yahoo_league():
    """Live league data, cached 15 minutes. Failures are returned (not raised) so they are
    cached too: a Yahoo outage shouldn't slow down every click."""
    cfg = yahoo_config()
    if not cfg:
        return {"configured": False, "error": None}
    try:
        return {"configured": True, "error": None, **yh.fetch_league(cfg)}
    except yh.YahooError as e:
        return {"configured": True, "error": str(e)}
    except Exception as e:     # unexpected response shape: fall back instead of crashing
        return {"configured": True, "error": f"Unexpected Yahoo response ({type(e).__name__}: {e})"}


# League data: live from Yahoo when it loads and checks out, otherwise the backup JSON files.
file_rosters = read_json("rosters.json")
file_standings = read_json("standings.json")
file_schedule = read_json("schedule.json")
yl = yahoo_league()
yahoo_problems = []
if yl.get("rosters"):
    yahoo_problems = eng.validate_league(yl["rosters"], {t["team"]: t for t in yl["standings"]["teams"]},
                                         yl["schedule"]["weeks"])
use_yahoo = bool(yl.get("rosters")) and not yahoo_problems
if use_yahoo:
    rosters_raw, standings_raw, schedule_raw = yl["rosters"], yl["standings"], yl["schedule"]
    league_source = f"Live from Yahoo, updated {yl['fetched_at']}"
else:
    rosters_raw, standings_raw, schedule_raw = file_rosters, file_standings, file_schedule
    league_source = "Backup files (screenshots)"
    if not (rosters_raw and standings_raw and schedule_raw):
        st.error("Yahoo isn't available and rosters.json, standings.json, or schedule.json "
                 "is missing from the repo.")
        st.stop()

standings = {t["team"]: t for t in standings_raw["teams"]}
schedule = schedule_raw["weeks"]
problems = eng.validate_league(rosters_raw, standings, schedule)
if problems:
    st.error("League files don't line up. Fix these before trusting any verdict:")
    for p in problems:
        st.write("- " + p)
    st.stop()

st.markdown(theme.header_html(C.LEAGUE_NAME, C.SEASON), unsafe_allow_html=True)
st.caption("Trade checker: rest-of-season player value + lineup impact + playoff odds. "
           "A reference for the league vote, not a replacement for it.")
st.caption(f"League data: {league_source}")
if yl["configured"] and not use_yahoo:
    st.warning("Couldn't load the league from Yahoo, so rosters and standings come from the "
               "backup files and may be out of date. See the Data check tab.")
with st.expander("What the results mean"):
    st.write(f"- **NO CONCERNS**: the value gap is under {C.FAIR_GAP:.0%}, or too small to "
             "matter. Not grounds for a veto.\n"
             f"- **ONE-SIDED, BUT ALLOWED**: one side likely overpaid ({C.FAIR_GAP:.0%}-"
             f"{C.VETO_GAP:.0%} gap). Still not grounds for a veto.\n"
             f"- **NEEDS A SECOND LOOK**: a very large gap (over {C.VETO_GAP:.0%}). Ask both "
             "managers to explain before voting. Not an automatic veto.\n"
             "- **Trade value** is what a player is worth in a trade for the rest of this "
             "season. It comes from FantasyCalc, which tracks thousands of real trades. "
             "Players are shown by rank, so \"#6 WR in trade value\" means the 6th most "
             "valuable receiver.\n"
             "- **Lineup numbers** show how each team's starting lineup changes. They never "
             "count against a trade, and a trade that fixes a weak spot gets credit for it.\n"
             "- **The gap** weights stars a little extra, because one great player is worth "
             "more than two decent ones. So it can be somewhat larger than the raw value "
             "numbers in the players table suggest.\n"
             f"- **Keepers** ({C.KEEPER_RULE}) are mentioned when a rookie is in the deal, "
             "but they are not scored.")
if dt.date.today() > C.TRADE_DEADLINE:
    st.info(f"The trade deadline ({C.TRADE_DEADLINE:%b %d}) has passed. "
            "Use this to review past trades or plan for next season.")

# ---- settings ---------------------------------------------------------------------------
# Fixed on purpose: thresholds live in config.py so every manager sees the same result.
# (There used to be sliders here; anyone could move them and screenshot a different verdict.)
S = eng.default_settings()

games_played = max(t["w"] + t["l"] + t.get("t", 0) for t in standings.values())
live = live_data(games_played)
table = ds.build_table(rosters_raw, live, S)
repl = eng.replacement_levels(table["fa"]) if live["ppg"] else None   # None = no stats feed
has_market = bool(live["market"])          # True only when FantasyCalc values loaded

# A trade proposed Tuesday-Friday clears the 2-day review before Sunday, so it counts for the
# current NFL week; one proposed Saturday-Monday counts from the following week.
today = dt.datetime.now(ZoneInfo("America/New_York"))
trade_week = None
if live["current_week"]:
    this_week = today.weekday() in C.TRADE_COUNTS_THIS_WEEK_DAYS
    trade_week = live["current_week"] + (0 if this_week else 1)

# Rebuilt every rerun on purpose: it's fast, and caching it once served stale results.
ctx = eng.build_context(copy.deepcopy(table["players"]), repl, standings, schedule, S,
                        has_market, live["current_week"], trade_week)
value_label = {"market": live["market_source"],
               "estimate": "FleeceGuard estimate (FantasyCalc unavailable)"}.get(
                   ctx["value_source"], "none")

if ctx["value_source"] == "estimate":
    st.warning("FantasyCalc player values could not be loaded, so FleeceGuard is using its own "
               "rougher estimate. See the Data check tab.")
elif not live["stats_source"] or not has_market:
    st.warning("Some live data failed to load, so results are less reliable. See the Data check tab.")

tab_trade, tab_ideas, tab_awards, tab_back, tab_teams, tab_data = st.tabs(
    ["Trade analyzer", "Trade ideas", "Awards", "Backtest", "Teams & playoff odds", "Data check"])

SETTINGS_KEY = json.dumps(S, sort_keys=True)


def load_into_analyzer(team, partner, give, get, res):
    """Button callback: fill the Trade analyzer with a suggested trade and its result.
    Runs before the page redraws, which is the only time widget values can be set.
    Widget keys include the team name, so switching teams never leaves stale picks."""
    st.session_state["ta"] = team
    st.session_state[f"tb::{team}"] = partner
    st.session_state[f"send_a::{team}"] = list(give)
    st.session_state[f"send_b::{partner}"] = list(get)
    st.session_state["result"] = ((team, partner, tuple(give), tuple(get), SETTINGS_KEY), res)
    st.session_state["loaded_msg"] = f"{', '.join(give)} for {', '.join(get)}"


def player_rows(players):
    return [{"Player": p["name"], "Pos": p["pos"], "NFL": p["nfl_team"] or "-",
             "Age": p["age"] or "-", "Status": p["avail"], "Rank": p["rank"] or "-",
             "GP": p["gp"], "Season PPG": round(p["season_ppg"], 1),
             "Model PPG": round(p["ppg"], 1),
             "Value rank": p.get("value_rank") or "-",
             "Value (0-10,000)": "-" if p["market"] is None else f"{p['market']:,.0f}",
             "Rookie": "Yes" if p.get("rookie") else ""} for p in players]


# ---- Trade analyzer ---------------------------------------------------------------------
with tab_trade:
    teams = list(rosters_raw)
    c1, c2 = st.columns(2)
    if st.session_state.get("loaded_msg"):
        st.info(f"Loaded from Trade ideas: {st.session_state.pop('loaded_msg')}")
    # Keys let the Trade ideas tab fill these in. Only pass a default when the key has no
    # value yet; passing both makes Streamlit show a warning.
    first = lambda k: {} if k in st.session_state else {"index": 0}  # noqa: E731
    ta = c1.selectbox("Proposing team", teams, key="ta", **first("ta"))
    tb_key = f"tb::{ta}"
    tb = c2.selectbox("Receiving team", [t for t in teams if t != ta], key=tb_key, **first(tb_key))
    names = lambda t: [p["name"] for p in ctx["rosters"][t]]  # noqa: E731
    s1, s2 = st.columns(2)
    send_a = s1.multiselect(f"{ta} sends", names(ta), key=f"send_a::{ta}")
    send_b = s2.multiselect(f"{tb} sends", names(tb), key=f"send_b::{tb}")
    key = (ta, tb, tuple(send_a), tuple(send_b), SETTINGS_KEY)

    if st.button("Run analysis", type="primary"):
        if not send_a or not send_b:
            st.warning("Pick at least one player on each side.")
        else:
            st.session_state["result"] = (key, eng.evaluate_trade(ctx, ta, send_a, tb, send_b))

    # Kept in session state so the result survives reruns (e.g. clicking the WhatsApp box);
    # dropped automatically if the selected trade or settings change.
    saved = st.session_state.get("result")
    if saved and saved[0] == key:
        res = saved[1]
        # Green / blue / orange. Nothing is red: no result is an accusation.
        box = {0: st.success, 1: st.info, 2: st.warning, None: st.info}[res["level"]]
        box(f"**{res['headline']}**\n\n{res['guidance']}")
        # One row per question, in plain words
        if res["summary"]:
            st.markdown("| | |\n|---|---|\n" +
                        "\n".join(f"| **{k}** | {v} |" for k, v in res["summary"]))
        for line in res["details"]:
            st.write("- " + line)
        st.subheader("This season, after the trade")
        m1, m2 = st.columns(2)
        for col, k in ((m1, "a"), (m2, "b")):
            s = res["sides"][k]
            col.metric(f"{s['team']} starting lineup ({s['tier']})",
                       f"{s['lineup_post']:.1f} pts/week", f"{s['lineup_delta']:+.1f}")
            col.metric(f"{s['team']} playoff odds", f"{s['playoff_post']:.0%}",
                       f"{s['playoff_delta']*100:+.1f} pts")
        st.subheader("Players in the deal")
        st.dataframe(player_rows(res["sides"]["a"]["sends"] + res["sides"]["b"]["sends"]))
        st.text_area("Copy for WhatsApp", eng.whatsapp_text(res), height=200)

# ---- Trade ideas ------------------------------------------------------------------------
with tab_ideas:
    st.write("Pick your team to see its strengths and weak spots, and up to 3 trade ideas "
             "that improve your starting lineup.")
    me = st.selectbox("Your team", list(rosters_raw), key="ideas_team")
    if st.button("Find trade ideas", type="primary"):
        with st.spinner("Checking every possible swap..."):
            st.session_state["ideas"] = ((me, SETTINGS_KEY), sg.find_trade_ideas(ctx, me))

    saved = st.session_state.get("ideas")
    if saved and saved[0] == (me, SETTINGS_KEY):
        out = saved[1]
        # Roster snapshot: each starting spot compared with the same spot on every team
        spot = lambda slot, mine, avg: (f"{sg.slot_label(slot).capitalize()}: {mine:.1f} points a week "  # noqa: E731
                                        f"(league average {avg:.1f})")
        c_weak, c_strong = st.columns(2)
        with c_weak:
            st.markdown("**Weak spots**")
            st.markdown("\n".join(f"- {spot(*w)}" for w in out["weak"]) if out["weak"]
                        else "- None. Every starting spot is at or above the league average.")
        with c_strong:
            st.markdown("**Strengths**")
            st.markdown("\n".join(f"- {spot(*g)}" for g in out["strong"]) if out["strong"]
                        else "- No starting spot stands out above the league average.")
        if out["bait"]:
            chips = "; ".join(f"{name} ({pos}, would start for {k} "
                              f"{'team' if k == 1 else 'teams'})" for name, pos, k in out["bait"])
            st.markdown(f"**Best trading chips on your bench:** {chips}.")
        if out["note"]:
            st.info(out["note"])
        for i, idea in enumerate(out["ideas"], start=1):
            with st.container(border=True):
                st.markdown(f"**Idea {i}: trade with {idea['partner']}**")
                st.markdown(f"- **You give:** {', '.join(idea['give'])}\n"
                            f"- **You get:** {', '.join(idea['get'])}")
                st.write(idea["why"])
                st.caption(f"FleeceGuard: {idea['result']['headline']}")
                st.button("Analyze this trade", key=f"idea_{i}",
                          on_click=load_into_analyzer,
                          args=(me, idea["partner"], idea["give"], idea["get"], idea["result"]))
        if out["ideas"]:
            st.caption("Clicking Analyze fills in the Trade analyzer tab. Open it for the full "
                       "breakdown and the WhatsApp text. Ideas assume today's rosters, so they "
                       "can't account for what another manager is willing to give up.")

# ---- Backtest ----------------------------------------------------------------------------
with tab_back:
    st.write("Your past trades, judged on **player value only** with today's rest-of-season "
             "values (hindsight, and no roster context). Compare the bot to the league's vote.")
    if not has_market:
        st.warning("No player values loaded, so the backtest can't run. See the Data check tab.")
    else:
        rows, warns = bt.run_backtest(live, S)
        # Yahoo's history doesn't say who proposed a past trade, so these are just numbered
        st.dataframe([{"#": r["id"], "Date": r["date"], "Team 1": r["team_a"],
                       "Team 1 gets": r["a_gets"], "Team 2": r["team_b"],
                       "Team 2 gets": r["b_gets"], "League": r["league"],
                       "Bot": r["bot"], "Gap": "-" if r["gap"] is None else f"{r['gap']:.0%}",
                       "Bot says ahead": r["winner"] or "-"} for r in rows])
        for w in warns:
            st.caption("⚠️ " + w)

# ---- Teams ----------------------------------------------------------------------------------
with tab_teams:
    order = sorted(rosters_raw, key=lambda t: -ctx["probs"][t])
    st.dataframe([{"Team": t, "Record": f"{standings[t]['w']}-{standings[t]['l']}",
                   "PF": standings[t]["pf"], "Lineup PPG (model)": round(ctx["lineups"][t], 1),
                   "Playoff odds": f"{ctx['probs'][t]:.0%}", "Tier": eng.tier(ctx["probs"][t])}
                  for t in order])
    st.caption(f"{ctx['weeks_left']} regular-season weeks simulated. Weekly score volatility "
               "and K/DEF scoring are assumptions, so treat odds as a guide.")
    pick = st.selectbox("View roster", list(rosters_raw))
    st.dataframe(player_rows(sorted(ctx["rosters"][pick], key=lambda p: -p["ppg"])))

# ---- Awards --------------------------------------------------------------------------------
@st.cache_data(ttl=6 * 3600, show_spinner="Tallying the season (this takes a little while)...")
def season_awards(played_weeks):
    """Reads every team's lineup for every finished week, so it's cached for 6 hours."""
    try:
        return {"error": None, **aw.build_awards(yh.fetch_season(yahoo_config(), played_weeks))}
    except yh.YahooError as e:
        return {"error": str(e)}
    except Exception as e:     # unexpected response shape: show it instead of crashing
        return {"error": f"Unexpected Yahoo response ({type(e).__name__}: {e})"}


def pickup_card(title, rows):
    st.markdown(f"#### {title}")
    for i, r in enumerate(rows):
        if i == 0:
            st.markdown(f"**{r['player']}** ({r['pos']}), picked up by "
                        f"**{r['team']}** {r['how']}  \n{r['pts']} points as a starter.  \n"
                        f"*{r['comment']}*")
        else:
            st.caption(f"#{i + 1}: {r['player']} ({r['team']}), {r['pts']} points")
    if not rows:
        st.write("No pickups have started a game yet.")


def drop_card(title, rows):
    st.markdown(f"#### {title}")
    for i, r in enumerate(rows):
        if i == 0:
            st.markdown(f"**{r['team']}** dropped **{r['player']}** ({r['pos']}).  \n"
                        f"He's scored {r['pts']} points as a starter since.  \n"
                        f"*{r['comment']}*")
        else:
            st.caption(f"#{i + 1}: {r['team']} dropped {r['player']}, {r['pts']} points since")
    if not rows:
        st.write("No dropped player has hurt anyone yet.")


with tab_awards:
    if not use_yahoo:
        st.info("Awards need the live Yahoo connection, which isn't working right now. "
                "See the Data check tab.")
    else:
        st.write("The best pickup, the most lopsided trade, and the drop someone regrets. "
                 "A player only counts in weeks he was in the starting lineup after the move.")
        if st.button("Show season awards", type="primary") or st.session_state.get("awards_on"):
            st.session_state["awards_on"] = True
            a = season_awards(games_played)
            if a["error"]:
                st.error(f"Couldn't build the awards: {a['error']}")
            else:
                c1, c2, c3 = st.columns(3)
                with c1, st.container(border=True):
                    pickup_card("🏆 Pickup of the Season", a["pickups"])
                with c2, st.container(border=True):
                    st.markdown("#### 🤝 Trade of the Season")
                    for i, r in enumerate(a["trades"]):
                        if i == 0:
                            st.markdown(f"**{r['winner']}** won the trade with **{r['loser']}**.  \n"
                                        f"Got {', '.join(r['winner_got'])}: {r['winner_pts']} points.  \n"
                                        f"Gave {', '.join(r['loser_got'])}: {r['loser_pts']} points.  \n"
                                        f"*{r['comment']}*")
                        else:
                            st.caption(f"#{i + 1}: {r['winner']} over {r['loser']}, "
                                       f"{r['winner_pts']} to {r['loser_pts']}")
                    if not a["trades"]:
                        st.write("No trades have had a full week to play out yet.")
                with c3, st.container(border=True):
                    drop_card("🗑️ Worst Drop", a["drops"])
                # Second row: the same two awards without QBs, who win most raw-point contests
                d1, d2 = st.columns(2)
                with d1, st.container(border=True):
                    pickup_card("🏆 Pickup of the Season (non-QB)", a["pickups_no_qb"])
                with d2, st.container(border=True):
                    drop_card("🗑️ Worst Drop (non-QB)", a["drops_no_qb"])
                st.text_area("Copy for WhatsApp", aw.whatsapp_text(a), height=170)
                since = f" since {a['since']:%b %d}" if a["since"] else ""
                st.caption(f"Based on {a['moves_counted']} league moves{since} and "
                           f"{a['weeks']} finished weeks. Kickers and defenses aren't included. "
                           "Updates every 6 hours.")

# ---- Data check -----------------------------------------------------------------------------
with tab_data:
    # Live data is cached for an hour; this forces a fresh download (e.g. after injury news)
    if st.button("Refresh live data"):
        st.cache_data.clear()
        st.session_state.pop("result", None)
        st.session_state.pop("ideas", None)
        st.rerun()
    # Where rosters, standings, and the schedule came from
    st.write(f"**League data:** {league_source}")
    if yl.get("error"):
        st.error(f"Yahoo: {yl['error']}")
    elif not yl["configured"]:
        st.caption("Yahoo isn't set up in Streamlit Secrets, so the backup files are used.")
    if yahoo_problems:
        st.error("Yahoo data loaded but didn't line up, so the backup files are used:")
        for p in yahoo_problems:
            st.write("- " + p)
    if yl.get("rosters") and file_rosters:
        diff = yh.roster_diff(yl["rosters"], file_rosters)
        with st.expander(f"Yahoo vs backup files: {len(diff)} teams differ"):
            st.caption("Expected to grow between screenshot updates. The app uses Yahoo "
                       "whenever it loads.")
            if diff:
                st.dataframe(diff)
    st.write(f"**Stats source:** {live['stats_source'] or 'none'} "
             f"({live['weeks_loaded']} of {live['last_week']} weeks) | "
             f"**Player values:** {value_label} | "
             f"**NFL week:** {live['current_week'] or 'unknown'}")
    st.write("**Replacement level (PPG, from real free agents):**",
             {k: round(v, 1) for k, v in ctx["repl"].items()} if repl else "not available (no stats)")
    if table["unmatched"]:
        st.error("Unmatched roster players (no live stats or player value). "
                 "Fix the spelling in rosters.json or add an alias in config.py:")
        st.write(table["unmatched"])
    if table["flagged"]:
        st.warning("Name matches to double-check:")
        st.write(table["flagged"])
    no_value = [(t, p["name"]) for t, ps in ctx["rosters"].items() for p in ps
                if p["pid"] and p["market"] is None and p["ppg"] > ctx["repl"][p["pos"]]]
    if has_market and no_value:
        st.warning("Useful players with no player value in the feed:")
        st.write(no_value)
    if not live["errors"] and not table["unmatched"]:
        st.success("Everything loaded.")
    for e in live["errors"]:
        st.caption("⚠️ " + e)

if (live["market_source"] or "").startswith("FantasyCalc"):
    st.caption("Rest-of-season player values from [FantasyCalc](https://www.fantasycalc.com)")
st.caption("FleeceGuard is an independent league tool. It is not affiliated with Yahoo.")
