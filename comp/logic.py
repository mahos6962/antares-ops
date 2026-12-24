"""Rules shared by the Comp pages and API. Functions that save return (error or None, id)."""
import re
import sqlite3
from datetime import date, datetime, time

from flask import abort

from .host import main as m

TRAVEL = {"daily": "Drive each day", "overnight": "Stay overnight"}
# What happens on a day, and who it's for unless someone picks otherwise.
DAY_TYPES = {"load_in": "Load-in & practice", "match": "Matches"}
AUDIENCE = {"load_in": "leadership", "match": "all"}


# ---------------------------------------------------------------- who can do what
def can_edit(me):
    """Captains, leadership and subteam leads set up competitions and pit shifts."""
    return m.has_role(me, *m.LEADERSHIP_ROLES)


def can_delete(me):
    return m.has_role(me, "captain")


def pit_people():
    """Who can be the pit contact: all of leadership."""
    return [p for p in m.list_people() if m.has_role(p, *m.LEADERSHIP_ROLES)]


# ---------------------------------------------------------------- reading
def _days(comp_id, me):
    """The competition's days in order. `event` is None if it was deleted or isn't for `me`."""
    out = []
    for r in m.db().execute("SELECT * FROM comp_days WHERE competition_id = ?", (comp_id,)).fetchall():
        event = m.db().execute("SELECT * FROM events WHERE id = ?", (r["event_id"],)).fetchone()
        out.append({"id": r["id"], "event_id": r["event_id"], "departs": r["departs"], "missing": event is None,
                    "type": r["type"], "audience": event["audience"] if event else None,
                    "starts": event["starts_at"][11:16] if event else "",
                    "ends": (event["ends_at"] or "")[11:16] if event else "",
                    "date": event["starts_at"][:10] if event else r["day_on"],
                    "starts_at": event["starts_at"] if event else None,
                    "event": event if event and m.can_see(me, event) else None})
    return sorted(out, key=lambda d: (d["starts_at"] or d["date"], d["id"]))


def _load(row, me):
    c = dict(row)
    c["days"] = _days(c["id"], me)
    dates = [d["date"] for d in c["days"]]
    c["first"], c["last"] = (min(dates), max(dates)) if dates else (None, None)
    now = m.today().isoformat()
    c["status"] = "past" if not dates or c["last"] < now else "upcoming" if c["first"] > now else "now"
    return c


def list_competitions(me):
    """Every competition, soonest first."""
    rows = m.db().execute("SELECT * FROM comp_competitions").fetchall()
    return sorted((_load(r, me) for r in rows), key=lambda c: (c["first"] or "", c["id"]))


def get_competition(me, comp_id):
    row = m.db().execute("SELECT * FROM comp_competitions WHERE id = ?", (comp_id,)).fetchone()
    if row is None:
        abort(404)
    return _load(row, me)


def current_competition(comps):
    """The one happening now, or else the next one, or else the most recent."""
    for status in ("now", "upcoming"):
        found = next((c for c in comps if c["status"] == status), None)
        if found:
            return found
    return comps[-1] if comps else None


def coming(comp):
    """{member id: whether they're coming to at least one of the days they're expected at}. For someone who sees every day."""
    events = [d["event"] for d in comp["days"] if d["event"]]
    away = {(e["id"], r[0]) for e in events for r in m.db().execute(
        "SELECT member_id FROM rsvps WHERE event_id = ? AND response = 'not_coming'", (e["id"],))}
    return {p["id"]: any((e["id"], p["id"]) not in away for e in events if m.can_see(p, e)) for p in m.list_people()}


# ---------------------------------------------------------------- saving a competition
def _text(data, key, limit):
    return str(data.get(key) or "").strip()[:limit]


def _datetime(value):
    """'' / None -> None; otherwise YYYY-MM-DDTHH:MM. Raises ValueError if it isn't a local date and time."""
    value = str(value or "").strip()
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo or len(value) < 16:
        raise ValueError(value)
    return parsed.isoformat(timespec="minutes")


def _clock(value):
    value = str(value or "").strip()
    return time.fromisoformat(value).strftime("%H:%M") if value else ""


def save_competition(me, data, comp=None):
    try:
        return _save_competition(me, data, comp)
    except sqlite3.IntegrityError:  # someone else used the same key in the same moment
        return "Another competition just used that Blue Alliance key.", None


