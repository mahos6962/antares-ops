"""Captains creating, editing and deleting events."""
import uuid
from datetime import date, datetime, time, timedelta

from flask import flash, redirect, render_template, request, url_for

import comp
from .auth import require_role
from .core import app, AUDIENCES, KINDS, WEEKDAYS
from .database import db
from .events import get_event
from .excuses import apply_excuses_to_events

MAX_SERIES = 400


def create_events(title, kind, start, end_time=None, location="", description="", audience="all",
                  repeat_days=(), until=None):
    """Create one event, or a weekly series on `repeat_days` (0=Mon) from `start` through `until`.

    Returns the created event ids.
    """
    def row(day):
        s = datetime.combine(day, start.time())
        e = datetime.combine(day, end_time) if end_time else None
        if e and e <= s:
            e += timedelta(days=1)  # ends after midnight
        return (title, kind, s.isoformat(timespec="minutes"), e.isoformat(timespec="minutes") if e else None,
                location, description, audience)

    if repeat_days and until:
        days = [start.date() + timedelta(days=i) for i in range((until - start.date()).days + 1)]
        days = [d for d in days if d.weekday() in set(repeat_days)][:MAX_SERIES]
        series_id = uuid.uuid4().hex if len(days) > 1 else None
    else:
        days, series_id = [start.date()], None
    ids = []
    for d in days:
        cur = db().execute(
            """INSERT INTO events (title, kind, starts_at, ends_at, location, description, audience, series_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", (*row(d), series_id))
        ids.append(cur.lastrowid)
    db().commit()
    apply_excuses_to_events(ids)
    return ids


def read_event_form():
    """Returns (fields dict, error message)."""
    f = request.form
    title = f.get("title", "").strip()
    kind = f.get("kind", "")
    audience = f.get("audience", "all")
    try:
        start = datetime.fromisoformat(f.get("starts_at", "").strip())
    except ValueError:
        start = None
    try:
        end_time = time.fromisoformat(f["end_time"]) if f.get("end_time") else None
    except ValueError:
        end_time = None
    if not title or kind not in KINDS or audience not in AUDIENCES or start is None:
        return None, "Title, type, audience and a valid start date/time are required."
    if kind == "competition":
        return None, "Add competitions on the Comp page."
    data = {"title": title, "kind": kind, "start": start, "end_time": end_time, "audience": audience,
            "location": f.get("location", "").strip(), "description": f.get("description", "").strip()[:5000]}
    repeat_days = sorted({int(d) for d in f.getlist("repeat") if d.isdigit() and int(d) < 7})
    if repeat_days:
        try:
            until = date.fromisoformat(f.get("until", ""))
        except ValueError:
            return None, "Pick an end date for the weekly repeat."
        if until < start.date():
            return None, "The repeat end date must be after the start date."
        data.update(repeat_days=repeat_days, until=until)
    return data, None


# ---------------------------------------------------------------- pages
@app.route("/events/new", methods=["GET", "POST"])
@require_role("captain")
def event_new():
    if request.method == "POST":
        data, error = read_event_form()
        if data:
            ids = create_events(**data)
            if not ids:
                flash("None of the chosen weekdays fall in that date range.")
                return render_template("event_form.html", event=None, kinds=KINDS, weekdays=WEEKDAYS)
            flash("Event created." if len(ids) == 1 else f"Created {len(ids)} events.")
            return redirect(url_for("event_detail", event_id=ids[0]))
        flash(error)
    return render_template("event_form.html", event=None, kinds=KINDS, weekdays=WEEKDAYS)


@app.route("/events/<int:event_id>/edit", methods=["GET", "POST"])
@require_role("captain")
def event_edit(event_id):
    event = get_event(event_id)
    if comp.edit_url(event_id):  # part of a competition, so it's edited on the Comp page
        return redirect(comp.edit_url(event_id))
    if request.method == "POST":
        data, error = read_event_form()
        if data:
            start, end_time = data["start"], data["end_time"]
            end = datetime.combine(start.date(), end_time) if end_time else None
            if end and end <= start:
                end += timedelta(days=1)
            db().execute(
                """UPDATE events SET title = ?, kind = ?, starts_at = ?, ends_at = ?, location = ?,
                   description = ?, audience = ? WHERE id = ?""",
                (data["title"], data["kind"], start.isoformat(timespec="minutes"),
                 end.isoformat(timespec="minutes") if end else None, data["location"], data["description"],
                 data["audience"], event_id))
            db().commit()
            flash("Event updated.")
            return redirect(url_for("event_detail", event_id=event_id))
        flash(error)
    return render_template("event_form.html", event=event, kinds=KINDS, weekdays=WEEKDAYS)


@app.post("/events/<int:event_id>/delete")
@require_role("captain")
def event_delete(event_id):
    event = get_event(event_id)
    if request.form.get("scope") == "series" and event["series_id"]:
        n = db().execute("DELETE FROM events WHERE series_id = ? AND starts_at >= ?",
                         (event["series_id"], event["starts_at"])).rowcount
        flash(f"Deleted {n} events in the {event['title']} series.")
    else:
        db().execute("DELETE FROM events WHERE id = ?", (event_id,))
        flash(f"Deleted {event['title']}.")
    db().commit()
    return redirect(url_for("index"))
