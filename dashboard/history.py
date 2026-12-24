"""Attendance history: every event so far and everyone's mark at each."""
from flask import jsonify, render_template, request

from env import SUBTEAMS
from .api import _op, api_error, API_PATHS
from .attendance import attendance_scope
from .auth import api_auth, current_member, require_role
from .core import app, today
from .database import db
from .events import event_json
from .roles import has_role, LEADERSHIP_ROLES, split_teams, standing
from .roster import member_json

# Short labels for the history grid, as on the team's attendance spreadsheet.
HISTORY_LABELS = {"present": "Present", "late": "Late", "absent": "Excused",
                  "late_unexcused": "Late (unex.)", "absent_unexcused": "Absent"}
# (key, label, marks that count toward it) - percentages are out of the events someone was marked for.
HISTORY_STATS = [("on_time", "On time", {"present"}),
                 ("attended", "Attendance", {"present", "late", "late_unexcused"}),
                 ("with_excused", "w/ Excused", {"present", "late", "late_unexcused", "absent"})]
HISTORY_EVENTS = {"all": "All events", "team": "Team events", "leadership": "Leadership meetings"}


def history_sort_key(m):
    """Grade, then first name (people without a grade go last)."""
    return (m["grade"] is None, m["grade"] or 0, m["name"].split()[0].lower(), m["name"].lower())


def attendance_history(subteam="", which="all"):
    """Every event up to today and everyone's mark at each.

    Returns (events, rows). Each row has the member, `cells` (one per event: a status,
    "" if expected but not marked yet, None if the event wasn't for them) and `stats`.
    """
    events = db().execute("SELECT * FROM events WHERE date(starts_at) <= date(?) ORDER BY starts_at",
                          (today().isoformat(),)).fetchall()
    if which == "team":
        events = [e for e in events if e["audience"] != "leadership"]
    elif which == "leadership":
        events = [e for e in events if e["audience"] == "leadership"]
    people = db().execute("SELECT * FROM members").fetchall()
    if subteam:
        people = [m for m in people if subteam in split_teams(m["subteam"])]
    people.sort(key=history_sort_key)
    marks = {(r["event_id"], r["member_id"]): r["status"]
             for r in db().execute("SELECT event_id, member_id, status FROM attendance")}
    rows = []
    for m in people:
        leader = has_role(m, *LEADERSHIP_ROLES)
        cells = [marks.get((e["id"], m["id"]), "") if e["audience"] != "leadership" or leader else None
                 for e in events]
        marked = [c for c in cells if c]
        stats = {}
        for key, _label, counts in HISTORY_STATS:
            n = sum(1 for c in marked if c in counts)
            stats[key] = {"count": n, "percent": round(100 * n / len(marked), 1) if marked else None}
        rows.append({"member": m, "cells": cells, "marked": len(marked), "stats": stats})
    return events, rows


# ---------------------------------------------------------------- pages
@app.get("/attendance/history")
@require_role("captain", "lead")
def attendance_history_page():
    """The whole team's attendance at every event so far, like the team spreadsheet."""
    return render_template("history.html", active="history", **history_context(*history_args()))


def history_args():
    subteam = request.args.get("subteam", "")
    subteam = subteam if subteam in SUBTEAMS else ""
    which = request.args.get("events", "all")
    which = which if which in HISTORY_EVENTS else "all"
    return (subteam, which, *attendance_history(subteam, which))


def history_context(subteam, which, events, rows):
    return dict(history_events=events, history_rows=rows, subteam=subteam, which=which, subteams=SUBTEAMS,
                event_filters=HISTORY_EVENTS, history_labels=HISTORY_LABELS, history_stats=HISTORY_STATS,
                standing=standing)


# ---------------------------------------------------------------- API
@app.get("/api/attendance/history")
@api_auth
def api_attendance_history():
    if not attendance_scope(current_member()):
        return api_error(403, "Only subteam leads and captains can see team attendance history.")
    subteam = request.args.get("subteam", "")
    if subteam and subteam not in SUBTEAMS:
        return api_error(400, f"subteam must be one of: {', '.join(SUBTEAMS)}")
    which = request.args.get("events", "all")
    if which not in HISTORY_EVENTS:
        return api_error(400, f"events must be one of: {', '.join(HISTORY_EVENTS)}")
    events, rows = attendance_history(subteam, which)
    return jsonify({
        "events": [event_json(e) for e in events],
        "people": [{**member_json(r["member"]),
                    "marks": {str(e["id"]): c for e, c in zip(events, r["cells"]) if c is not None},
                    "events_marked": r["marked"], "stats": r["stats"]} for r in rows]})


# How these endpoints are described in /api/openapi.json
API_PATHS.update({
    "/api/attendance/history": {"get": _op(
        "Subteam leads and captains: every event up to today and each person's mark at it, sorted by "
        "grade then first name. marks maps event id to a status ('' = expected but not marked; events "
        "that weren't for them are left out). stats gives count and percent of marked events for "
        "on_time (present), attended (present or late) and with_excused (also excused absences).",
        "getAttendanceHistory", [
            {"name": "subteam", "in": "query", "schema": {"type": "string", "enum": SUBTEAMS}},
            {"name": "events", "in": "query", "schema": {"type": "string", "enum": list(HISTORY_EVENTS)},
             "description": "all (default), team (no leadership meetings) or leadership"}])},
})
