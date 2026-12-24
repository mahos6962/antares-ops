"""What people say about an event beforehand: coming, late or not coming."""
import re

from flask import flash, redirect, request, url_for

from .api import _op, api_error, API_PATHS, EVENT_ID
from .attendance import upsert_attendance
from .auth import api_auth, current_member, require_role
from .core import app, fmt_clock, fmt_when, log, now, REASONS, RSVP
from .database import db
from .events import api_event, get_event, get_rsvp
from .mail import send_mail
from .roles import has_role, split_teams


def notify_leads(member, event, response, reason, comment, arrival=""):
    """Email the member's subteam lead(s) that they'll be late / not coming."""
    mine = set(split_teams(member["subteam"]))
    leads = [l for l in db().execute("SELECT * FROM members WHERE id != ?", (member["id"],))
             if has_role(l, "lead") and mine & set(split_teams(l["subteam"]))]
    if not leads:
        log.warning("No lead found for subteam(s) %s", member["subteam"])
        return
    send_mail([l["email"] for l in leads],
              f"[6962] {member['name']}: {response.lower()} to {event['title']}",
              f"{member['name']} ({member['subteam']}) is {response.lower()} to {event['title']} "
              f"on {fmt_when(event)}.\n\n"
              + (f"Arriving at: {fmt_clock(arrival)}\n" if arrival else "")
              + (f"Reason: {reason}\n" if reason else "") + f"Comment: {comment or '-'}\n")


def set_rsvp(me, event, response, reason="", comment="", arrival=""):
    """Record that `me` will be late or not coming. Returns an error message or None.

    Everyone is coming by default, so "coming" just clears an earlier answer.
    Late needs an arrival time (HH:MM). Not coming needs a reason and marks them
    excused. Both email their subteam lead.
    """
    arrival = (arrival or "").strip()
    comment = (comment or "").strip()[:1000]
    if response not in RSVP:
        return f"response must be one of: {', '.join(RSVP)}"
    if response == "not_coming":
        if reason not in REASONS:
            return "Pick a reason for not coming."
        if reason == "Other" and not comment:
            return "Please describe the reason in the comment."
    else:
        reason = ""
    if response == "late":
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", arrival):
            return "Say what time you'll get there."
    else:
        arrival = ""
    previous = get_rsvp(event["id"], me["id"])
    if response == "coming":
        db().execute("DELETE FROM rsvps WHERE event_id = ? AND member_id = ?", (event["id"], me["id"]))
    else:
        db().execute(
            """INSERT INTO rsvps (event_id, member_id, response, reason, comment, arrival, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (event_id, member_id) DO UPDATE SET response = excluded.response,
                 reason = excluded.reason, comment = excluded.comment, arrival = excluded.arrival,
                 updated_at = excluded.updated_at, excuse_id = NULL""",
            (event["id"], me["id"], response, reason, comment, arrival, now()))
    db().commit()
    if response == "not_coming":
        upsert_attendance(event["id"], me["id"], "absent", reason, comment)
    else:  # undo a self-excuse that no lead has overridden
        db().execute("DELETE FROM attendance WHERE event_id = ? AND member_id = ? AND status = 'absent' "
                     "AND verified_by IS NULL", (event["id"], me["id"]))
        db().commit()
    answer = (response, reason, comment, arrival)
    changed = previous is None or answer != tuple(previous[k] for k in ("response", "reason", "comment", "arrival"))
    if changed and response in ("not_coming", "late"):
        notify_leads(me, event, RSVP[response], reason, comment, arrival)
    return None


# ---------------------------------------------------------------- pages
@app.post("/events/<int:event_id>/rsvp")
@require_role()
def rsvp(event_id):
    me = current_member()
    event = get_event(event_id)
    f = request.form
    error = set_rsvp(me, event, f.get("response", ""), f.get("reason", ""), f.get("comment", ""),
                     f.get("arrival", ""))
    if error:
        flash(error)
    elif f.get("response") == "not_coming":
        flash(f"Got it, you're not coming to {event['title']}. Your subteam lead has been told.")
    else:
        flash(f"Got it, you'll get to {event['title']} at {fmt_clock(f['arrival'].strip())}. "
              "Your subteam lead has been told." if f["response"] == "late"
              else f"Got it, you're coming to {event['title']}.")
    back = f.get("next", "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("index"))


# ---------------------------------------------------------------- API
@app.put("/api/events/<int:event_id>/rsvp")
@api_auth
def api_rsvp(event_id):
    event = get_event(event_id)
    body = request.get_json(silent=True) or {}
    error = set_rsvp(current_member(), event, body.get("response", ""), body.get("reason", ""),
                     body.get("comment", ""), body.get("arrival", ""))
    if error:
        return api_error(400, error)
    return api_event(event_id)


# How these endpoints are described in /api/openapi.json
API_PATHS.update({
    "/api/events/{event_id}/rsvp": {"put": _op(
        "Everyone is coming by default. Set late or not_coming (not_coming needs a reason; the "
        "subteam lead is emailed), or coming to clear an earlier answer", "setRsvp", [EVENT_ID],
        body={"type": "object", "required": ["response"], "properties": {
            "response": {"type": "string", "enum": list(RSVP)},
            "reason": {"type": "string", "enum": REASONS, "description": "Required when not_coming"},
            "comment": {"type": "string", "description": "Required when reason is Other"},
            "arrival": {"type": "string", "pattern": "^([01]\\d|2[0-3]):[0-5]\\d$",
                        "description": "Arrival time HH:MM (24h), required when late"}}},
        response="Event")},
})
