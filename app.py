"""Antares 6962 Member Dashboard - attendance MVP.

Only people on the team roster (data/roster.csv, plus anyone a captain adds) can
sign in; their name, subteam(s) and roles come from the roster. Members see
upcoming events and can excuse themselves (their subteam lead is emailed).
Leads verify who was present. Captains manage events and members. Mentors and
the drive team are tracked as separate groups. Some events are leadership-only.
"""
import base64
import csv
import hashlib
import io
import json
import logging
import secrets
import os
import re
import smtplib
import sqlite3
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from email.message import EmailMessage
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.exceptions import HTTPException

import env
from env import (CAPTAIN_EMAILS, DB_PATH, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, PUBLIC_URL, SEED_DIR,
                 SUBTEAMS)

REASONS = ["Sick", "Family", "School / academic conflict", "Travel", "Other"]
RSVP = {"coming": "Coming", "late": "Late", "not_coming": "Not coming"}
# Attendance marks. Late and absent are excused; the unexcused ones are not.
STATUSES = ["present", "late", "absent", "late_unexcused", "absent_unexcused"]
STATUS_LABELS = {"present": "Present", "late": "Late", "absent": "Absent",
                 "late_unexcused": "Late (unexcused)", "absent_unexcused": "Absent (unexcused)"}
# A member who told the app they'd be late / not coming is excused, so these can't be picked for them.
EXCUSED_BY_PLAN = {"late": "late_unexcused", "not_coming": "absent_unexcused"}
# Dates like "today" follow the team's clock, not the server's (the container runs on UTC).
TEAM_TZ = ZoneInfo(env.TEAM_TZ)
KINDS = ["workshop", "competition", "build meeting", "meeting"]
# A member can hold any number of roles; none means a regular member.
#   captain    - manages events, members and announcements
#   leadership - sees leadership-only events; no extra permissions yet
#   lead       - "subteam lead": everything leadership has, plus verifies attendance for
#                their subteam(s) and gets their late / not-coming emails
#   mentor     - checks in themselves; tracked as a separate attendance group
#   strategy   - strategy team; no extra permissions yet
#   drive      - drive team; tracked as a separate attendance group
ROLES = ["captain", "leadership", "lead", "mentor", "strategy", "drive"]
LEADERSHIP_ROLES = {"leadership", "lead", "captain"}  # see leadership-only events
ROLE_LABELS = {"lead": "subteam lead"}
ROLE_SUBTEAMS = {"strategy": "strategy", "drive": "drive"}  # roster.csv subteams that are really roles
AUDIENCES = {"all": "Everyone", "leadership": "Leadership only"}
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MAX_SERIES = 400

