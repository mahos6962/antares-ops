"""Recurring excuses: someone not coming on certain weekdays."""
from datetime import date

from flask import flash, jsonify, redirect, request, url_for

from .api import _op, api_error, API_PATHS
from .auth import api_auth, current_member, require_role
from .core import app, now, REASONS, to_int, today
from .database import db
from .events import can_see
from .roles import has_role, split_teams

# A standing "not coming" for someone on certain weekdays (e.g. every Thursday), set by a
# captain. It's applied as that person's plan on each matching event, existing or added
# later, so it shows up everywhere a plan does and they can still say they're coming after all.
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def excuse_days_label(weekdays):
    days = [DAY_NAMES[int(d)] + "s" for d in split_teams(weekdays)]
    return days[0] if len(days) == 1 else ", ".join(days[:-1]) + " and " + days[-1]


def excuse_note(x):
    note = f"Every {excuse_days_label(x['weekdays'])[:-1]}" if "," not in x["weekdays"] else \
        f"Every {excuse_days_label(x['weekdays'])}"
    return f"{note}: {x['comment']}" if x["comment"] else note


def excuse_events(x, event_ids=None):
    """Events from today (or the excuse's start) on that the excuse covers."""
    days = {int(d) for d in split_teams(x["weekdays"])}
    start = max(today().isoformat(), x["starts_on"])
    rows = db().execute("SELECT * FROM events WHERE date(starts_at) >= date(?) ORDER BY starts_at", (start,)).fetchall()
    member = db().execute("SELECT * FROM members WHERE id = ?", (x["member_id"],)).fetchone()
    return [e for e in rows
            if (event_ids is None or e["id"] in event_ids)
            and (not x["ends_on"] or e["starts_at"][:10] <= x["ends_on"])
            and date.fromisoformat(e["starts_at"][:10]).weekday() in days and member and can_see(member, e)]


def apply_excuse(x, event_ids=None):
    """Mark the person not coming at each covered event they haven't answered and nobody has marked."""
    added = 0
    for e in excuse_events(x, event_ids):
        taken = db().execute(
            "SELECT 1 FROM rsvps WHERE event_id = ? AND member_id = ? UNION "
            "SELECT 1 FROM attendance WHERE event_id = ? AND member_id = ?",
            (e["id"], x["member_id"], e["id"], x["member_id"])).fetchone()
        if taken:
            continue
        note = excuse_note(x)
        db().execute("INSERT INTO rsvps (event_id, member_id, response, reason, comment, arrival, updated_at, excuse_id) "
                     "VALUES (?, ?, 'not_coming', ?, ?, '', ?, ?)", (e["id"], x["member_id"], x["reason"], note, now(), x["id"]))
        db().execute("INSERT INTO attendance (event_id, member_id, status, reason, comment, verified_by, updated_at) "
                     "VALUES (?, ?, 'absent', ?, ?, NULL, ?)", (e["id"], x["member_id"], x["reason"], note, now()))
        added += 1
    db().commit()
    return added


def apply_excuses_to_events(event_ids):
    """Run every active excuse over newly created events."""
    for x in db().execute("SELECT * FROM recurring_excuses WHERE ends_on IS NULL OR ends_on >= ?",
                          (today().isoformat(),)).fetchall():
        apply_excuse(x, set(event_ids))


def list_excuses():
    rows = db().execute(
        """SELECT x.*, m.name, m.email, c.name AS created_by_name,
                  (SELECT COUNT(*) FROM rsvps r JOIN events e ON e.id = r.event_id
                   WHERE r.excuse_id = x.id AND date(e.starts_at) >= date(?)) AS upcoming
           FROM recurring_excuses x JOIN members m ON m.id = x.member_id
           LEFT JOIN members c ON c.id = x.created_by ORDER BY m.name, x.id""", (today().isoformat(),)).fetchall()
    return rows


def create_excuse(me, member_id, weekdays, starts_on, ends_on, reason, comment):
    """Returns (error or None, excuse id, events excused)."""
    member = db().execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone() if member_id else None
    days = sorted({int(d) for d in weekdays if str(d).isdigit() and 0 <= int(d) <= 6})
    comment = (comment or "").strip()[:500]
    try:
        start = date.fromisoformat(starts_on) if starts_on else today()
        end = date.fromisoformat(ends_on) if ends_on else None
    except (TypeError, ValueError):
        return "Dates must be YYYY-MM-DD.", None, 0
    if member is None:
        return "Pick who to excuse.", None, 0
    if not days:
        return "Pick at least one day of the week.", None, 0
    if end and end < start:
        return "The end date is before the start date.", None, 0
    if reason not in REASONS:
        return f"reason must be one of: {', '.join(REASONS)}", None, 0
    if reason == "Other" and not comment:
        return "Please describe the reason in the comment.", None, 0
    cur = db().execute(
        "INSERT INTO recurring_excuses (member_id, weekdays, starts_on, ends_on, reason, comment, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (member["id"], ",".join(map(str, days)), start.isoformat(), end.isoformat() if end else None,
         reason, comment, me["id"], now()))
    x = db().execute("SELECT * FROM recurring_excuses WHERE id = ?", (cur.lastrowid,)).fetchone()
    return None, x["id"], apply_excuse(x)


