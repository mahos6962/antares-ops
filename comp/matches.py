"""Matches and teams at a competition, shared by the pages and the API.

A row holds The Blue Alliance's data in its own columns, and what people typed in `typed`. Typed values win, and updates never
touch them. A match or team is only typed in when The Blue Alliance doesn't have it (its event_key isn't this competition's).
"""
import json
import re

from flask import abort

from . import logic
from .host import main as m

US = "6962"
LEVELS = {"pm": "Practice", "qm": "Qual", "ef": "Eighthfinal", "qf": "Quarterfinal", "sf": "Playoff", "f": "Final"}
TYPED_LEVELS = {"qm": "Qualification", "pm": "Practice", "sf": "Playoff", "f": "Final"}  # what people can add
ORDER = list(LEVELS)
SHOW = {"all": "All", "ours": "Ours", "upcoming": "Upcoming", "played": "Played"}
FIELDS = ("red", "blue", "scheduled_at", "red_score", "blue_score")
ONLY_EDITORS = "Only captains and leadership can change matches and teams."
ONLY_CAPTAINS = "Only captains can delete matches and teams."
TEAM = re.compile(r"[1-9]\d{0,4}[A-Z]?")


def can_edit(me):
    return logic.can_edit(me)


def team_key(value):
    """'frc6962b' -> '6962B', or None if it isn't a team number."""
    value = str(value).strip().upper().removeprefix("FRC")
    return value if TEAM.fullmatch(value) else None


def _team_order(team):
    return int(re.match(r"\d+", team)[0]), team


def title(level, set_number, number, year="2027"):
    if level in ("ef", "qf") or level == "sf" and year < "2023":  # before playoffs were double elimination
        return f"{'Semifinal' if level == 'sf' else LEVELS[level]} {set_number} match {number}"
    if level == "sf":
        return f"Playoff {set_number}" + (f" replay {number - 1}" if number > 1 else "")
    return f"{LEVELS[level]} {number}"


# ---------------------------------------------------------------- matches
def _match(comp, row):
    """A row as people see it, or None if there's nothing of it left to show."""
    typed = json.loads(row["typed"])
    current = bool(row["event_key"]) and row["event_key"] == comp["tba_event_key"]
    if not current and not row["by_hand"] and not typed:
        return None
    tba = {k: row[k] if current else None for k in (*FIELDS, "predicted_at", "actual_at", "winner")}
    tba["red"], tba["blue"] = ([t for t in (tba[c] or "").split(",") if t] for c in ("red", "blue"))
    x = {**{k: tba[k] for k in FIELDS}, **typed}
    x.update(id=row["id"], competition_id=row["competition_id"], level=row["level"], set_number=row["set_number"], number=row["number"],
             name=title(row["level"], row["set_number"], row["number"], (row["event_key"] or "2027")[:4]),
             on_tba=current, typed=sorted(typed), tba=tba, played=x["red_score"] is not None and x["blue_score"] is not None)
    x["time"] = x["scheduled_at"] if "scheduled_at" in typed else tba["actual_at"] or (tba["predicted_at"] if not x["played"] else None) or x["scheduled_at"]
    x["time_kind"] = "" if "scheduled_at" in typed or tba["actual_at"] or not tba["predicted_at"] or x["played"] else "expected"
    if not x["played"]:
        x["winner"] = ""
    elif current and not {"red_score", "blue_score"} & set(typed):
        x["winner"] = tba["winner"] or "tie"
    else:
        x["winner"] = "red" if x["red_score"] > x["blue_score"] else "blue" if x["blue_score"] > x["red_score"] else "tie"
    x["ours"] = next((c for c in ("red", "blue") if US in x[c]), None)
    x["result"] = side_result(x, x["ours"])
    return x


def side_result(x, color):
    return None if not color or not x["played"] else "tied" if x["winner"] == "tie" else "won" if x["winner"] == color else "lost"


