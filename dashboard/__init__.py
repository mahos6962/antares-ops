"""The dashboard, one file per feature. Importing this package loads them all, which adds their pages and API to `app`.

A file only imports from files above it in this list, so there are no loops:
    core, roles, database, mail, api        shared by everything
    auth                                    sign-in, sessions, tokens and permissions
    events, attendance, plans, excuses,     one feature each: its rules, its pages, then its API
    event_admin, announcements, tasks,
    roster, history
    pages                                   pages that combine several features
"""
from . import event_admin, excuses, history, pages, plans, roster, tasks  # noqa: F401  these add the rest of the pages

# What sections outside this package (comp/) and the tests may use.
from .api import _op, api_error  # noqa: F401
from .auth import api_auth, current_member, hash_token, list_people, require_role  # noqa: F401
from .core import AUDIENCES, app, fmt_clock, now, to_int, today  # noqa: F401
from .database import connect, db, init_db  # noqa: F401
from .events import can_see, event_json, get_rsvp  # noqa: F401
from .excuses import apply_excuses_to_events  # noqa: F401
from .roles import LEADERSHIP_ROLES, has_role, is_student_mentor, standing  # noqa: F401
from env import SUBTEAMS  # noqa: F401