def delete_excuse(excuse_id):
    """Remove an excuse and the upcoming 'not coming' plans it made (past ones stay as history).
    Returns how many upcoming plans were cleared, or None if there's no such excuse."""
    if db().execute("SELECT 1 FROM recurring_excuses WHERE id = ?", (excuse_id,)).fetchone() is None:
        return None
    upcoming = db().execute(
        "SELECT r.event_id, r.member_id FROM rsvps r JOIN events e ON e.id = r.event_id "
        "WHERE r.excuse_id = ? AND date(e.starts_at) >= date(?)", (excuse_id, today().isoformat())).fetchall()
    for r in upcoming:
        db().execute("DELETE FROM rsvps WHERE event_id = ? AND member_id = ?", (r["event_id"], r["member_id"]))
        db().execute("DELETE FROM attendance WHERE event_id = ? AND member_id = ? AND status = 'absent' "
                     "AND verified_by IS NULL", (r["event_id"], r["member_id"]))
    db().execute("UPDATE rsvps SET excuse_id = NULL WHERE excuse_id = ?", (excuse_id,))
    db().execute("DELETE FROM recurring_excuses WHERE id = ?", (excuse_id,))
    db().commit()
    return len(upcoming)


def excuse_json(x):
    return {"id": x["id"], "member_id": x["member_id"], "name": x["name"],
            "weekdays": [int(d) for d in split_teams(x["weekdays"])], "days": excuse_days_label(x["weekdays"]),
            "starts_on": x["starts_on"], "ends_on": x["ends_on"], "reason": x["reason"], "comment": x["comment"],
            "upcoming_events_excused": x["upcoming"]}


# ---------------------------------------------------------------- pages
@app.post("/roster/excuses")
@require_role("captain")
def excuse_add():
    f = request.form
    error, _, count = create_excuse(current_member(), to_int(f.get("member_id")), f.getlist("weekdays"),
                                    f.get("starts_on", ""), f.get("ends_on", ""), f.get("reason", ""), f.get("comment", ""))
    flash(error or f"Recurring excuse added. {count} upcoming event{'s' if count != 1 else ''} excused.")
    return redirect(url_for("members") + "#excuses")


@app.post("/roster/excuses/<int:excuse_id>/delete")
@require_role("captain")
def excuse_delete(excuse_id):
    cleared = delete_excuse(excuse_id)
    flash("That excuse was already removed." if cleared is None else
          f"Recurring excuse removed. {cleared} upcoming event{'s' if cleared != 1 else ''} back to the default (coming).")
    return redirect(url_for("members") + "#excuses")


# ---------------------------------------------------------------- API
@app.get("/api/excuses")
@api_auth
def api_excuses():
    if not has_role(current_member(), "captain"):
        return api_error(403, "Only captains manage recurring excuses.")
    return jsonify({"excuses": [excuse_json(x) for x in list_excuses()]})


@app.post("/api/excuses")
@api_auth
def api_excuse_create():
    me = current_member()
    if not has_role(me, "captain"):
        return api_error(403, "Only captains manage recurring excuses.")
    b = request.get_json(silent=True) or {}
    days = b.get("weekdays")
    if not isinstance(days, list):
        return api_error(400, "weekdays must be a list of 0 (Mon) ... 6 (Sun).")
    error, x_id, count = create_excuse(me, to_int(b.get("member_id")), days, b.get("starts_on") or "",
                                       b.get("ends_on") or "", b.get("reason", ""), b.get("comment", ""))
    if error:
        return api_error(400, error)
    x = next(x for x in list_excuses() if x["id"] == x_id)
    return jsonify({**excuse_json(x), "events_excused_now": count})


@app.delete("/api/excuses/<int:excuse_id>")
@api_auth
def api_excuse_delete(excuse_id):
    if not has_role(current_member(), "captain"):
        return api_error(403, "Only captains manage recurring excuses.")
    cleared = delete_excuse(excuse_id)
    if cleared is None:
        return api_error(404, "No such excuse.")
    return jsonify({"deleted": excuse_id, "upcoming_plans_cleared": cleared})


# How these endpoints are described in /api/openapi.json
API_PATHS.update({
    "/api/excuses": {
        "get": _op("Captains: list recurring excuses (someone not coming on certain weekdays)", "listExcuses"),
        "post": _op("Captains: excuse someone on weekdays from starts_on (default today) to ends_on (optional). "
                    "Every matching event they haven't answered becomes 'not coming' with this reason, "
                    "including events created later; they can still say they're coming for a single day.",
                    "createExcuse", body={"type": "object", "required": ["member_id", "weekdays", "reason"],
                                          "properties": {
                        "member_id": {"type": "integer"},
                        "weekdays": {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 6},
                                     "description": "0 = Monday ... 6 = Sunday"},
                        "starts_on": {"type": "string", "format": "date"},
                        "ends_on": {"type": ["string", "null"], "format": "date"},
                        "reason": {"type": "string", "enum": REASONS},
                        "comment": {"type": "string", "description": "Required when reason is Other"}}})},
    "/api/excuses/{excuse_id}": {"delete": _op(
        "Captains: remove a recurring excuse; its upcoming 'not coming' plans are cleared (past ones stay)",
        "deleteExcuse", [{"name": "excuse_id", "in": "path", "required": True, "schema": {"type": "integer"}}])},
})