app = Flask(__name__)
app.secret_key = env.SECRET_KEY
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=180))
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("dashboard")
if app.secret_key == env.DEV_SECRET_KEY:
    log.warning("SECRET_KEY is not set; sessions can be forged. Set it in production.")

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    email     TEXT NOT NULL UNIQUE,
    subteam   TEXT NOT NULL DEFAULT '',  -- zero or more, comma separated: "Design, Build"
    roles     TEXT NOT NULL DEFAULT '',  -- zero or more of ROLES, comma separated: "leadership, strategy"
    grade     INTEGER,                   -- school grade, 6-12
    year      INTEGER,                   -- year on the team (1 = rookie)
    announcements_seen_id INTEGER        -- newest announcement they've seen (for the unread badge)
);
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL,        -- workshop | competition | build meeting | meeting
    starts_at   TEXT NOT NULL,        -- ISO 8601, e.g. 2027-01-09T09:00
    location    TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    ends_at     TEXT,                 -- optional, ISO 8601
    audience    TEXT NOT NULL DEFAULT 'all',   -- all | leadership
    series_id   TEXT                  -- shared by events created as one weekly series
);
CREATE TABLE IF NOT EXISTS attendance (
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    member_id   INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    status      TEXT NOT NULL CHECK (status IN ('present', 'late', 'absent', 'late_unexcused', 'absent_unexcused')),
    reason      TEXT NOT NULL DEFAULT '',
    comment     TEXT NOT NULL DEFAULT '',
    verified_by INTEGER REFERENCES members(id) ON DELETE SET NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (event_id, member_id)
);
CREATE TABLE IF NOT EXISTS removed_members (   -- so roster.csv sync doesn't re-add them
    email TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS rsvps (             -- a member's own plan for an event
    event_id   INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    member_id  INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    response   TEXT NOT NULL CHECK (response IN ('coming', 'late', 'not_coming')),
    reason     TEXT NOT NULL DEFAULT '',
    comment    TEXT NOT NULL DEFAULT '',
    arrival    TEXT NOT NULL DEFAULT '',   -- HH:MM, when late
    updated_at TEXT NOT NULL,
    excuse_id  INTEGER,                    -- set when a recurring excuse made this plan
    PRIMARY KEY (event_id, member_id)
);
CREATE TABLE IF NOT EXISTS recurring_excuses (   -- e.g. not coming every Thursday
    id         INTEGER PRIMARY KEY,
    member_id  INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    weekdays   TEXT NOT NULL,          -- 0=Mon ... 6=Sun, comma separated
    starts_on  TEXT NOT NULL,          -- YYYY-MM-DD
    ends_on    TEXT,                   -- YYYY-MM-DD, or NULL for no end
    reason     TEXT NOT NULL,
    comment    TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS announcements (
    id         INTEGER PRIMARY KEY,
    body       TEXT NOT NULL,
    author_id  INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    audience   TEXT NOT NULL DEFAULT ''   -- '' = everyone, otherwise one subteam
);
CREATE TABLE IF NOT EXISTS tasks (             -- important tasks, shown to their point people
    id         INTEGER PRIMARY KEY,
    title      TEXT NOT NULL,
    details    TEXT NOT NULL DEFAULT '',
    due_on     TEXT,                   -- optional, YYYY-MM-DD
    created_by INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    done_at    TEXT,                   -- NULL until every point person has done their part
    done_by    INTEGER REFERENCES members(id) ON DELETE SET NULL   -- whoever finished last
);
CREATE TABLE IF NOT EXISTS task_done (         -- point people who have done their part
    task_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    done_at   TEXT NOT NULL,
    PRIMARY KEY (task_id, member_id)
);
CREATE TABLE IF NOT EXISTS task_people (       -- a task's point people
    task_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, member_id)
);
CREATE TABLE IF NOT EXISTS task_groups (       -- whole groups that are point for a task
    task_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    group_key TEXT NOT NULL,           -- leadership | mentors | a subteam
    PRIMARY KEY (task_id, group_key)
);
CREATE TABLE IF NOT EXISTS api_tokens (        -- for MCP servers / scripts; only the hash is stored
    id           INTEGER PRIMARY KEY,
    member_id    INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    token_hash   TEXT NOT NULL UNIQUE,
    label        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    last_used_at TEXT
);
"""


# ---------------------------------------------------------------- database
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def migrate(conn):
    """Bring databases made by older versions up to the current SCHEMA.

    New columns only need ADD COLUMN. SQLite can't alter CHECK / foreign-key
    clauses in place, so a table whose stored definition is outdated is rebuilt
    from SCHEMA and its rows copied over.
    """
    event_cols = [r[1] for r in conn.execute("PRAGMA table_info(events)")]
    if event_cols:
        for col, ddl in [("description", "TEXT NOT NULL DEFAULT ''"), ("ends_at", "TEXT"),
                         ("audience", "TEXT NOT NULL DEFAULT 'all'"), ("series_id", "TEXT")]:
            if col not in event_cols:
                conn.execute(f"ALTER TABLE events ADD COLUMN {col} {ddl}")
        conn.commit()

    ann_cols = [r[1] for r in conn.execute("PRAGMA table_info(announcements)")]
    if ann_cols and "audience" not in ann_cols:
        conn.execute("ALTER TABLE announcements ADD COLUMN audience TEXT NOT NULL DEFAULT ''")
        conn.commit()

    rsvp_cols = [r[1] for r in conn.execute("PRAGMA table_info(rsvps)")]
    if rsvp_cols and "arrival" not in rsvp_cols:
        conn.execute("ALTER TABLE rsvps ADD COLUMN arrival TEXT NOT NULL DEFAULT ''")
        conn.commit()
    if rsvp_cols and "excuse_id" not in rsvp_cols:
        conn.execute("ALTER TABLE rsvps ADD COLUMN excuse_id INTEGER")
        conn.commit()

    member_cols = [r[1] for r in conn.execute("PRAGMA table_info(members)")]
    if member_cols and "roles" not in member_cols:
        migrate_member_roles(conn)
        member_cols = [r[1] for r in conn.execute("PRAGMA table_info(members)")]
    for col in ("grade", "year", "announcements_seen_id"):
        if member_cols and col not in member_cols:
            conn.execute(f"ALTER TABLE members ADD COLUMN {col} INTEGER")
    if "announcements_seen_at" in member_cols:  # briefly used a timestamp; ids can't tie
        conn.execute("ALTER TABLE members DROP COLUMN announcements_seen_at")
    conn.commit()

    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='attendance'").fetchone()
    if row and "late_unexcused" not in row[0]:
        migrate_attendance_statuses(conn)
    conn.execute("DROP TABLE IF EXISTS login_codes")
    conn.commit()


def migrate_attendance_statuses(conn):
    """One-time move to the five attendance marks: the old 'excused' becomes an
    (excused) absence and the old 'absent' becomes an unexcused absence."""
    log.info("Migrating attendance statuses")
    conn.execute("PRAGMA foreign_keys = OFF")
    with conn:
        create = next(s for s in SCHEMA.split(";") if "EXISTS attendance (" in s)
        conn.execute(create.replace("EXISTS attendance (", "EXISTS attendance_new ("))
        conn.execute(
            """INSERT INTO attendance_new (event_id, member_id, status, reason, comment, verified_by, updated_at)
               SELECT event_id, member_id,
                      CASE status WHEN 'excused' THEN 'absent' WHEN 'absent' THEN 'absent_unexcused'
                                  ELSE status END,
                      reason, comment, verified_by, updated_at FROM attendance""")
        conn.execute("DROP TABLE attendance")
        conn.execute("ALTER TABLE attendance_new RENAME TO attendance")
    conn.execute("PRAGMA foreign_keys = ON")


def split_roles(teams, roles=()):
    """Move role-like subteams (Strategy, Drive) out of `teams` into `roles`.

    Returns (subteams list, roles set)."""
    roles = set(roles)
    kept = []
    for t in teams:
        role = ROLE_SUBTEAMS.get(t.strip().lower())
        if role:
            roles.add(role)
        elif t.strip():
            kept.append(t.strip())
    return kept, roles


def read_roster():
    """data/roster.csv as {email: (name, subteams list, roles set)}."""
    path = os.path.join(SEED_DIR, "roster.csv")
    if not os.path.exists(path):
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    out = {}
    for r in rows:
        email = r["email"].strip().lower()
        standing = {"leadership": "leadership", "subteam lead": "lead", "student mentor": "mentor"}.get(
            r.get("standing", "").strip().lower())
        roles = {standing} if standing else set()
        if email in CAPTAIN_EMAILS:
            roles.add("captain")
        teams, roles = split_roles(r["subteams"].split(";"), roles)
        out[email] = (r["name"].strip(), teams, roles)
    return out


def to_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def read_roster_grades():
    """data/roster.csv as {email: (grade, year)} for the rows that have them."""
    path = os.path.join(SEED_DIR, "roster.csv")
    if not os.path.exists(path):
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["email"].strip().lower(): (to_int(r.get("grade")), to_int(r.get("year")))
                for r in csv.DictReader(f)}


def migrate_member_roles(conn):
    """One-time move from a single `role` (+ `drive` flag) to multiple `roles`.

    Strategy and Drive stop being subteams and become roles. Roles from the
    roster spreadsheet are merged in, and so is each member's old role, so edits
    made on the Roster page are kept.
    """
    log.info("Migrating members to multiple roles")
    roster = read_roster()
    old = conn.execute("SELECT * FROM members").fetchall()
    conn.execute("PRAGMA foreign_keys = OFF")
    with conn:
        create = next(s for s in SCHEMA.split(";") if "EXISTS members (" in s)
        conn.execute(create.replace("EXISTS members (", "EXISTS members_new ("))
        for m in old:
            roles = set()
            if m["role"] not in ("member", None):
                roles.add(m["role"])
            if "drive" in m.keys() and m["drive"]:
                roles.add("drive")
            teams, roles = split_roles(split_teams(m["subteam"]), roles)
            roles |= roster.get(m["email"], (None, None, set()))[2]
            conn.execute("INSERT INTO members_new (id, name, email, subteam, roles) VALUES (?, ?, ?, ?, ?)",
                         (m["id"], m["name"], m["email"], join_teams(teams), join_roles(roles)))
        conn.execute("DROP TABLE members")
        conn.execute("ALTER TABLE members_new RENAME TO members")
    conn.execute("PRAGMA foreign_keys = ON")


def sync_roster(conn):
    """Add anyone on data/roster.csv who isn't a member yet.

    Existing members are left alone so edits made on the Roster page stick.
    """
    removed = {r[0] for r in conn.execute("SELECT email FROM removed_members")}
    added = 0
    for email, (name, teams, roles) in read_roster().items():
        if email in removed:
            continue
        cur = conn.execute("INSERT OR IGNORE INTO members (name, email, subteam, roles) VALUES (?, ?, ?, ?)",
                           (name, email, join_teams(teams), join_roles(roles)))
        added += cur.rowcount
    if added:
        log.info("Added %d members from roster.csv", added)
    # Fill in grade / year from the spreadsheet where the Roster page hasn't set them.
    for email, (grade, year) in read_roster_grades().items():
        conn.execute("UPDATE members SET grade = COALESCE(grade, ?), year = COALESCE(year, ?) WHERE email = ?",
                     (grade, year, email))


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = connect()
    migrate(conn)
    conn.executescript(SCHEMA)
    sync_roster(conn)
    conn.execute("DELETE FROM rsvps WHERE response = 'coming'")  # coming is the default now
    for m in conn.execute("SELECT id, email, roles FROM members").fetchall():
        if m["email"] in CAPTAIN_EMAILS and "captain" not in split_teams(m["roles"]):
            conn.execute("UPDATE members SET roles = ? WHERE id = ?",
                         (join_roles(set(split_teams(m["roles"])) | {"captain"}), m["id"]))
    conn.commit()
    conn.close()


def now():
    return datetime.now(TEAM_TZ).replace(tzinfo=None).isoformat(timespec="seconds")


def today():
    return datetime.now(TEAM_TZ).date()


def split_teams(value):
    return [t.strip() for t in (value or "").split(",") if t.strip()]


def join_teams(teams):
    return ", ".join(t.strip() for t in teams if t and t.strip())


def join_roles(roles):
    """Store roles in a fixed order, dropping unknown ones."""
    return ", ".join(r for r in ROLES if r in set(roles))


def roles_of(member):
    return set(split_teams(member["roles"])) if member else set()


def has_role(member, *roles):
    return bool(roles_of(member) & set(roles))


def is_student_mentor(m):
    """Mentors with a school grade are student mentors; adults have no grade."""
    return has_role(m, "mentor") and bool(m["grade"])


def role_label(m, role):
    return "student mentor" if role == "mentor" and is_student_mentor(m) else ROLE_LABELS.get(role, role)


@app.template_filter("roles")
def role_list(member):
    """A member's roles in ROLES order, for display."""
    mine = roles_of(member)
    return [r for r in ROLES if r in mine]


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


# ---------------------------------------------------------------- display helpers
def _clock(dt):
    return dt.strftime("%I:%M %p").lstrip("0")


@app.template_filter("clock")
def fmt_clock(hhmm):
    """'18:30' -> '6:30 PM'"""
    try:
        return _clock(datetime.strptime(hhmm, "%H:%M"))
    except (TypeError, ValueError):
        return hhmm or ""


@app.template_filter("when")
def fmt_when(event):
    """'Tue, Jan 12 · 6:00 PM – 9:00 PM'"""
    start = datetime.fromisoformat(event["starts_at"])
    out = f"{start:%a, %b} {start.day} · {_clock(start)}"
    if event["ends_at"]:
        out += f" – {_clock(datetime.fromisoformat(event['ends_at']))}"
    return out


@app.template_filter("day")
def fmt_day(iso):
    """'2027-01-09' -> 'Sat, Jan 9'"""
    d = date.fromisoformat(iso)
    return f"{d:%a, %b} {d.day}"


# ---------------------------------------------------------------- email
def send_mail(to, subject, body):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = env.MAIL_FROM
    msg["To"] = ", ".join(to) if isinstance(to, (list, tuple)) else to
    msg.set_content(body)

    if not env.SMTP_HOST:
        log.info("SMTP_HOST not set; email not sent:\n%s", msg)
        return True
    try:
        with smtplib.SMTP(env.SMTP_HOST, env.SMTP_PORT, timeout=10) as s:
            s.starttls()
            if env.SMTP_USER:
                s.login(env.SMTP_USER, env.SMTP_PASSWORD)
            s.send_message(msg)
        return True
    except Exception:
        log.exception("Failed to send email to %s", msg["To"])
        return False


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


# ---------------------------------------------------------------- auth
def real_member():
    """Whoever is signed in, ignoring any 'view as' preview."""
    if "real_me" not in g:
        mid = session.get("member_id")
        g.real_me = db().execute("SELECT * FROM members WHERE id = ?", (mid,)).fetchone() if mid else None
    return g.real_me


def lead_members():
    return [m for m in db().execute("SELECT * FROM members ORDER BY name") if has_role(m, "lead")]


def preview():
    """A captain's 'view as' mode: None, or (kind, label, member row).

    member / leadership keep the captain's own account but with only that role, so they
    can still RSVP as themselves. lead shows exactly what one subteam lead sees, using
    that lead's account, and is read-only.
    """
    real = real_member()
    view = session.get("view")
    if not view or not has_role(real, "captain"):
        return None
    if view in ("member", "leadership"):
        me = dict(real)
        me["roles"] = "" if view == "member" else "leadership"
        return (view, "a member" if view == "member" else "a leadership member", me)
    if view.startswith("lead:") and view[5:].isdigit():
        lead = db().execute("SELECT * FROM members WHERE id = ?", (int(view[5:]),)).fetchone()
        if lead is not None and has_role(lead, "lead"):
            return ("lead", lead["name"], lead)
    session.pop("view", None)
    return None


def current_member():
    """The member whose view is shown: the signed-in member, or who a captain is previewing."""
    if "me" not in g:
        p = preview()
        g.me = p[2] if p else real_member()
    return g.me


@app.before_request
def read_only_lead_preview():
    """Viewing as a subteam lead can't change anything on their behalf."""
    if request.method != "POST" or request.endpoint in ("view_as", "logout", "login", "google_login", "google_callback") \
            or request.path.startswith("/api/"):
        return None
    p = preview()
    if p and p[0] == "lead":
        flash(f"You're viewing as {p[1]}, which is read-only. Go back to captain view to make changes.")
        back = request.referrer or ""
        return redirect(back if back.startswith(request.host_url) else url_for("index"))
    return None


def require_role(*roles):
    def deco(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            me = current_member()
            if me is None:
                return redirect(url_for("login"))
            if roles and not has_role(me, *roles):
                abort(403)
            return view(*args, **kwargs)
        return wrapper
    return deco


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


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


# ---------------------------------------------------------------- sign-in
# Google sign-in (OpenID Connect, authorization-code flow). Set GOOGLE_CLIENT_ID and
# GOOGLE_CLIENT_SECRET to turn it on; then only Google accounts whose email is on the
# roster get in. Without them the app falls back to the old email-only sign-in, which
# doesn't check anything, so it's only for local testing (ALLOW_EMAIL_LOGIN=1 forces it on).
GOOGLE_ON = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)
EMAIL_LOGIN = not GOOGLE_ON or env.ALLOW_EMAIL_LOGIN
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
if not GOOGLE_ON:
    log.warning("Google sign-in is off (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not set); "
                "anyone can sign in as any roster email.")


def google_redirect_uri():
    path = url_for("google_callback")
    return PUBLIC_URL + path if PUBLIC_URL else url_for("google_callback", _external=True)


def google_exchange(code):
    """Trade the authorization code for Google's ID token claims (a dict)."""
    body = urllib.parse.urlencode({"code": code, "client_id": GOOGLE_CLIENT_ID,
                                   "client_secret": GOOGLE_CLIENT_SECRET,
                                   "redirect_uri": google_redirect_uri(),
                                   "grant_type": "authorization_code"}).encode()
    req = urllib.request.Request(GOOGLE_TOKEN_URL, data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=10) as res:
        id_token = json.load(res)["id_token"]
    # The token came straight from Google over TLS in exchange for our client secret,
    # so (per OpenID Connect Core 3.1.3.7) its claims can be read without checking the signature.
    payload = id_token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def google_claims_error(claims, nonce):
    """Why these ID token claims can't be trusted, or None if they're fine."""
    if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        return "issuer"
    aud = claims.get("aud")
    if aud != GOOGLE_CLIENT_ID and not (isinstance(aud, list) and GOOGLE_CLIENT_ID in aud):
        return "audience"
    if not nonce or claims.get("nonce") != nonce:
        return "nonce"
    if int(claims.get("exp", 0)) < datetime.now().timestamp():
        return "expired"
    if claims.get("email_verified") not in (True, "true"):
        return "unverified email"
    return None


def sign_in(member):
    session.clear()
    session.permanent = True
    session["member_id"] = member["id"]


@app.route("/login", methods=["GET", "POST"])
def login():
    """Sign in with Google (when configured), or with a roster email for local testing."""
    if request.method == "GET":
        return render_template("login.html", google_on=GOOGLE_ON, email_login=EMAIL_LOGIN)
    if not EMAIL_LOGIN:
        flash("Sign in with your Google account.")
        return redirect(url_for("login"))
    email = request.form.get("email", "").strip().lower()
    member = db().execute("SELECT * FROM members WHERE email = ?", (email,)).fetchone()
    if member is None:
        flash("That email isn't on the team roster. Ask a captain to add you.")
        return render_template("login.html", email=email, google_on=GOOGLE_ON, email_login=EMAIL_LOGIN), 403
    sign_in(member)
    return redirect(url_for("index"))


@app.get("/login/google")
def google_login():
    if not GOOGLE_ON:
        abort(404)
    session["google_state"] = secrets.token_urlsafe(24)
    session["google_nonce"] = secrets.token_urlsafe(24)
    return redirect(GOOGLE_AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": GOOGLE_CLIENT_ID, "redirect_uri": google_redirect_uri(), "response_type": "code",
        "scope": "openid email profile", "state": session["google_state"], "nonce": session["google_nonce"],
        "prompt": "select_account"}))


