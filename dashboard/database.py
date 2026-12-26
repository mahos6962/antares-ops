"""The database: tables, connections, moving older databases forward, and the first import of the roster.

To add a column, change both SCHEMA and migrate().
"""
import csv
import os
import sqlite3

from flask import g

from env import CAPTAIN_EMAILS, DB_PATH, SEED_DIR
from .core import app, log, to_int
from .roles import join_roles, join_teams, split_roles, split_teams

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
CREATE TABLE IF NOT EXISTS sessions (          -- browsers that are signed in; signing out deletes the row
    id_hash    TEXT PRIMARY KEY,       -- only the hash, so a copy of the database can't sign anyone in
    member_id  INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL        -- Unix seconds
);
CREATE INDEX IF NOT EXISTS sessions_member ON sessions (member_id);
"""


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
