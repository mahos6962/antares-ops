"""Getting teams, matches and rankings from The Blue Alliance (API v3) into Comp's own tables.

Pages never wait for this: they show what's saved, and start() updates it on a thread. It only writes the columns that hold
The Blue Alliance's data. What people typed is kept apart (see matches.py), and nothing is ever deleted here.
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo

import env
from .host import main as m

BASE = "https://www.thebluealliance.com/api/v3"
log = logging.getLogger("dashboard")
MAX_BYTES = 5_000_000
PARTS = {"teams": "teams/simple", "matches": "matches/simple", "rankings": "rankings"}
AGAIN = 15  # seconds between updates someone asks for
UNREACHABLE = "Couldn't reach The Blue Alliance, so this is the last saved data."
LEVELS = ("pm", "qm", "ef", "qf", "sf", "f")


def configured():
    return bool(env.TBA_API_KEY)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None  # following one could hand our key to another site


def fetch(path, etag=""):
    """Returns (status, etag, data). 304 means it hasn't changed since `etag`. Raises OSError or ValueError if there's no usable answer."""
    headers = {"X-TBA-Auth-Key": env.TBA_API_KEY, "User-Agent": "frc-team-dashboard", "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        with urllib.request.build_opener(_NoRedirect).open(urllib.request.Request(BASE + path, headers=headers), timeout=10) as r:
            raw = r.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("too big")
            return r.status, r.headers.get("ETag") or "", json.loads(raw)
    except urllib.error.HTTPError as e:
        return e.code, etag, None


# ---------------------------------------------------------------- when to update
def state(comp):
    row = m.db().execute("SELECT * FROM comp_tba WHERE competition_id = ? AND event_key = ?", (comp["id"], comp["tba_event_key"])).fetchone()
    s = dict(row) if row else {"tried_at": 0, "done_at": 0, "ok_at": 0, "error": ""}
    s["busy"] = s["tried_at"] > s["done_at"] and time.time() - s["tried_at"] < 60
    return s


def ago(seconds):
    n = int(seconds // 60)
    if n < 1:
        return "just now"
    for size, name in ((1440, "day"), (60, "hour"), (1, "minute")):
        if n >= size:
            return f"{n // size} {name}{'' if n // size == 1 else 's'} ago"


def status(comp):
    """{text, stamp, busy} for the page. `stamp` changes when there's something new to show."""
    if not comp["tba_event_key"]:
        return {"text": "", "stamp": "", "busy": False}
    s = state(comp)
    text = f"Updated {ago(time.time() - s['ok_at'])}." if s["ok_at"] else "Checking The Blue Alliance…" if s["busy"] else "Not updated from The Blue Alliance yet."
    return {"text": f"{text} {s['error']}".strip(), "stamp": f"{s['ok_at']}|{s['error']}", "busy": s["busy"]}


def wait(comp):
    """How old saved data may get, in seconds, before a page that's open updates it."""
    if comp["status"] == "now":
        return 120
    near = comp["first"] and min(abs((date.fromisoformat(comp[k]) - m.today()).days) for k in ("first", "last")) <= 7
    return 900 if near else 21600


def start(comp, ask=False):
    """Update in the background if it's time to (or someone asked). Returns whether an update started."""
    if not configured() or not comp["tba_event_key"]:
        return False
    now, key = int(time.time()), comp["tba_event_key"]
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")  # so of everyone looking at once, one starts it
        row = conn.execute("SELECT * FROM comp_tba WHERE competition_id = ?", (comp["id"],)).fetchone()
        if row is None or row["event_key"] != key:
            conn.execute("INSERT OR REPLACE INTO comp_tba (competition_id, event_key, tried_at) VALUES (?, ?, ?)", (comp["id"], key, now))
        elif 0 <= now - row["tried_at"] < (AGAIN if ask else wait(comp)):
            return False
        else:
            conn.execute("UPDATE comp_tba SET tried_at = ? WHERE competition_id = ?", (now, comp["id"]))
    threading.Thread(target=update, args=(comp["id"], key), daemon=True).start()
    return True