def list_matches(comp, show="all"):
    rows = m.db().execute("SELECT * FROM comp_matches WHERE competition_id = ?", (comp["id"],))
    found = [x for x in (_match(comp, r) for r in rows) if x]
    found.sort(key=lambda x: (ORDER.index(x["level"]), x["set_number"], x["number"]))
    keep = {"ours": lambda x: x["ours"], "upcoming": lambda x: not x["played"], "played": lambda x: x["played"]}.get(show)
    return [x for x in found if keep(x)] if keep else found


def next_match(found):
    """Our first match without a score that comes after every one of ours that has one. Practice doesn't hide a real match."""
    ours = [x for x in found if x["ours"]]
    last = max((i for i, x in enumerate(ours) if x["played"]), default=-1)
    left = ours[last + 1:]
    return next((x for x in left if x["level"] != "pm" or (x["time"] or "") >= m.now()[:16]), None)


def get_match(me, match_id):
    """(match, competition)"""
    row = m.db().execute("SELECT * FROM comp_matches WHERE id = ?", (match_id,)).fetchone() or abort(404)
    comp = logic.get_competition(me, row["competition_id"])
    return _match(comp, row) or abort(404), comp


def _teams(value, color):
    """(error, teams) from '6962, 254 1678' or a list."""
    parts = value if isinstance(value, list) else re.split(r"[\s,]+", str(value or "").strip())
    parts = [p for p in parts if str(p).strip()]
    teams = [team_key(p) for p in parts]
    if None in teams:
        return f"{parts[teams.index(None)]} isn't a team number.", None
    if len(teams) > 4 or len(set(teams)) != len(teams):
        return f"{color.title()} can have up to 4 different teams.", None
    return None, teams


def _values(data):
    """(error, values) for what can be typed about a match. Blank ones are left out."""
    out = {}
    for c in ("red", "blue"):
        error, out[c] = _teams(data.get(c), c)
        if error:
            return error, None
    both = set(out["red"]) & set(out["blue"])
    if both:
        return f"{min(both)} is on both alliances.", None
    try:
        out["scheduled_at"] = logic._datetime(data.get("scheduled_at"))
    except ValueError:
        return "The time has to be a date and time.", None
    for k in ("red_score", "blue_score"):
        blank = data.get(k) in (None, "")
        out[k] = None if blank else m.to_int(data[k])
        if not blank and (out[k] is None or not 0 <= out[k] <= 9999):
            return "Scores have to be whole numbers from 0.", None
    if (out["red_score"] is None) != (out["blue_score"] is None):
        return "Fill in both scores, or neither.", None
    return None, {k: v for k, v in out.items() if v not in (None, [])}


def add_match(me, comp, data):
    """Returns (error, match id)."""
    if not can_edit(me):
        return ONLY_EDITORS, None
    level, number = data.get("level") or "qm", m.to_int(data.get("number"))
    if level not in TYPED_LEVELS:
        return f"level must be one of: {', '.join(TYPED_LEVELS)}", None
    if number is None or not 1 <= number <= 999:
        return "The match number has to be 1 to 999.", None
    error, values = _values(data)
    if error:
        return error, None
    where = (comp["id"], level, number if level == "sf" else 1, 1 if level == "sf" else number)
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT * FROM comp_matches WHERE competition_id = ? AND level = ? AND set_number = ? AND number = ?", where).fetchone()
        if old and _match(comp, old):
            return f"{title(level, *where[2:])} is already on the list. Open it to change it.", None
        conn.execute("""INSERT INTO comp_matches (competition_id, level, set_number, number, typed, by_hand) VALUES (?, ?, ?, ?, ?, 1)
                        ON CONFLICT (competition_id, level, set_number, number) DO UPDATE SET typed = excluded.typed, by_hand = 1""", (*where, json.dumps(values)))
        return None, conn.execute("SELECT id FROM comp_matches WHERE competition_id = ? AND level = ? AND set_number = ? AND number = ?", where).fetchone()[0]


def update_match(me, match, data):
    """Save what's different from The Blue Alliance. Blank goes back to what it says. Returns an error or None."""
    if not can_edit(me):
        return ONLY_EDITORS
    error, values = _values(data)
    if error:
        return error
    typed = {k: v for k, v in values.items() if v != match["tba"][k]}
    if ("red_score" in typed) != ("blue_score" in typed):  # a corrected score is kept as a pair, so an update can't mix two results
        typed.update({k: values[k] for k in ("red_score", "blue_score")})
    with m.db() as conn:
        conn.execute("UPDATE comp_matches SET typed = ? WHERE id = ?", (json.dumps(typed), match["id"]))