@app.get("/auth/google/callback")
def google_callback():
    if not GOOGLE_ON:
        abort(404)
    state, nonce = session.pop("google_state", None), session.pop("google_nonce", None)
    if request.args.get("error"):
        flash("Google sign-in was cancelled.")
        return redirect(url_for("login"))
    if not state or not secrets.compare_digest(request.args.get("state", ""), state) or not request.args.get("code"):
        flash("That sign-in link expired. Please try again.")
        return redirect(url_for("login"))
    try:
        claims = google_exchange(request.args["code"])
    except Exception:  # network trouble, a reused code, a bad secret...
        log.exception("Google token exchange failed")
        flash("Couldn't reach Google to finish signing in. Please try again.")
        return redirect(url_for("login"))
    problem = google_claims_error(claims, nonce)
    if problem:
        log.warning("Rejected Google ID token: %s", problem)
        flash("Google sign-in couldn't be verified. Please try again.")
        return redirect(url_for("login"))
    email = claims.get("email", "").strip().lower()
    member = db().execute("SELECT * FROM members WHERE email = ?", (email,)).fetchone()
    if member is None:
        flash(f"{email} isn't on the team roster. Sign in with the Google account for your roster email, "
              "or ask a captain to add you.")
        return redirect(url_for("login"))
    sign_in(member)
    return redirect(url_for("index"))