# ---------------------------------------------------------------- updating
def update(comp_id, key):
    """Get all three and save them together. If anything goes wrong, what was saved before stays."""
    conn = m.connect()
    try:
        row = conn.execute("SELECT etags FROM comp_tba WHERE competition_id = ? AND event_key = ?", (comp_id, key)).fetchone()
        etags, got, error = json.loads(row["etags"]) if row else {}, {}, ""
        try:
            for part, path in PARTS.items():
                code, tag, data = fetch(f"/event/{key}/{path}", etags.get(part, ""))
                if code == 200:
                    got[part], etags[part] = _read(part, data), tag
                elif code in (401, 403):
                    error = "The Blue Alliance didn't accept the API key."
                elif code == 404:
                    error = f"The Blue Alliance has no event called {key}."
                elif code != 304:
                    error = UNREACHABLE
                if error:
                    break
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("The Blue Alliance: %s", type(e).__name__)
            error = UNREACHABLE
        now = int(time.time())
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM comp_competitions WHERE id = ? AND tba_event_key = ?", (comp_id, key)).fetchone():
                return  # the competition was deleted, or now uses another event
            if error:
                conn.execute("UPDATE comp_tba SET done_at = ?, error = ? WHERE competition_id = ?", (now, error, comp_id))
                return
            for part, rows in got.items():
                SAVE[part](conn, comp_id, key, rows)
            conn.execute("UPDATE comp_tba SET done_at = ?, ok_at = ?, error = '', etags = ? WHERE competition_id = ?", (now, now, json.dumps(etags), comp_id))
    finally:
        conn.close()


def _team(key):
    return str(key).removeprefix("frc").upper()


def _time(seconds):
    return datetime.fromtimestamp(seconds, ZoneInfo(env.TEAM_TZ)).strftime("%Y-%m-%dT%H:%M") if seconds else None


def _read(part, data):
    """What we keep of an answer. Raises if it isn't shaped like one."""
    if part == "teams":
        return [(_team(t["key"]), str(t["nickname"] or t["name"] or "")[:120], ", ".join(str(t[k]) for k in ("city", "state_prov") if t.get(k))[:120])
                for t in data]
    if part == "rankings":
        out = []
        for r in (data or {}).get("rankings") or []:  # there are none before the first match
            w = r.get("record") or {}
            out.append((_team(r["team_key"]), int(r["rank"]), w.get("wins"), w.get("losses"), w.get("ties")))
        return out
    out = []
    for x in data:
        if x["comp_level"] not in LEVELS:
            raise ValueError("level")
        side = {c: x["alliances"][c] for c in ("red", "blue")}
        score = {c: int(-1 if s["score"] is None else s["score"]) for c, s in side.items()}
        played = min(score.values()) >= 0  # -1 is "not played yet"
        out.append({"key": str(x["key"]), "level": x["comp_level"], "set_number": int(x["set_number"]), "number": int(x["match_number"]),
                    **{c: ",".join(_team(t) for t in s["team_keys"]) for c, s in side.items()},
                    **{c + "_score": n if played else None for c, n in score.items()}, "winner": x["winning_alliance"] or "" if played else "",
                    "scheduled_at": _time(x["time"]), "predicted_at": _time(x["predicted_time"]), "actual_at": _time(x["actual_time"])})
    return out


def _save_teams(conn, comp_id, key, rows):
    conn.execute("UPDATE comp_teams SET event_key = '' WHERE competition_id = ?", (comp_id,))
    conn.executemany("""INSERT INTO comp_teams (competition_id, team, name, city, event_key) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT (competition_id, team) DO UPDATE SET name = excluded.name, city = excluded.city, event_key = excluded.event_key""",
                     [(comp_id, *r, key) for r in rows])


def _save_rankings(conn, comp_id, key, rows):
    conn.execute("UPDATE comp_teams SET rank = NULL, wins = NULL, losses = NULL, ties = NULL WHERE competition_id = ?", (comp_id,))
    conn.executemany("""INSERT INTO comp_teams (competition_id, team, rank, wins, losses, ties, event_key) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (competition_id, team) DO UPDATE SET rank = excluded.rank, wins = excluded.wins, losses = excluded.losses,
                        ties = excluded.ties, event_key = excluded.event_key""", [(comp_id, *r, key) for r in rows])


def _save_matches(conn, comp_id, key, rows):
    # Ones that aren't in the answer any more are hidden, not deleted: other things may point at them.
    conn.execute("UPDATE comp_matches SET event_key = '' WHERE competition_id = ?", (comp_id,))
    for r in rows:
        r = {**r, "event_key": key}
        conn.execute(f"""INSERT INTO comp_matches (competition_id, {', '.join(r)}) VALUES (?, {', '.join('?' * len(r))})
                         ON CONFLICT (competition_id, level, set_number, number) DO UPDATE SET {', '.join(f'{k} = excluded.{k}' for k in r)}""",
                     (comp_id, *r.values()))


SAVE = {"teams": _save_teams, "matches": _save_matches, "rankings": _save_rankings}
