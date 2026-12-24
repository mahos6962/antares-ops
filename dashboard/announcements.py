"""Announcements, and which ones someone has read."""
from flask import abort, flash, jsonify, redirect, render_template, request, url_for

from env import SUBTEAMS
from .api import _op, api_error, API_PATHS
from .auth import api_auth, current_member, preview, require_role
from .core import app, now
from .database import db
from .roles import has_role, LEADERSHIP_ROLES, split_teams


def can_announce(me):
    """Captains, leadership and subteam leads post announcements."""
    return has_role(me, *LEADERSHIP_ROLES)


def can_delete_announcement(me, ann):
    return has_role(me, "captain") or (ann["author_id"] == me["id"] and can_announce(me))


def list_announcements(me, limit=20):
    """Announcements `me` should see, newest first.

    Everyone sees team-wide ones. Subteam ones go to that subteam, and captains and
    leadership see all of them.
    """
    rows = db().execute(
        """SELECT a.*, m.name AS author FROM announcements a LEFT JOIN members m ON m.id = a.author_id
           ORDER BY a.created_at DESC, a.id DESC""").fetchall()
    sees_all = has_role(me, *LEADERSHIP_ROLES)
    mine = set(split_teams(me["subteam"]))
    return [a for a in rows if not a["audience"] or sees_all or a["audience"] in mine][:limit]  # limit None = all


def is_unread(me, ann):
    """Posted by someone else since `me` last opened Announcements."""
    seen = me["announcements_seen_id"] if "announcements_seen_id" in me.keys() else None
    return ann["author_id"] != me["id"] and (seen is None or ann["id"] > seen)


def unread_count(me):
    return sum(1 for a in list_announcements(me, limit=None) if is_unread(me, a))


def mark_announcements_read(me):
    db().execute("UPDATE members SET announcements_seen_id = (SELECT COALESCE(MAX(id), 0) FROM announcements) "
                 "WHERE id = ?", (me["id"],))
    db().commit()


def create_announcement(me, body, audience=""):
    """Returns (error message or None, new id)."""
    body = (body or "").strip()[:2000]
    audience = (audience or "").strip()
    if not can_announce(me):
        return "Only captains and leadership can post announcements.", None
    if not body:
        return "Write something to announce.", None
    if audience and audience not in SUBTEAMS:
        return f"audience must be empty (everyone) or one of: {', '.join(SUBTEAMS)}", None
    cur = db().execute("INSERT INTO announcements (body, author_id, created_at, audience) VALUES (?, ?, ?, ?)",
                       (body, me["id"], now(), audience))
    db().commit()
    return None, cur.lastrowid


def get_announcement(ann_id):
    ann = db().execute("SELECT * FROM announcements WHERE id = ?", (ann_id,)).fetchone()
    if ann is None:
        abort(404)
    return ann


# ---------------------------------------------------------------- pages
@app.post("/announcements/read")
@require_role()
def announcements_read():
    if preview() is None:
        mark_announcements_read(current_member())
    return jsonify({"ok": True})


@app.get("/announcements")
@require_role()
def announcements_page():
    me = current_member()
    rows = list_announcements(me, limit=100)
    new_ids = {a["id"] for a in rows if is_unread(me, a)}
    if preview() is None:  # viewing as someone else doesn't mark their posts read
        mark_announcements_read(me)
    return render_template("announcements.html", announcements=rows, new_ids=new_ids, active="announcements")


@app.post("/announcements")
@require_role(*LEADERSHIP_ROLES)
def announcement_create():
    audience = request.form.get("audience", "")
    error, _ = create_announcement(current_member(), request.form.get("body", ""), audience)
    flash(error or (f"Announcement posted to {audience}." if audience else "Announcement posted to everyone."))
    return redirect(url_for("announcements_page"))


@app.post("/announcements/<int:ann_id>/delete")
@require_role(*LEADERSHIP_ROLES)
def announcement_delete(ann_id):
    if not can_delete_announcement(current_member(), get_announcement(ann_id)):
        abort(403)
    db().execute("DELETE FROM announcements WHERE id = ?", (ann_id,))
    db().commit()
    flash("Announcement deleted.")
    return redirect(url_for("announcements_page"))


def announcement_json(a):
    return {"id": a["id"], "body": a["body"], "author": a["author"], "created_at": a["created_at"],
            "audience": a["audience"] or None}


# ---------------------------------------------------------------- API
@app.get("/api/announcements")
@api_auth
def api_announcements():
    limit = request.args.get("limit", "20")
    limit = min(int(limit), 200) if limit.isdigit() else 20
    me = current_member()
    return jsonify({"unread_count": unread_count(me), "announcements": [
        {**announcement_json(a), "unread": is_unread(me, a)} for a in list_announcements(me, limit)]})


@app.post("/api/announcements/read")
@api_auth
def api_announcements_read():
    mark_announcements_read(current_member())
    return jsonify({"unread_count": 0})


@app.post("/api/announcements")
@api_auth
def api_announcement_create():
    body = request.get_json(silent=True) or {}
    me = current_member()
    error, ann_id = create_announcement(me, body.get("body", ""), body.get("audience") or "")
    if error:
        return api_error(403 if not can_announce(me) else 400, error)
    row = db().execute("SELECT a.*, m.name AS author FROM announcements a LEFT JOIN members m ON m.id = a.author_id "
                       "WHERE a.id = ?", (ann_id,)).fetchone()
    return jsonify(announcement_json(row))


@app.delete("/api/announcements/<int:ann_id>")
@api_auth
def api_announcement_delete(ann_id):
    if not can_delete_announcement(current_member(), get_announcement(ann_id)):
        return api_error(403, "Only the author or a captain can delete this announcement.")
    db().execute("DELETE FROM announcements WHERE id = ?", (ann_id,))
    db().commit()
    return jsonify({"deleted": ann_id})


# How these endpoints are described in /api/openapi.json
API_PATHS.update({
    "/api/announcements": {
        "get": _op("List recent announcements the member can see, newest first (team-wide ones, ones for "
                   "their subteams, and all of them for captains / leadership)", "listAnnouncements",
                   [{"name": "limit", "in": "query", "schema": {"type": "integer", "maximum": 200}}]),
        "post": _op("Post an announcement (captains, leadership and subteam leads only; 403 otherwise)",
                    "createAnnouncement", body={"type": "object", "required": ["body"], "properties": {
                        "body": {"type": "string", "maxLength": 2000},
                        "audience": {"type": ["string", "null"], "enum": SUBTEAMS + [None],
                                     "description": "A subteam, or null / omitted for everyone"}}},
                    response="Announcement")},
    "/api/announcements/read": {"post": _op(
        "Mark every announcement read for the member (what opening the Announcements tab does). "
        "listAnnouncements reports unread_count and an unread flag on each one", "markAnnouncementsRead")},
    "/api/announcements/{ann_id}": {"delete": _op(
        "Delete an announcement (its author or a captain)", "deleteAnnouncement",
        [{"name": "ann_id", "in": "path", "required": True, "schema": {"type": "integer"}}])},
})
