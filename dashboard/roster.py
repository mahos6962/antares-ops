"""The people pages: the Roster that captains edit, and the People list."""
import sqlite3

from flask import abort, flash, jsonify, redirect, render_template, request, url_for

from env import CAPTAIN_EMAILS, SUBTEAMS
from .announcements import unread_count
from .api import _op, API_PATHS
from .auth import api_auth, current_member, list_people, require_role
from .core import app, today
from .database import db
from .excuses import DAY_NAMES, excuse_days_label, list_excuses
from .roles import (has_role, is_student_mentor, join_roles, join_teams, LEADERSHIP_ROLES, ROLES, roles_of,
                    split_teams, standing)
from .tasks import finish_tasks


# ---------------------------------------------------------------- pages
@app.get("/people")
@require_role()
def people():
    if has_role(current_member(), *LEADERSHIP_ROLES):
        return redirect(url_for("members"))  # leadership and captains use the Roster instead
    rows = list_people()
    by_team = {t: [m for m in rows if t in split_teams(m["subteam"])] for t in SUBTEAMS}
    for role, label in (("strategy", "Strategy"), ("drive", "Drive Team")):
        by_team[label] = [m for m in rows if has_role(m, role)]
    by_team["Student Mentors"] = [m for m in rows if is_student_mentor(m)]
    by_team["Mentors"] = [m for m in rows if has_role(m, "mentor") and not is_student_mentor(m)]
    listed = {m["id"] for group in by_team.values() for m in group}
    by_team["No subteam"] = [m for m in rows if m["id"] not in listed]
    return render_template("people.html", people=rows, by_team={k: v for k, v in by_team.items() if v},
                           active="people")


def read_member_form(email):
    teams = [t for t in request.form.getlist("subteams") if t in SUBTEAMS]
    roles = set(request.form.getlist("roles"))
    if email in CAPTAIN_EMAILS:
        roles.add("captain")  # captains are set in CAPTAIN_EMAILS, not here
    return {"subteam": join_teams(teams), "roles": join_roles(roles)}


@app.get("/roster")
@require_role(*LEADERSHIP_ROLES)
def members():
    rows = db().execute("SELECT * FROM members ORDER BY name").fetchall()
    return render_template("members.html", members=rows, subteams=SUBTEAMS, roles=ROLES, active="members",
                           split_teams=split_teams, excuses=list_excuses(), day_names=DAY_NAMES,
                           excuse_days_label=excuse_days_label, today=today())


@app.post("/roster/add")
@require_role("captain")
def member_add():
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    data = read_member_form(email)
    if not name or "@" not in email:
        flash("Name and email are required.")
        return redirect(url_for("members"))
    try:
        db().execute("INSERT INTO members (name, email, subteam, roles) VALUES (?, ?, ?, ?)",
                     (name, email, data["subteam"], data["roles"]))
        db().execute("DELETE FROM removed_members WHERE email = ?", (email,))
        db().commit()
    except sqlite3.IntegrityError:
        flash(f"{email} is already a member.")
        return redirect(url_for("members"))
    flash(f"Added {name}. They can sign in with {email}.")
    return redirect(url_for("members"))


@app.post("/roster/<int:member_id>")
@require_role("captain")
def member_update(member_id):
    member = db().execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    if member is None:
        abort(404)
    data = read_member_form(member["email"])
    db().execute("UPDATE members SET roles = ?, subteam = ? WHERE id = ?",
                 (data["roles"], data["subteam"], member_id))
    db().commit()
    finish_tasks()
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"ok": True, "id": member_id})
    flash(f"Updated {member['name']}.")
    return redirect(url_for("members") + f"#m{member_id}-row")


@app.post("/roster/<int:member_id>/delete")
@require_role("captain")
def member_delete(member_id):
    if member_id == current_member()["id"]:
        flash("You can't remove yourself.")
        return redirect(url_for("members"))
    row = db().execute("SELECT name, email FROM members WHERE id = ?", (member_id,)).fetchone()
    if row:
        db().execute("DELETE FROM members WHERE id = ?", (member_id,))
        db().execute("INSERT OR IGNORE INTO removed_members (email) VALUES (?)", (row["email"],))
        db().commit()
        finish_tasks()
        flash(f"Removed {row['name']}. They can no longer sign in.")
    return redirect(url_for("members"))


def member_json(m):
    return {"id": m["id"], "name": m["name"], "email": m["email"], "subteams": split_teams(m["subteam"]),
            "roles": sorted(roles_of(m), key=ROLES.index), "drive_team": has_role(m, "drive"),
            "grade": m["grade"], "year": m["year"], "standing": standing(m)}


# ---------------------------------------------------------------- API
@app.get("/api/me")
@api_auth
def api_me():
    me = current_member()
    return jsonify({**member_json(me), "unread_announcements": unread_count(me)})


@app.get("/api/people")
@api_auth
def api_people():
    return jsonify({"people": [member_json(m) for m in list_people()]})


# How these endpoints are described in /api/openapi.json
API_PATHS.update({
    "/api/me": {"get": _op("Get the signed-in member's profile", "getMe", response="Member")},
    "/api/people": {"get": _op("List everyone on the team with subteams and role", "listPeople")},
})
