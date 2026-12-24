"""Important tasks and their point people."""
from datetime import date

from flask import abort, flash, jsonify, redirect, render_template, request, url_for

from env import SUBTEAMS
from .api import _op, api_error, API_PATHS
from .auth import api_auth, current_member, list_people, require_role
from .core import app, now, to_int, today
from .database import db
from .roles import has_role, LEADERSHIP_ROLES, split_teams

# Anyone with a leadership or mentor role can make a task and name its point people: individuals,
# whole groups, or both. Each of them marks their own part done, and the task is done once all of
# them have. Groups are looked up live, so people who join one later get its open tasks too
# (finished tasks stay finished).
TASK_ROLES = LEADERSHIP_ROLES | {"mentor"}
POINT_GROUPS = {"leadership": "Leadership", "mentors": "Mentors", **{t: t for t in SUBTEAMS}}  # key: label


def point_groups_of(me):
    groups = [t for t in split_teams(me["subteam"]) if t in POINT_GROUPS]
    if has_role(me, *LEADERSHIP_ROLES):
        groups.append("leadership")
    if has_role(me, "mentor"):
        groups.append("mentors")
    return groups


def can_make_tasks(me):
    return has_role(me, *TASK_ROLES)


def _tasks(where, args):
    """Tasks as dicts with their point people, soonest due first, finished ones last."""
    rows = [dict(r) for r in db().execute(
        f"""SELECT t.*, c.name AS created_by_name FROM tasks t LEFT JOIN members c ON c.id = t.created_by
            WHERE {where} ORDER BY t.done_at IS NOT NULL, t.done_at DESC, t.due_on IS NULL, t.due_on, t.id""", args)]
    everyone = [(m, set(point_groups_of(m))) for m in list_people()] if rows else []
    for t in rows:
        t["people"] = [dict(p) for p in db().execute(
            "SELECT m.id, m.name FROM task_people p JOIN members m ON m.id = p.member_id "
            "WHERE p.task_id = ? ORDER BY m.name", (t["id"],))]
        chosen = {g[0] for g in db().execute("SELECT group_key FROM task_groups WHERE task_id = ?", (t["id"],))}
        t["groups"] = [k for k in POINT_GROUPS if k in chosen]
        t["point"] = [POINT_GROUPS[k] for k in t["groups"]] + [p["name"] for p in t["people"]]
        done = {d[0] for d in db().execute("SELECT member_id FROM task_done WHERE task_id = ?", (t["id"],))}
        named = {p["id"] for p in t["people"]}
        t["members"] = [{"id": m["id"], "name": m["name"], "done": m["id"] in done}
                        for m, groups in everyone if m["id"] in named or groups & chosen]
        t["waiting"] = [m["name"] for m in t["members"] if not m["done"]]
    return rows


def list_tasks(me, scope="assigned"):
    """assigned: open tasks `me` is a point person for. created: every task `me` made, done or not.
    completed: finished tasks `me` was point for or made (captains: all of them), newest first."""
    if scope == "created":
        return _tasks("t.created_by = ?", (me["id"],))
    if scope == "completed" and has_role(me, "captain"):
        return _tasks("t.done_at IS NOT NULL", ())
    groups = point_groups_of(me)
    is_point = ("(t.id IN (SELECT task_id FROM task_people WHERE member_id = ?) OR t.id IN "
                f"(SELECT task_id FROM task_groups WHERE group_key IN ({', '.join('?' * len(groups))})))")
    if scope == "completed":
        return _tasks(f"t.done_at IS NOT NULL AND (t.created_by = ? OR {is_point})", (me["id"], me["id"], *groups))
    rows = _tasks(f"t.done_at IS NULL AND {is_point}", (me["id"], *groups))
    return sorted(rows, key=lambda t: did_part(me, t))  # what's left for `me` to do comes first


def get_task(me, task_id):
    """A task `me` is involved in (captains: any task); 404 otherwise."""
    task = next(iter(_tasks("t.id = ?", (task_id,))), None)
    if task is None or not (has_role(me, "captain") or task["created_by"] == me["id"]
                            or me["id"] in {p["id"] for p in task["people"]}
                            or set(point_groups_of(me)) & set(task["groups"])):
        abort(404)
    return task