def delete_match(me, match):
    if not logic.can_delete(me):
        return ONLY_CAPTAINS
    if match["on_tba"]:
        return "This match is on The Blue Alliance, so it can't be deleted."
    with m.db() as conn:
        conn.execute("DELETE FROM comp_matches WHERE id = ?", (match["id"],))


# ---------------------------------------------------------------- teams
def list_teams(comp, found=None):
    """Every team at the competition by rank, including ones that are only in a match."""
    found = list_matches(comp) if found is None else found
    teams = {}
    for r in m.db().execute("SELECT * FROM comp_teams WHERE competition_id = ?", (comp["id"],)):
        current = bool(r["event_key"]) and r["event_key"] == comp["tba_event_key"]
        if current or r["by_hand"]:
            teams[r["team"]] = {"team": r["team"], "name": r["typed_name"] or (r["name"] if current else ""), "city": r["city"] if current else "",
                                "on_tba": current, "by_hand": bool(r["by_hand"]), "typed_name": r["typed_name"], **{k: r[k] if current else None for k in ("rank", "wins", "losses", "ties")}}
    for t in {t for x in found for t in x["red"] + x["blue"]} - set(teams):
        teams[t] = {"team": t, "name": "", "city": "", "on_tba": False, "by_hand": False, "typed_name": "", "rank": None, "wins": None, "losses": None, "ties": None}
    counts = {t: {"won": 0, "lost": 0, "tied": 0} for t in teams}
    for x in found:
        if x["level"] == "qm" and x["played"]:
            for c in ("red", "blue"):
                for t in x[c]:
                    counts[t][side_result(x, c)] += 1
    for t in teams.values():
        if t["wins"] is None:  # no ranking yet: count the qualification matches we have
            t.update(wins=counts[t["team"]]["won"], losses=counts[t["team"]]["lost"], ties=counts[t["team"]]["tied"])
        t["record"] = f"{t['wins']}-{t['losses']}-{t['ties']}"
    return sorted(teams.values(), key=lambda t: (t["rank"] is None, t["rank"] or 0, _team_order(t["team"])))


def get_team(comp, team):
    """(team, its matches)"""
    found, key = list_matches(comp), team_key(team)
    return next((t for t in list_teams(comp, found) if t["team"] == key), None) or abort(404), [x for x in found if key in x["red"] + x["blue"]]


def save_team(me, comp, team, name):
    """Add a team, or change its name (blank goes back to The Blue Alliance's). Returns (error, team number)."""
    if not can_edit(me):
        return ONLY_EDITORS, None
    key = team_key(team or "")
    if not key:
        return "That isn't a team number.", None
    with m.db() as conn:
        conn.execute("""INSERT INTO comp_teams (competition_id, team, typed_name, by_hand) VALUES (?, ?, ?, 1)
                        ON CONFLICT (competition_id, team) DO UPDATE SET typed_name = excluded.typed_name, by_hand = 1""", (comp["id"], key, str(name or "").strip()[:120]))
    return None, key


def delete_team(me, comp, team):
    if not logic.can_delete(me):
        return ONLY_CAPTAINS
    if team["on_tba"]:
        return "This team is on The Blue Alliance's list, so it can't be deleted."
    if any(team["team"] in x["red"] + x["blue"] for x in list_matches(comp)):
        return "This team is in a match. Take it out of the match first."
    with m.db() as conn:
        conn.execute("DELETE FROM comp_teams WHERE competition_id = ? AND team = ?", (comp["id"], team["team"]))


def overview(comp):
    """For the Comp page: our next match, the last one, and how we're doing."""
    found = list_matches(comp)
    teams = {t["team"]: t for t in list_teams(comp, found)}
    return {"total": len(found), "next": next_match(found), "last": next((x for x in reversed(found) if x["ours"] and x["played"]), None), "us": teams.get(US)}