def _save_competition(me, data, comp):
    """Create a competition, or update `comp`. data: name, venue, address, tba_event_key, travel,
    leave_at, return_at, notes and days ([{event_id, type, audience, date, starts, ends, departs}]).

    Each day is an event on the dashboard, made and kept up to date here. Days without an event_id are new;
    days of `comp` that are left out are removed along with their event."""
    if not can_edit(me):
        return "Only captains and leadership can edit competitions.", None
    travel = data.get("travel") or "daily"
    if travel not in TRAVEL:
        return f"travel must be one of: {', '.join(TRAVEL)}", None
    key = _text(data, "tba_event_key", 40).lower() or None
    if key and not re.fullmatch(r"\d{4}[a-z][a-z0-9]*", key):
        return "The Blue Alliance key looks like 2027casj: the year, then letters and numbers.", None
    if key and m.db().execute("SELECT 1 FROM comp_competitions WHERE tba_event_key = ? AND id != ?",
                              (key, comp["id"] if comp else 0)).fetchone():
        return "Another competition already uses that Blue Alliance key.", None
    try:
        leave, back = (_datetime(data.get("leave_at")), _datetime(data.get("return_at"))) \
            if travel == "overnight" else (None, None)
    except ValueError:
        return "Leaving home and heading home each need a date and a time.", None
    if leave and back and back <= leave:
        return "Heading home has to be after leaving.", None

    name = _text(data, "name", 120)
    if not name:
        return "Give the competition a name.", None
    days, error = _read_days(data.get("days"), comp)
    if error:
        return error, None
    if comp is None and any(c["name"].lower() == name.lower() and c["first"] == days[0]["date"]
                            for c in list_competitions(me)):
        return "That competition is already here.", None  # e.g. Save was tapped twice
    kept = {d["event_id"] for d in days}
    dropped = [d for d in comp["days"] if d["event_id"] and d["event_id"] not in kept] if comp else []
    for d in dropped:
        if attendance_taken(d["event_id"]):
            return f"Attendance was already taken on {day_label(d['date'])}, so that day can't be removed.", None
        if m.db().execute("SELECT 1 FROM comp_trips WHERE day_id = ?", (d["id"],)).fetchone():
            return f"There's a carpool trip for {day_label(d['date'])}. Delete the trip first, then remove the day.", None

    fields = {"name": name, "venue": _text(data, "venue", 200),
              "address": _text(data, "address", 300), "tba_event_key": key, "travel": travel,
              "leave_at": leave, "return_at": back, "notes": _text(data, "notes", 5000),
              "updated_by": me["id"], "updated_at": m.now()}
    conn, new_events = m.db(), []
    with conn:  # all or nothing
        if comp:
            conn.execute(f"UPDATE comp_competitions SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?",
                         (*fields.values(), comp["id"]))
            comp_id = comp["id"]
        else:
            fields.update(created_by=me["id"], created_at=m.now())
            comp_id = conn.execute(f"INSERT INTO comp_competitions ({', '.join(fields)}) "
                                   f"VALUES ({', '.join('?' * len(fields))})", tuple(fields.values())).lastrowid
        for d in dropped:
            conn.execute("DELETE FROM events WHERE id = ?", (d["event_id"],))
        # Also clears days whose event was deleted on the dashboard.
        # Ones with a carpool trip stay, so a captain can move the trip to another day.
        conn.execute("DELETE FROM comp_days WHERE competition_id = ? AND event_id IS NULL "
                     "AND id NOT IN (SELECT day_id FROM comp_trips)", (comp_id,))
        for d in days:
            event = {"title": f"{name}: {DAY_TYPES['load_in'].lower()}" if d["type"] == "load_in" else name,
                     "audience": d["audience"], "starts_at": f"{d['date']}T{d['starts']}",
                     "ends_at": f"{d['date']}T{d['ends']}" if d["ends"] else None,
                     "location": fields["venue"], "description": _summary(d, travel)}
            if d["event_id"]:  # the same event, so everyone's plans and attendance stay
                conn.execute(f"UPDATE events SET {', '.join(k + ' = ?' for k in event)} WHERE id = ?",
                             (*event.values(), d["event_id"]))
                conn.execute("UPDATE comp_days SET departs = ?, day_on = ?, type = ? WHERE event_id = ?",
                             (d["departs"], d["date"], d["type"], d["event_id"]))
            else:
                event.update(kind="competition")
                event_id = conn.execute(f"INSERT INTO events ({', '.join(event)}) VALUES "
                                        f"({', '.join('?' * len(event))})", tuple(event.values())).lastrowid
                conn.execute("INSERT INTO comp_days (competition_id, event_id, day_on, departs, type) VALUES (?, ?, ?, ?, ?)",
                             (comp_id, event_id, d["date"], d["departs"], d["type"]))
                new_events.append(event_id)
    if new_events:
        m.apply_excuses_to_events(new_events)  # as for any new event
    return None, comp_id


def _summary(day, travel):
    """The event's short description. The full details stay on the Comp page."""
    leave = f"Leave {'the hotel ' if travel == 'overnight' else ''}at {m.fmt_clock(day['departs'])}. " if day["departs"] else ""
    return leave + "Full details are on the Comp page."