def create_task(me, title, details, due_on, people, groups=()):
    """Returns (error message or None, new id)."""
    title, details = str(title or "").strip()[:200], str(details or "").strip()[:2000]
    if not can_make_tasks(me):
        return "Only captains, leadership, subteam leads and mentors can make tasks.", None
    if not title:
        return "Say what the task is.", None
    try:
        due = date.fromisoformat(due_on).isoformat() if due_on else None
    except (TypeError, ValueError):
        return "The due date must be YYYY-MM-DD.", None
    ids = {to_int(p) for p in people}
    groups = {str(k) for k in groups}
    if not ids and not groups:
        return "Pick at least one point person or group.", None
    if not groups <= set(POINT_GROUPS):
        return f"Point groups must be from: {', '.join(POINT_GROUPS)}", None
    if not ids <= {m["id"] for m in list_people()}:
        return "One of those point people isn't on the roster.", None
    cur = db().execute("INSERT INTO tasks (title, details, due_on, created_by, created_at) VALUES (?, ?, ?, ?, ?)",
                       (title, details, due, me["id"], now()))
    db().executemany("INSERT INTO task_people (task_id, member_id) VALUES (?, ?)", [(cur.lastrowid, i) for i in ids])
    db().executemany("INSERT INTO task_groups (task_id, group_key) VALUES (?, ?)", [(cur.lastrowid, k) for k in groups])
    db().commit()
    return None, cur.lastrowid


def did_part(me, task):
    return any(m["id"] == me["id"] and m["done"] for m in task["members"])


def finish_tasks(me=None):
    """Close open tasks that every point person has done. Also run when the roster changes,
    since that can take away the last person a task was waiting on."""
    for t in _tasks("t.done_at IS NULL", ()):
        if t["members"] and not t["waiting"]:
            db().execute("UPDATE tasks SET done_at = ?, done_by = ? WHERE id = ?",
                         (now(), me["id"] if me else None, t["id"]))
    db().commit()


def set_task_done(me, task, done):
    """Record that `me` has (or hasn't) done their part; undoing it reopens a finished task.
    Whoever made it, or a captain, who isn't a point person can only reopen it for everyone.
    Returns an error message or None."""
    if any(m["id"] == me["id"] for m in task["members"]):
        if done:
            db().execute("INSERT OR IGNORE INTO task_done (task_id, member_id, done_at) VALUES (?, ?, ?)",
                         (task["id"], me["id"], now()))
        else:
            db().execute("DELETE FROM task_done WHERE task_id = ? AND member_id = ?", (task["id"], me["id"]))
    elif done or not can_delete_task(me, task):
        return "Only a task's point people can mark it done."
    else:
        db().execute("DELETE FROM task_done WHERE task_id = ?", (task["id"],))
    if not done:
        db().execute("UPDATE tasks SET done_at = NULL, done_by = NULL WHERE id = ?", (task["id"],))
    db().commit()
    if done:
        finish_tasks(me)
    return None


def can_delete_task(me, task):
    return has_role(me, "captain") or task["created_by"] == me["id"]


def delete_task(task):
    db().execute("DELETE FROM tasks WHERE id = ?", (task["id"],))
    db().commit()


# ---------------------------------------------------------------- pages
@app.get("/tasks/completed")
@require_role()
def tasks_completed():
    me = current_member()
    return render_template("tasks_completed.html", completed=list_tasks(me, "completed"), today=today(),
                           made_open=[t for t in list_tasks(me, "created") if not t["done_at"]], active="dashboard")


def after_task():
    """Back to the page the button was on: the completed list or the dashboard."""
    page = url_for("tasks_completed")
    return redirect(page if request.form.get("next") == page else url_for("index"))


@app.post("/tasks")
@require_role(*TASK_ROLES)
def task_create():
    f = request.form
    error, _ = create_task(current_member(), f.get("title"), f.get("details"), f.get("due_on"), f.getlist("people"),
                           f.getlist("groups"))
    flash(error or "Task created. It's on its point people's dashboards.")
    return redirect(url_for("index"))


@app.post("/tasks/<int:task_id>/done")
@require_role()
def task_done(task_id):
    me = current_member()
    done = request.form.get("done") == "1"
    error = set_task_done(me, get_task(me, task_id), done)
    task = get_task(me, task_id)
    left = len(task["waiting"])
    flash(error or ("Not done after all, so the task is open." if not done else
                    "Task done. Everyone has finished their part." if task["done_at"] else
                    f"Your part is done. Waiting on {left} other{'s' if left != 1 else ''}."))
    return after_task()


