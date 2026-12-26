"""Every setting the app reads from environment variables, in one place.

Set them in docker-compose.yml or .env (see .env.example). A blank value counts
as not set, so compose can pass optional settings through as empty strings.
Nothing else in the app should read os.environ.
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def text(name, default=""):
    return os.environ.get(name, "").strip() or default


def items(name, default):
    """A comma-separated list."""
    return [x.strip() for x in text(name, default).split(",") if x.strip()]


# --- Core
SECRET_KEY = text("SECRET_KEY")                  # signs login sessions. Required: the app won't start without it
PORT = int(text("PORT", "8000"))                 # only for `python app.py`; gunicorn's is in the Dockerfile
DB_PATH = text("DB_PATH", os.path.join(BASE_DIR, "instance", "attendance.db"))
SEED_DIR = text("SEED_DIR", os.path.join(BASE_DIR, "data"))  # folder holding roster.csv

# --- Team
CAPTAIN_EMAILS = {e.lower() for e in items("CAPTAIN_EMAILS", "")}  # set in .env, so real emails stay out of git
SUBTEAMS = items("SUBTEAMS", "MarBizReach,Design,Fabrication,Build,Code,Electronics")
TEAM_TZ = text("TEAM_TZ", "America/Los_Angeles")

# --- Sign-in
PUBLIC_URL = text("PUBLIC_URL").rstrip("/")  # e.g. https://dashboard.example.org
GOOGLE_CLIENT_ID = text("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = text("GOOGLE_CLIENT_SECRET")
ALLOW_EMAIL_LOGIN = text("ALLOW_EMAIL_LOGIN") == "1"  # unverified; for testing only

# --- Email (without SMTP_HOST, emails are only logged)
SMTP_HOST = text("SMTP_HOST")
SMTP_PORT = int(text("SMTP_PORT", "587"))
SMTP_USER = text("SMTP_USER")
SMTP_PASSWORD = text("SMTP_PASSWORD")
MAIL_FROM = text("MAIL_FROM", "dashboard@localhost")

# --- The Blue Alliance (without a key, matches are only what people type in)
TBA_API_KEY = text("TBA_API_KEY")  # a Read API key from thebluealliance.com/account
