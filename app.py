"""Antares 6962 Member Dashboard. This only starts it: the features are in dashboard/, competitions in comp/.

Only people on the team roster (data/roster.csv, plus anyone a captain adds) can
sign in; their name, subteam(s) and roles come from the roster. Members see
upcoming events and can excuse themselves (their subteam lead is emailed).
Leads verify who was present. Captains manage events and members. Mentors and
the drive team are tracked as separate groups. Some events are leadership-only.
"""
import comp
import env
from dashboard import SUBTEAMS, app, connect, hash_token, init_db, now, standing, today  # noqa: F401  (gunicorn runs app; tests use the rest)

init_db()
comp.register(app)  # the Comp section: /comp and /api/comp

if __name__ == "__main__":
    app.run(debug=True, port=env.PORT)
