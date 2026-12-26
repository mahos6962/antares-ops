# Architecture

The dashboard is one Flask app that renders HTML on the server, stores data in SQLite, and runs under gunicorn in a single Docker container. There is no frontend build step.

```
Browser ------- HTML pages, session cookie --+
                                             +--> gunicorn (2 workers) --> Flask app --> SQLite (/data/attendance.db)
Script / MCP -- /api/*, bearer token --------+                               |
                                                                             +--> Google sign-in, SMTP (optional)
```

## Files

| Path | Contents |
| --- | --- |
| `app.py` | Starts everything: loads `dashboard/` and `comp/` and sets up the database |
| `dashboard/` | The backend, one file per feature (see [Backend](#backend)) |
| `comp/` | The Comp section, with its own pages, API and tables. See `comp/README.md`. |
| `tests/` | Run with `docker run --rm --entrypoint python memberdashboard -m unittest discover -s tests -t .` |
| `env.py` | Every environment variable the app reads, with defaults. Add new settings here and in `docker-compose.yml`. |
| `docker-compose.yml`, `.env.example` | Compose setup and a settings template |
| `templates/` | Jinja pages. Names starting with `_` are shared pieces. |
| `static/` | Logo, the `constellation.png` background shape, and `fonts/` (Josefin Sans for titles, Libre Franklin for text, with their licences) |
| `data/roster.csv` | Starting roster: name, email, standing, subteams, grade, year. Mounted read-only, not in the image. |
| `scripts/redeploy.sh` | Builds the image and replaces the container if the code, `.env` or `roster.csv` changed |
| `Dockerfile` | Python 3.12 image, non-root user, health check on `/healthz` |
| `backups/` | Manual database copies, not included in the image |

## Database

The schema is the `SCHEMA` string in `dashboard/database.py`. Comp's tables are in `comp/schema.py`.

| Table | One row per | Main columns |
| --- | --- | --- |
| `members` | person | `name`, `email` (unique), `subteam`, `roles`, `grade`, `year`, `announcements_seen_id` |
| `events` | event | `title`, `kind`, `starts_at`, `ends_at`, `location`, `description`, `audience`, `series_id` |
| `rsvps` | person per event | `response`, `reason`, `comment`, `arrival`, `updated_at`, `excuse_id` |
| `attendance` | person per event | `status`, `reason`, `comment`, `verified_by`, `updated_at` |
| `recurring_excuses` | standing excuse | `member_id`, `weekdays` (0 = Monday), `starts_on`, `ends_on`, `reason`, `comment`, `created_by`, `created_at` |
| `announcements` | post | `body`, `author_id`, `created_at`, `audience` (empty = everyone, otherwise a subteam) |
| `tasks` | important task | `title`, `details`, `due_on`, `created_by`, `created_at`, `done_at` (empty until everyone is done), `done_by` (whoever finished last) |
| `task_done` | point person who has done their part | `task_id`, `member_id`, `done_at` |
| `task_people` | individual point person per task | `task_id`, `member_id` |
| `task_groups` | group that is point for a task | `task_id`, `group_key` (`leadership`, `mentors` or a subteam). Members are looked up live. |
| `api_tokens` | API token | `member_id`, `token_hash`, `label`, `created_at`, `last_used_at` |
| `sessions` | signed-in browser | `id_hash`, `member_id`, `expires_at` |
| `removed_members` | removed email | `email`, so the roster import doesn't add them back |

Things to know:

- **`rsvps` is the plan and `attendance` is the result.** Everyone is assumed to be coming, so no `rsvps` row means "coming". Saying "not coming" also creates an `absent` attendance row.
- **Attendance statuses** are `present`, `late`, `absent`, `late_unexcused` and `absent_unexcused`. Plain `late` and `absent` count as excused.
- **`subteam` and `roles` are comma-separated lists** in one text column. Use `split_teams()` and `roles_of()` to read them.
- **Events in a weekly series** are separate rows that share a `series_id`.
- **Event times** are local ISO 8601 text in the team's time zone (`TEAM_TZ`), with no offset.
- **Deleting a member or event** also deletes its RSVPs and attendance.

### Startup

`init_db()` runs once when gunicorn loads the app. It migrates older databases, creates missing tables, and adds anyone in `roster.csv` who isn't a member yet. For existing members it only fills in a missing grade or year, so changes made on the Roster page are kept. Edit people there, not in the CSV.

To add a column, update both `SCHEMA` and `migrate()`.

## Backend

Each feature is one file in `dashboard/`, in the same order inside: its rules, its pages, its API endpoints, and how those are described in `/api/openapi.json`.

| File | Contents |
| --- | --- |
| `auth.py` | Sign-in (Google or email), sessions, "view as", API tokens, `@require_role` and `@api_auth` |
| `events.py`, `event_admin.py` | Who can see events and reading them; captains creating, editing and deleting them |
| `plans.py`, `excuses.py` | Coming, late or not coming; recurring excuses |
| `attendance.py`, `history.py` | Taking attendance, check-in and export; the history grid |
| `announcements.py`, `tasks.py` | Announcements; important tasks |
| `roster.py` | The Roster and People pages |
| `pages.py` | Pages that combine features (dashboard, attendance, one event), and what every template can use |
| `core.py`, `roles.py`, `database.py`, `mail.py`, `api.py` | Shared by all of them |

Files only import from files listed above them in `dashboard/__init__.py`, and a test checks there are no loops. To add a feature, make a new file and add it to that import. To add a way to sign in, change only `auth.py`.

Pages and API endpoints call the same shared functions, such as `set_rsvp()`, `mark_attendance()` and `create_announcement()`. Put new rules there so both stay consistent.

### Sign-in

- **Browser:** Google sign-in, matched to a roster email, then a session that lasts 30 days. The signed cookie holds a random ID and the `sessions` table holds its hash, so signing out or removing the member really ends it. `ALLOW_EMAIL_LOGIN=1` also allows email-only sign-in with no verification, for local testing. With neither, nobody can sign in.
- **API:** `Authorization: Bearer <token>`. People create tokens on the API page, and only a SHA-256 hash is stored.

### Roles

A person can have several roles. No roles means a regular member.

| Role | Can do |
| --- | --- |
| `captain` | Manage events, members and recurring excuses; mark anyone except mentors; preview the app as someone else |
| `lead` | Take attendance for their subteams, except at leadership meetings; receive their excuse emails; everything `leadership` can do |
| `leadership` | See leadership-only events, view the Roster, post announcements, create tasks |
| `mentor` | Check themselves in, create tasks |
| `strategy`, `drive` | No extra permissions; Drive Team is listed separately on event pages |

`@require_role(...)` protects pages. API endpoints use `@api_auth` plus checks inside the function. `can_see()` and `can_mark()` decide access to a particular event or person.

### API

`GET /api/openapi.json` describes every endpoint and needs no token. The API covers the current user, events, RSVPs, attendance and its history, announcements, tasks, people and recurring excuses. Creating events and editing the roster are only available in the web pages. Errors are JSON: `{"error": {"status": 400, "message": "..."}}`.

## Frontend

Every page extends `templates/base.html`, which holds the layout, navigation, all shared CSS and the theme variables (navy and yellow, dark only). JavaScript is small and inline, for things like search filters, opening forms and saving roster edits.

| Page | Template | Who sees it |
| --- | --- | --- |
| `/` | `dashboard.html` | Everyone |
| `/announcements` | `announcements.html` | Everyone |
| `/tasks/completed` | `tasks_completed.html` | Everyone (finished tasks they were part of; captains see all) |
| `/events/<id>` | `event.html` | Everyone who can see the event |
| `/events/new`, `/events/<id>/edit` | `event_form.html` | Captains |
| `/attendance` | `attendance.html` | Captains and leads |
| `/attendance/history` | `history.html` | Captains and leads |
| `/roster` | `members.html` | Captains, leadership and leads; only captains can edit |
| `/people` | `people.html` | Members without a leadership role |
| `/api-access` | `api_access.html` | Everyone |
| `/login` | `login.html` | Signed-out visitors |

On wide screens, announcements appear beside the dashboard and history beside attendance. The dashboard also shows important tasks to their point people (on narrow screens, above the events). Captains and leads get a panel for taking today's attendance from 1500px, which replaces the Attendance tab at that size. On narrow screens they are separate tabs. The layouts share the `_announcements.html`, `_history.html` and `_take.html` pieces.