@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.post("/view")
def view_as():
    """Captains preview the app as a member, a leadership member, or a given subteam lead."""
    if not has_role(real_member(), "captain"):
        abort(403)
    kind = request.form.get("as", "")
    if kind in ("member", "leadership"):
        session["view"] = kind
    elif kind == "lead":
        lead_id = request.form.get("lead_id", "")
        if not any(str(m["id"]) == lead_id for m in lead_members()):
            flash("Pick a subteam lead to view as.")
            return redirect(request.referrer or url_for("index"))
        session["view"] = f"lead:{lead_id}"
    else:
        session.pop("view", None)
    return redirect(url_for("index"))


# ---------------------------------------------------------------- shared logic (HTML + API)
def can_see(me, event):
    return event["audience"] != "leadership" or has_role(me, *LEADERSHIP_ROLES)


def get_event(event_id):
    event = db().execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if event is None or not can_see(current_member(), event):
        abort(404)
    return event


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


def list_people():
    return db().execute("SELECT * FROM members ORDER BY name").fetchall()


# ---------------------------------------------------------------- important tasks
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


# ---------------------------------------------------------------- recurring excuses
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


# ---------------------------------------------------------------- team attendance history
# Short labels for the history grid, as on the team's attendance spreadsheet.
HISTORY_LABELS = {"present": "Present", "late": "Late", "absent": "Excused",
                  "late_unexcused": "Late (unex.)", "absent_unexcused": "Absent"}