def _read_days(raw, comp):
    """Check the days sent in. Returns ([{event_id or None, type, audience, date, starts, ends, departs}] in date order, error)."""
    if not isinstance(raw, list) or not all(isinstance(d, dict) for d in raw):
        return None, "days must be a list of {date, starts, ends, departs}."
    mine = {d["event_id"] for d in comp["days"] if d["event_id"]} if comp else set()
    days = []
    for d in raw:
        event_id = m.to_int(d.get("event_id"))
        if d.get("event_id") and event_id not in mine:
            return None, "One of those days isn't part of this competition any more. Reload the page and try again."
        kind = d.get("type") or "match"
        if kind not in DAY_TYPES:
            return None, f"Each day's type must be one of: {', '.join(DAY_TYPES)}."
        audience = d.get("audience") or AUDIENCE[kind]
        if audience not in m.AUDIENCES:
            return None, f"Who each day is for must be one of: {', '.join(m.AUDIENCES)}."
        try:
            day = {"event_id": event_id, "type": kind, "audience": audience, "date": date.fromisoformat(str(d.get("date") or "").strip()).isoformat(),
                   "starts": _clock(d.get("starts")), "ends": _clock(d.get("ends")), "departs": _clock(d.get("departs"))}
        except ValueError:
            return None, "Each day needs a date, and times must be HH:MM."
        if not day["starts"]:
            return None, "Each day needs a start time."
        if day["ends"] and day["ends"] <= day["starts"]:
            return None, f"{day_label(day['date'])} has to end after it starts."
        days.append(day)
    if not days:
        return None, "Add at least one day."
    if len({d["date"] for d in days}) < len(days):
        return None, "Two of the days have the same date."
    if sum(d["type"] == "load_in" for d in days) > 1:
        return None, "A competition has only one load-in day."
    return sorted(days, key=lambda d: d["date"]), None


def attendance_taken(event_id):
    """Whether a lead or captain has marked anyone (someone saying they can't come doesn't count)."""
    return m.db().execute("SELECT 1 FROM attendance WHERE event_id = ? AND verified_by IS NOT NULL",
                          (event_id,)).fetchone() is not None


def edit_id(event_id):
    """The competition an event belongs to, or None."""
    row = m.db().execute("SELECT competition_id FROM comp_days WHERE event_id = ?", (event_id,)).fetchone()
    return row[0] if row else None


def delete_competition(comp):
    """Deletes its events too, along with their plans and attendance, like deleting an event on the dashboard."""
    with m.db() as conn:
        conn.execute("DELETE FROM events WHERE id IN (SELECT event_id FROM comp_days WHERE competition_id = ?)",
                     (comp["id"],))
        conn.execute("DELETE FROM comp_competitions WHERE id = ?", (comp["id"],))


# ---------------------------------------------------------------- pit contact shifts
def shift_dates(comp):
    """The days someone can have a pit shift."""
    return sorted({d["date"] for d in comp["days"]})


def pit_shifts(comp):
    now = m.now()
    rows = [dict(r) for r in m.db().execute(
        """SELECT s.*, p.name, p.subteam FROM comp_pit_shifts s JOIN members p ON p.id = s.member_id
           WHERE s.competition_id = ? ORDER BY s.starts_at, s.ends_at, p.name""", (comp["id"],))]
    for s in rows:
        s["status"] = "past" if s["ends_at"] < now else "upcoming" if s["starts_at"] > now else "now"
    return rows


def add_pit_shift(me, comp, member_id, starts_at, ends_at):
    if not can_edit(me):
        return "Only captains and leadership can edit pit shifts.", None
    if member_id not in {p["id"] for p in pit_people()}:
        return "Pick someone in leadership.", None
    try:
        start, end = _datetime(starts_at), _datetime(ends_at)
    except ValueError:
        start = end = None
    if not start or not end:
        return "A shift needs a day, a start time and an end time.", None
    if end <= start:
        return "The shift has to end after it starts.", None
    if start[:10] != end[:10] or start[:10] not in shift_dates(comp):
        return "Pick a day of this competition.", None
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")  # so a double tap can't add the same shift twice
        if conn.execute("SELECT 1 FROM comp_pit_shifts WHERE competition_id = ? AND member_id = ? "
                        "AND starts_at < ? AND ends_at > ?", (comp["id"], member_id, end, start)).fetchone():
            return "They already have a pit shift then.", None
        cur = conn.execute("INSERT INTO comp_pit_shifts (competition_id, member_id, starts_at, ends_at, created_by, "
                           "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                           (comp["id"], member_id, start, end, me["id"], m.now()))
    return None, cur.lastrowid


def get_pit_shift(shift_id):
    row = m.db().execute("SELECT * FROM comp_pit_shifts WHERE id = ?", (shift_id,)).fetchone()
    if row is None:
        abort(404)
    return row


def delete_pit_shift(shift):
    m.db().execute("DELETE FROM comp_pit_shifts WHERE id = ?", (shift["id"],))
    m.db().commit()


# ---------------------------------------------------------------- display
def day_label(iso):
    d = date.fromisoformat(iso)
    return f"{d:%a, %b} {d.day}"


def dates_label(c):
    """'Fri, Mar 5' or 'Fri, Mar 5 – Sun, Mar 7'"""
    if not c["first"]:
        return "No dates"
    return day_label(c["first"]) if c["first"] == c["last"] else f"{day_label(c['first'])} – {day_label(c['last'])}"