@app.post("/tasks/<int:task_id>/delete")
@require_role()
def task_delete(task_id):
    me = current_member()
    task = get_task(me, task_id)
    if not can_delete_task(me, task):
        abort(403)
    delete_task(task)
    flash("Task deleted.")
    return after_task()


def task_json(t):
    return {"id": t["id"], "title": t["title"], "details": t["details"], "due_on": t["due_on"],
            "created_by": t["created_by_name"], "created_at": t["created_at"], "done": t["done_at"] is not None,
            "done_at": t["done_at"], "point_people": t["people"], "point_groups": t["groups"],
            "progress": t["members"]}


# ---------------------------------------------------------------- API
@app.get("/api/tasks")
@api_auth
def api_tasks():
    scope = request.args.get("scope", "assigned")
    if scope not in ("assigned", "created", "completed"):
        return api_error(400, "scope must be assigned, created or completed.")
    return jsonify({"tasks": [task_json(t) for t in list_tasks(current_member(), scope)]})


@app.post("/api/tasks")
@api_auth
def api_task_create():
    me = current_member()
    b = request.get_json(silent=True) or {}
    people, groups = b.get("point_people") or [], b.get("point_groups") or []
    if not isinstance(people, list) or not isinstance(groups, list):
        return api_error(400, "point_people must be a list of member ids and point_groups a list of group names.")
    error, task_id = create_task(me, b.get("title"), b.get("details"), b.get("due_on"), people, groups)
    if error:
        return api_error(400 if can_make_tasks(me) else 403, error)
    return jsonify(task_json(get_task(me, task_id)))


@app.patch("/api/tasks/<int:task_id>")
@api_auth
def api_task_update(task_id):
    me = current_member()
    task = get_task(me, task_id)
    done = (request.get_json(silent=True) or {}).get("done")
    if not isinstance(done, bool):
        return api_error(400, "Send {\"done\": true} or {\"done\": false}.")
    error = set_task_done(me, task, done)
    if error:
        return api_error(403, error)
    return jsonify(task_json(get_task(me, task_id)))


@app.delete("/api/tasks/<int:task_id>")
@api_auth
def api_task_delete(task_id):
    me = current_member()
    task = get_task(me, task_id)
    if not can_delete_task(me, task):
        return api_error(403, "Only whoever made the task or a captain can delete it.")
    delete_task(task)
    return jsonify({"deleted": task_id})


TASK_ID = {"name": "task_id", "in": "path", "required": True, "schema": {"type": "integer"}}


# How these endpoints are described in /api/openapi.json
API_PATHS.update({
    "/api/tasks": {
        "get": _op("List important tasks: open ones the member is a point person for (assigned), every one they "
                   "made (created), or finished ones they were part of (completed; captains get all)",
                   "listTasks", [{"name": "scope", "in": "query", "schema": {
                       "type": "string", "enum": ["assigned", "created", "completed"], "default": "assigned"}}]),
        "post": _op("Make an important task (captains, leadership, subteam leads and mentors). It shows on its "
                    "point people's dashboards until every one of them has done it. Give point_people, point_groups or both",
                    "createTask",
                    body={"type": "object", "required": ["title"], "properties": {
                        "title": {"type": "string", "maxLength": 200},
                        "details": {"type": "string", "maxLength": 2000},
                        "due_on": {"type": ["string", "null"], "format": "date"},
                        "point_people": {"type": "array", "items": {"type": "integer"},
                                         "description": "Member ids, from listPeople"},
                        "point_groups": {"type": "array", "items": {"type": "string", "enum": list(POINT_GROUPS)},
                                         "description": "Whole groups; leadership includes subteam leads "
                                                        "and captains"}}})},
    "/api/tasks/{task_id}": {
        "patch": _op("Point people: mark your own part done, or not done. The task itself is done once everyone "
                     "in progress is. If you aren't a point person but made it (or are a captain), done: false "
                     "reopens it for everyone", "setTaskDone",
                     [TASK_ID], body={"type": "object", "required": ["done"],
                                      "properties": {"done": {"type": "boolean"}}}),
        "delete": _op("Delete a task (its maker or a captain)", "deleteTask", [TASK_ID])},
})
