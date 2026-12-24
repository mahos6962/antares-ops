"""Taking attendance: who may mark whom, check-in, and the export."""
import csv
import io
from datetime import date

from flask import Response, abort, flash, jsonify, redirect, request, url_for

from env import SUBTEAMS
from .api import _op, api_error, API_PATHS, EVENT_ID
from .auth import api_auth, current_member, require_role
from .core import app, EXCUSED_BY_PLAN, now, RSVP, STATUSES, today
from .database import db
from .events import api_event, event_json, get_event
from .roles import has_role, LEADERSHIP_ROLES, split_teams


def upsert_attendance(event_id, member_id, status, reason="", comment="", verified_by=None):
    db().execute(
        """INSERT INTO attendance (event_id, member_id, status, reason, comment, verified_by, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (event_id, member_id) DO UPDATE SET
             status = excluded.status,
             reason = CASE WHEN excluded.reason != '' THEN excluded.reason ELSE attendance.reason END,
             comment = CASE WHEN excluded.comment != '' THEN excluded.comment ELSE attendance.comment END,
             verified_by = excluded.verified_by,
             updated_at = excluded.updated_at""",
        (event_id, member_id, status, reason, comment, verified_by, now()))
    db().commit()


def can_mark(me, member, event=None):
    """Whether `me` may set attendance for `member` (at `event`, if given).

    Mentors check themselves in. Captains mark anyone. Subteam leads mark their own
    subteams, but not at leadership meetings (captains take those).
    """
    if has_role(member, "mentor"):
        return False
    if has_role(me, "captain"):
        return True
    if event is not None and event["audience"] == "leadership":
        return False
    return has_role(me, "lead") and bool(set(split_teams(member["subteam"])) & set(split_teams(me["subteam"])))


def allowed_marks(member_row):
    """The marks that can be picked for a roster row: an unexcused mark is off the table
    when the member already said they'd be late / not coming."""
    blocked = EXCUSED_BY_PLAN.get(member_row["rsvp"])
    return [s for s in STATUSES if s != blocked]


def mark_attendance(me, event, rows, marks):
    """Save {member_id: status} for roster `rows`. Returns (saved count, errors)."""
    by_id = {r["id"]: r for r in rows}
    saved, errors = 0, []
    for member_id, status in marks.items():
        r = by_id.get(member_id)
        if r is None or not can_mark(me, r, event):
            errors.append(f"You can't mark member {member_id} for this event.")
        elif status not in STATUSES:
            errors.append(f"status must be one of: {', '.join(STATUSES)}")
        elif status not in allowed_marks(r):
            errors.append(f"{r['name']} told the app they'd be {RSVP[r['rsvp']].lower()}, so that counts as excused.")
        elif status != r["status"]:
            upsert_attendance(event["id"], member_id, status, verified_by=me["id"])
            saved += 1
    return saved, errors


def attendance_scope(me):
    """captain: every event, the whole team. lead: their subteams at non-leadership events."""
    if has_role(me, "captain"):
        return "captain"
    if has_role(me, "lead"):
        return "lead"
    return None


def attendance_events(me, day):
    """The events on `day` that `me` takes attendance for."""
    scope = attendance_scope(me)
    rows = db().execute("SELECT * FROM events WHERE date(starts_at) = ? ORDER BY starts_at",
                        (day.isoformat(),)).fetchall()
    if scope == "captain":
        return list(rows)
    if scope == "lead":
        return [e for e in rows if e["audience"] != "leadership"]
    return []


def attendance_roster(me, event):
    """Who `me` marks at `event`: everyone expected (minus mentors) for captains, their subteams for leads."""
    rows = event_roster(event["id"], event)
    if attendance_scope(me) == "captain":
        return [r for r in rows if not has_role(r, "mentor")]
    mine = set(split_teams(me["subteam"]))
    return [r for r in rows if mine & set(split_teams(r["subteam"])) and can_mark(me, r, event)]


def roster_groups(rows):
    """Split a roster into [(subteam, rows)] by each person's first subteam, in team order."""
    order = {t: i for i, t in enumerate(SUBTEAMS)}
    groups = {}
    for r in rows:
        teams = split_teams(r["subteam"])
        groups.setdefault(teams[0] if teams else "No subteam", []).append(r)
    return sorted(groups.items(), key=lambda g: order.get(g[0], len(order)))


def mark_counts(rows):
    """How many of `rows` have each status, plus how many are still unmarked."""
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in STATUSES}
    counts["unmarked"] = sum(1 for r in rows if not r["status"])
    return counts


def attendance_forms(me, day):
    """What _take.html needs for each event `me` takes attendance for on `day`."""
    out = []
    for e in attendance_events(me, day):
        rows = attendance_roster(me, e)
        out.append((e, rows, roster_groups(rows), mark_counts(rows)))
    return out


def event_roster(event_id, event):
    """Everyone expected at the event, with their attendance and RSVP."""
    rows = db().execute(
        """SELECT m.*, a.status, a.reason, a.comment, a.updated_at,
                  r.response AS rsvp, r.reason AS rsvp_reason, r.comment AS rsvp_comment,
                  r.arrival AS rsvp_arrival
           FROM members m
           LEFT JOIN attendance a ON a.member_id = m.id AND a.event_id = ?
           LEFT JOIN rsvps r ON r.member_id = m.id AND r.event_id = ?
           ORDER BY m.subteam, m.name""", (event_id, event_id)).fetchall()
    if event["audience"] == "leadership":
        rows = [r for r in rows if has_role(r, *LEADERSHIP_ROLES)]
    return rows