# (key, label, marks that count toward it) - percentages are out of the events someone was marked for.
HISTORY_STATS = [("on_time", "On time", {"present"}),
                 ("attended", "Attendance", {"present", "late", "late_unexcused"}),
                 ("with_excused", "w/ Excused", {"present", "late", "late_unexcused", "absent"})]
HISTORY_EVENTS = {"all": "All events", "team": "Team events", "leadership": "Leadership meetings"}


def standing(m):
    """The spreadsheet's Status column: role for leadership / mentors, otherwise rookie by year."""
    if has_role(m, "mentor"):
        return "Student Mentor" if is_student_mentor(m) else "Mentor"
    if has_role(m, "captain"):
        return "Captain"
    if has_role(m, "leadership"):
        return "Leadership"
    if has_role(m, "lead"):
        return "Subteam Lead"
    if m["year"] == 1:
        return "Rookie"
    return "Confirmed Member" if m["year"] else ""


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


@app.get("/api-access")
@require_role()
def api_access():
    tokens = db().execute("SELECT * FROM api_tokens WHERE member_id = ? ORDER BY created_at DESC",
                          (current_member()["id"],)).fetchall()
    return render_template("api_access.html", tokens=tokens, new_token=session.pop("new_token", None),
                           active="api")


@app.get("/profile")
def profile():  # old link
    return redirect(url_for("api_access"))


