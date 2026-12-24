"""Pages that bring several features together (dashboard, attendance, one event), and what every template can use."""
import os
from datetime import date, timedelta

from flask import render_template, request

from env import SUBTEAMS
from .announcements import can_announce, is_unread, list_announcements, unread_count
from .attendance import attendance_forms, attendance_scope, can_mark, event_roster
from .auth import current_member, lead_members, list_people, preview, real_member, require_role
from .core import app, AUDIENCES, EXCUSED_BY_PLAN, REASONS, RSVP, STATUS_LABELS, STATUSES, today
from .database import db
from .events import get_event, get_rsvp, upcoming_events
from .history import history_args, history_context
from .roles import has_role, is_student_mentor, LEADERSHIP_ROLES, role_label, ROLE_LABELS, roles_of, split_teams
from .tasks import can_make_tasks, list_tasks, POINT_GROUPS

LOGO_FILES = ("logo.svg", "logo.png", "logo.jpg", "logo.webp")


@app.context_processor
def inject_globals():
    logo = next((f for f in LOGO_FILES if os.path.exists(os.path.join(app.static_folder, f))), None)
    me = current_member()
    real = real_member()
    p = preview()
    return {"me": me, "logo": logo, "audiences": AUDIENCES,
            "captain_ui": has_role(me, "captain"), "leadership_ui": has_role(me, *LEADERSHIP_ROLES), "my_roles": roles_of(me),
            "attendance_ui": has_role(me, "captain", "lead"),
            "real_captain": has_role(real, "captain"), "preview": p,
            "leads": lead_members() if has_role(real, "captain") else [],
            "status_labels": STATUS_LABELS, "excused_by_plan": EXCUSED_BY_PLAN,
            "rsvp_labels": RSVP, "reasons": REASONS, "split_teams": split_teams, "roles_of": roles_of,
            "role_labels": ROLE_LABELS, "role_label": role_label, "all_subteams": SUBTEAMS, "announce_ui": can_announce(me), "task_ui": can_make_tasks(me),
            "unread_announcements": unread_count(me) if me else 0}


@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/")
@require_role()
def index():
    me = current_member()
    anns = list_announcements(me, limit=100)  # shown beside the events on a computer
    return render_template("dashboard.html", events=upcoming_events(me), announcements=anns,
                           new_ids={a["id"] for a in anns if is_unread(me, a)}, active="dashboard",
                           today=today(), scope=attendance_scope(me), take_events=attendance_forms(me, today()),
                           my_tasks=list_tasks(me, "assigned"), task_people=list_people(), point_groups=POINT_GROUPS,
                           has_completed=bool(list_tasks(me, "completed")))


@app.get("/attendance")
@require_role("captain", "lead")
def attendance():
    """Take attendance for the day's events (today unless ?date=YYYY-MM-DD)."""
    me = current_member()
    try:
        day = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        day = today()
    events = attendance_forms(me, day)
    subteam, which, h_events, h_rows = history_args()  # history panel beside it on a computer
    return render_template("attendance.html", day=day, today=today(), events=events,
                           scope=attendance_scope(me), timedelta=timedelta, active="attendance",
                           **history_context(subteam, which, h_events, h_rows))


@app.get("/events/<int:event_id>")
@require_role()
def event_detail(event_id):
    me = current_member()
    event = get_event(event_id)
    mine = db().execute("SELECT * FROM attendance WHERE event_id = ? AND member_id = ?",
                        (event_id, me["id"])).fetchone()
    groups, markable = {}, set()
    if has_role(me, "lead", "mentor", "captain"):
        rows = event_roster(event_id, event)
        groups = {
            "Students": [r for r in rows if not has_role(r, "mentor", "drive")],
            "Drive Team": [r for r in rows if has_role(r, "drive") and not has_role(r, "mentor")],
            "Student Mentors": [r for r in rows if is_student_mentor(r)],
            "Mentors": [r for r in rows if has_role(r, "mentor") and not is_student_mentor(r)],
        }
        groups = {k: v for k, v in groups.items() if v}
        markable = {r["id"] for r in rows if can_mark(me, r, event)}
    series_left = 0
    if event["series_id"]:
        series_left = db().execute("SELECT COUNT(*) FROM events WHERE series_id = ? AND starts_at >= ?",
                                   (event["series_id"], event["starts_at"])).fetchone()[0]
    return render_template("event.html", event=event, mine=mine, rsvp=get_rsvp(event_id, me["id"]),
                           groups=groups, markable=markable, statuses=STATUSES, series_left=series_left,
                           active="dashboard")
