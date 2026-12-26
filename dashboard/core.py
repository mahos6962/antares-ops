"""The Flask app object, and the lists, dates and labels every feature shares. Imports no other part of the dashboard."""
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Flask

import env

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

AUDIENCES = {"all": "Everyone", "leadership": "Leadership only"}
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

if not env.SECRET_KEY:  # no default: anyone who knows the key can sign in as anyone
    raise SystemExit("SECRET_KEY is not set, so the app won't start. Make one with: openssl rand -hex 32")

app = Flask(__name__, root_path=env.BASE_DIR)  # templates/ and static/ are beside app.py
app.secret_key = env.SECRET_KEY
# HTTPS is handled by the proxy in front (nginx, Cloudflare), so PUBLIC_URL says whether people use it.
# Then browsers only send the cookie over HTTPS. Left blank for development, plain http works.
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=env.PUBLIC_URL.lower().startswith("https://"),
                  PERMANENT_SESSION_LIFETIME=timedelta(days=180))
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("dashboard")
if env.GOOGLE_CLIENT_ID and not app.config["SESSION_COOKIE_SECURE"]:
    log.warning("PUBLIC_URL doesn't start with https://, so the session cookie isn't marked Secure. Set it in production.")


def to_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def now():
    return datetime.now(TEAM_TZ).replace(tzinfo=None).isoformat(timespec="seconds")


def today():
    return datetime.now(TEAM_TZ).date()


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