@app.post("/profile/tokens")
@require_role()
def token_create():
    token = "ant_" + secrets.token_urlsafe(32)
    label = request.form.get("label", "").strip()[:60] or "MCP"
    db().execute("INSERT INTO api_tokens (member_id, token_hash, label, created_at) VALUES (?, ?, ?, ?)",
                 (current_member()["id"], hash_token(token), label, now()))
    db().commit()
    session["new_token"] = token  # shown once on the next page load
    return redirect(url_for("api_access"))


@app.post("/profile/tokens/<int:token_id>/delete")
@require_role()
def token_delete(token_id):
    db().execute("DELETE FROM api_tokens WHERE id = ? AND member_id = ?", (token_id, current_member()["id"]))
    db().commit()
    flash("Token revoked.")
    return redirect(url_for("api_access"))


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


# ---------------------------------------------------------------- captain: events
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


# ---------------------------------------------------------------- captain: members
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


# ---------------------------------------------------------------- JSON API (for MCP servers / scripts)
# Auth: "Authorization: Bearer <token>" with a token made on the API page (/api-access).
# Every endpoint is described in /api/openapi.json so each can become an MCP tool.
def api_error(status, message):
    return jsonify({"error": {"status": status, "message": message}}), status


@app.errorhandler(HTTPException)
def handle_http_error(e):
    if request.path.startswith("/api/"):
        return api_error(e.code, e.description)
    return e