# ---------------------------------------------------------------- pages
@app.post("/attendance/<int:event_id>")
@require_role("captain", "lead")
def attendance_save(event_id):
    me = current_member()
    event = get_event(event_id)
    if event_id not in {e["id"] for e in attendance_events(me, date.fromisoformat(event["starts_at"][:10]))}:
        abort(403)
    rows = attendance_roster(me, event)
    marks = {r["id"]: request.form[f"status_{r['id']}"] for r in rows if request.form.get(f"status_{r['id']}")}
    saved, errors = mark_attendance(me, event, rows, marks)
    for e in errors[:5]:
        flash(e)
    flash(f"Saved attendance for {event['title']} ({saved} changed).")
    if request.form.get("next") == url_for("index"):  # saved from the dashboard panel
        return redirect(url_for("index"))
    return redirect(url_for("attendance", date=event["starts_at"][:10]))


@app.post("/events/<int:event_id>/checkin")
@require_role("mentor")
def checkin(event_id):
    me = current_member()
    get_event(event_id)
    upsert_attendance(event_id, me["id"], "present", verified_by=me["id"])
    flash("Checked in.")
    return redirect(url_for("event_detail", event_id=event_id))


@app.post("/events/<int:event_id>/verify")
@require_role("lead", "captain")
def verify(event_id):
    me = current_member()
    event = get_event(event_id)
    rows = event_roster(event_id, event)
    marks = {r["id"]: request.form[f"status_{r['id']}"] for r in rows if request.form.get(f"status_{r['id']}")}
    saved, errors = mark_attendance(me, event, rows, marks)
    for e in errors[:5]:
        flash(e)
    flash(f"Attendance saved ({saved} changed).")
    return redirect(url_for("event_detail", event_id=event_id))


@app.get("/events/<int:event_id>/export.csv")
@require_role("lead", "mentor", "captain")
def export(event_id):
    event = get_event(event_id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["name", "email", "subteams", "roles", "plan", "arrival", "status", "reason", "comment", "updated_at"])
    for r in event_roster(event_id, event):
        w.writerow([r["name"], r["email"], r["subteam"], r["roles"], RSVP.get(r["rsvp"], "Coming"),
                    r["rsvp_arrival"] or "",
                    r["status"] or "unmarked", r["reason"] or "", r["comment"] or "", r["updated_at"] or ""])
    filename = f"attendance-{event['starts_at'][:10]}-{event_id}.csv"
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


def roster_json(me, event, rows):
    return {**event_json(event), "roster": [
        {"member_id": r["id"], "name": r["name"], "subteams": split_teams(r["subteam"]),
         "plan": r["rsvp"] or "coming", "arrival": r["rsvp_arrival"] or None, "status": r["status"],
         "allowed_statuses": allowed_marks(r)} for r in rows]}


# ---------------------------------------------------------------- API
@app.get("/api/attendance")
@api_auth
def api_attendance():
    me = current_member()
    if not attendance_scope(me):
        return api_error(403, "Only subteam leads and captains take attendance.")
    try:
        day = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        day = today()
    return jsonify({"date": day.isoformat(), "scope": attendance_scope(me),
                    "events": [roster_json(me, e, attendance_roster(me, e)) for e in attendance_events(me, day)]})


@app.put("/api/events/<int:event_id>/attendance")
@api_auth
def api_mark_attendance(event_id):
    me = current_member()
    if not attendance_scope(me):
        return api_error(403, "Only subteam leads and captains take attendance.")
    event = get_event(event_id)
    body = request.get_json(silent=True) or {}
    marks = body.get("marks")
    if not isinstance(marks, list) or not all(isinstance(m, dict) for m in marks):
        return api_error(400, "Send {\"marks\": [{\"member_id\": 1, \"status\": \"present\"}, ...]}")
    try:
        marks = {int(m["member_id"]): str(m["status"]) for m in marks}
    except (KeyError, TypeError, ValueError):
        return api_error(400, "Each mark needs member_id (integer) and status.")
    rows = event_roster(event_id, event)
    saved, errors = mark_attendance(me, event, rows, marks)
    if errors:
        return api_error(400, " ".join(errors) + (f" ({saved} other marks were saved.)" if saved else ""))
    rows = event_roster(event_id, event)
    return jsonify(roster_json(me, event, [r for r in rows if can_mark(me, r, event)]))


    return api_event(event_id)


# How these endpoints are described in /api/openapi.json
API_PATHS.update({
    "/api/attendance": {"get": _op(
        "Subteam leads and captains: the events on a day that they take attendance for, each with its "
        "roster, everyone's plan, current mark and allowed marks. Leads get their subteams at non-"
        "leadership events; captains get every event and the whole team (minus mentors).",
        "getAttendance", [{"name": "date", "in": "query", "schema": {"type": "string", "format": "date"},
                           "description": "YYYY-MM-DD; defaults to today (team time zone)"}])},
    "/api/events/{event_id}/attendance": {"put": _op(
        "Mark attendance. Late / absent are excused; the _unexcused marks are not allowed for someone "
        "whose plan already says late / not_coming (see allowed_statuses).", "markAttendance", [EVENT_ID],
        body={"type": "object", "required": ["marks"], "properties": {"marks": {"type": "array", "items": {
            "type": "object", "required": ["member_id", "status"], "properties": {
                "member_id": {"type": "integer"}, "status": {"type": "string", "enum": STATUSES}}}}}})},
})
