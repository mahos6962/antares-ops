"""Events: who can see them, and reading them. Captains' create, edit and delete pages are in event_admin.py."""
from flask import abort, jsonify

from .api import _op, API_PATHS, EVENT_ID
from .auth import api_auth, current_member
from .core import app, today
from .database import db
from .roles import has_role, LEADERSHIP_ROLES


def can_see(me, event):
    return event["audience"] != "leadership" or has_role(me, *LEADERSHIP_ROLES)


def get_event(event_id):
    event = db().execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if event is None or not can_see(current_member(), event):
        abort(404)
    return event


def upcoming_events(me):
    """All events `me` can see from today on, with their RSVP and attendance."""
    rows = db().execute(
        """SELECT e.*, a.status, r.response AS rsvp, r.reason AS rsvp_reason, r.comment AS rsvp_comment,
                  r.arrival AS rsvp_arrival
           FROM events e
           LEFT JOIN attendance a ON a.event_id = e.id AND a.member_id = ?
           LEFT JOIN rsvps r ON r.event_id = e.id AND r.member_id = ?
           WHERE date(e.starts_at) >= date(?) ORDER BY e.starts_at""",
        (me["id"], me["id"], today().isoformat())).fetchall()
    return [e for e in rows if can_see(me, e)]


def get_rsvp(event_id, member_id):
    return db().execute("SELECT * FROM rsvps WHERE event_id = ? AND member_id = ?",
                        (event_id, member_id)).fetchone()


def event_json(e):
    keys = e.keys()
    out = {k: e[k] for k in ("id", "title", "kind", "starts_at", "ends_at", "location", "description",
                              "audience", "series_id")}
    if "rsvp" in keys:
        out["my_rsvp"] = {"response": e["rsvp"], "reason": e["rsvp_reason"] or "",
                          "comment": e["rsvp_comment"] or "", "arrival": e["rsvp_arrival"] or ""} if e["rsvp"] else None
    if "status" in keys:
        out["my_attendance"] = e["status"]
    return out


# ---------------------------------------------------------------- API
@app.get("/api/events")
@api_auth
def api_events():
    return jsonify({"events": [event_json(e) for e in upcoming_events(current_member())]})


@app.get("/api/events/<int:event_id>")
@api_auth
def api_event(event_id):
    me = current_member()
    event = get_event(event_id)
    out = event_json(event)
    r = get_rsvp(event_id, me["id"])
    out["my_rsvp"] = {"response": r["response"], "reason": r["reason"], "comment": r["comment"],
                      "arrival": r["arrival"]} if r else None
    a = db().execute("SELECT status FROM attendance WHERE event_id = ? AND member_id = ?",
                     (event_id, me["id"])).fetchone()
    out["my_attendance"] = a["status"] if a else None
    return jsonify(out)


# How these endpoints are described in /api/openapi.json
API_PATHS.update({
    "/api/events": {"get": _op(
        "List all upcoming events the member can see", "listEvents")},
    "/api/events/{event_id}": {"get": _op("Get one event with the member's RSVP and attendance",
                                          "getEvent", [EVENT_ID], response="Event")},
})