def api_auth(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        row = db().execute(
            "SELECT m.*, t.id AS token_id FROM api_tokens t JOIN members m ON m.id = t.member_id "
            "WHERE t.token_hash = ?", (hash_token(token),)).fetchone() if token else None
        if row is None:
            return api_error(401, "Missing or invalid bearer token. Create one on the API page (/api-access).")
        db().execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (now(), row["token_id"]))
        db().commit()
        g.me = row
        return view(*args, **kwargs)
    return wrapper


def member_json(m):
    return {"id": m["id"], "name": m["name"], "email": m["email"], "subteams": split_teams(m["subteam"]),
            "roles": sorted(roles_of(m), key=ROLES.index), "drive_team": has_role(m, "drive"),
            "grade": m["grade"], "year": m["year"], "standing": standing(m)}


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


@app.get("/api/me")
@api_auth
def api_me():
    me = current_member()
    return jsonify({**member_json(me), "unread_announcements": unread_count(me)})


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


def roster_json(me, event, rows):
    return {**event_json(event), "roster": [
        {"member_id": r["id"], "name": r["name"], "subteams": split_teams(r["subteam"]),
         "plan": r["rsvp"] or "coming", "arrival": r["rsvp_arrival"] or None, "status": r["status"],
         "allowed_statuses": allowed_marks(r)} for r in rows]}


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


def announcement_json(a):
    return {"id": a["id"], "body": a["body"], "author": a["author"], "created_at": a["created_at"],
            "audience": a["audience"] or None}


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


def task_json(t):
    return {"id": t["id"], "title": t["title"], "details": t["details"], "due_on": t["due_on"],
            "created_by": t["created_by_name"], "created_at": t["created_at"], "done": t["done_at"] is not None,
            "done_at": t["done_at"], "point_people": t["people"], "point_groups": t["groups"],
            "progress": t["members"]}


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


@app.get("/api/people")
@api_auth
def api_people():
    return jsonify({"people": [member_json(m) for m in list_people()]})


def _op(summary, op_id, params=(), body=None, response="object"):
    op = {"summary": summary, "operationId": op_id, "security": [{"bearer": []}],
          "responses": {"200": {"description": "OK", "content": {"application/json": {
              "schema": {"$ref": f"#/components/schemas/{response}"} if response != "object" else {"type": "object"}}}},
              "401": {"$ref": "#/components/responses/Error"}, "404": {"$ref": "#/components/responses/Error"}}}
    if params:
        op["parameters"] = list(params)
    if body:
        op["requestBody"] = {"required": True, "content": {"application/json": {"schema": body}}}
        op["responses"]["400"] = {"$ref": "#/components/responses/Error"}
    return op


TASK_ID = {"name": "task_id", "in": "path", "required": True, "schema": {"type": "integer"}}
EVENT_ID = {"name": "event_id", "in": "path", "required": True, "schema": {"type": "integer"}}


@app.get("/api/openapi.json")
def api_openapi():
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Antares 6962 Member Dashboard API", "version": "1.0",
                 "description": "Team events, RSVPs, announcements and people. Authenticate with "
                                "'Authorization: Bearer <token>' (create a token on the API page, /api-access). "
                                "Times are local ISO 8601 (YYYY-MM-DDTHH:MM)."},
        "servers": [{"url": request.host_url.rstrip("/")}],
        "paths": {
            "/api/me": {"get": _op("Get the signed-in member's profile", "getMe", response="Member")},
            "/api/events": {"get": _op(
                "List all upcoming events the member can see", "listEvents")},
            "/api/events/{event_id}": {"get": _op("Get one event with the member's RSVP and attendance",
                                                  "getEvent", [EVENT_ID], response="Event")},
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
            "/api/people": {"get": _op("List everyone on the team with subteams and role", "listPeople")},
            "/api/attendance": {"get": _op(
                "Subteam leads and captains: the events on a day that they take attendance for, each with its "
                "roster, everyone's plan, current mark and allowed marks. Leads get their subteams at non-"
                "leadership events; captains get every event and the whole team (minus mentors).",
                "getAttendance", [{"name": "date", "in": "query", "schema": {"type": "string", "format": "date"},
                                   "description": "YYYY-MM-DD; defaults to today (team time zone)"}])},
            "/api/attendance/history": {"get": _op(
                "Subteam leads and captains: every event up to today and each person's mark at it, sorted by "
                "grade then first name. marks maps event id to a status ('' = expected but not marked; events "
                "that weren't for them are left out). stats gives count and percent of marked events for "
                "on_time (present), attended (present or late) and with_excused (also excused absences).",
                "getAttendanceHistory", [
                    {"name": "subteam", "in": "query", "schema": {"type": "string", "enum": SUBTEAMS}},
                    {"name": "events", "in": "query", "schema": {"type": "string", "enum": list(HISTORY_EVENTS)},
                     "description": "all (default), team (no leadership meetings) or leadership"}])},
            "/api/events/{event_id}/attendance": {"put": _op(
                "Mark attendance. Late / absent are excused; the _unexcused marks are not allowed for someone "
                "whose plan already says late / not_coming (see allowed_statuses).", "markAttendance", [EVENT_ID],
                body={"type": "object", "required": ["marks"], "properties": {"marks": {"type": "array", "items": {
                    "type": "object", "required": ["member_id", "status"], "properties": {
                        "member_id": {"type": "integer"}, "status": {"type": "string", "enum": STATUSES}}}}}})},
        },
        "components": {
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
            "responses": {"Error": {"description": "Error", "content": {"application/json": {"schema": {
                "type": "object", "properties": {"error": {"type": "object", "properties": {
                    "status": {"type": "integer"}, "message": {"type": "string"}}}}}}}}},
            "schemas": {
                "Announcement": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "body": {"type": "string"}, "author": {"type": ["string", "null"]},
                    "created_at": {"type": "string"},
                    "audience": {"type": ["string", "null"], "description": "Subteam, or null for everyone"}}},
                "Member": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "name": {"type": "string"}, "email": {"type": "string"},
                    "subteams": {"type": "array", "items": {"type": "string"}},
                    "roles": {"type": "array", "items": {"type": "string", "enum": ROLES},
                              "description": "Empty for a regular member"}, "drive_team": {"type": "boolean"}}},
                "Event": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "title": {"type": "string"},
                    "kind": {"type": "string", "enum": KINDS}, "starts_at": {"type": "string"},
                    "ends_at": {"type": ["string", "null"]}, "location": {"type": "string"},
                    "description": {"type": "string"}, "audience": {"type": "string", "enum": list(AUDIENCES)},
                    "series_id": {"type": ["string", "null"]},
                    "my_rsvp": {"type": ["object", "null"], "properties": {
                        "response": {"type": "string", "enum": list(RSVP)}, "reason": {"type": "string"},
                        "comment": {"type": "string"}, "arrival": {"type": "string"}},
                        "description": "null means coming (the default)"},
                    "my_attendance": {"type": ["string", "null"], "enum": STATUSES + [None]}}},
            },
        },
    }
    return jsonify(spec)


init_db()

import comp  # noqa: E402  the Comp section: /comp and /api/comp
comp.register(app)

if __name__ == "__main__":
    app.run(debug=True, port=env.PORT)
