# Antares 6962 Member Dashboard

A web app for FRC team Antares 6962 that replaces the attendance spreadsheet.

- **Members** see upcoming events and announcements, and say if they'll be late or can't come. Their subteam lead gets an email.
- **Subteam leads** take attendance for their subteams and see the team's attendance history.
- **Captains** manage events, the roster and recurring excuses, and take attendance for anyone except mentors.
- **Mentors** check themselves in.
- **Leadership and mentors** create important tasks, which show up on the dashboards of the people responsible.
- **Scripts and AI tools** can use the JSON API with a personal token.

Only people on the team roster can sign in.

## Run it

You need Docker and bash (Git Bash works on Windows).

```bash
bash scripts/redeploy.sh
```

Then open http://localhost:8000. To sign in, set up Google sign-in, or for local testing add `ALLOW_EMAIL_LOGIN=1` to `.env` and run the script again (see [Configure it](#configure-it)).

The script builds the image, saves a random `SECRET_KEY` in `.env` if there isn't one yet, and starts the container. Run it again after changing code, `.env` or `data/roster.csv`. Set `PORT` to use a different port: `PORT=9000 bash scripts/redeploy.sh`.

Data is stored in the Docker volume `memberdashboard-data`, so it survives rebuilds.

The starting roster is `data/roster.csv`. It isn't built into the image: both ways of running mount the `data/` folder read-only. A new setup needs it, because only people on the roster can sign in. The app reads it when it starts and adds anyone new.

### With Docker Compose

Instead of the script, you can copy `.env.example` to `.env`, set `SECRET_KEY`, and run:

```bash
docker compose up -d --build
```

After changing only `data/roster.csv`, run `docker compose restart`.

Set `HOST_PORT` in `.env` to use a different port. Compose only opens it on this machine, so for other people to reach the app, run an HTTPS proxy (nginx, Cloudflare Tunnel) on the same machine. Both methods use the same container name and data volume, so pick one per machine. If the script already created the container, run `docker rm -f memberdashboard` before switching; the data stays in the volume.

## Configure it

Settings are environment variables, usually set in `.env`. `env.py` lists them all with their defaults, and `docker-compose.yml` passes them to the container. The main ones:

| Setting | Purpose |
| --- | --- |
| `SECRET_KEY` | Required: the app won't start without it. Signs the session cookie. Keep it private. Changing it signs everyone out. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Turn on Google sign-in. |
| `PUBLIC_URL` | The site's public address, used for the Google sign-in redirect. If it starts with `https://`, browsers only send the session cookie over HTTPS. |
| `ALLOW_EMAIL_LOGIN` | `1` lets anyone sign in by typing a roster email, with no check, even if Google is on. For local testing only. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM` | Send email. Without `SMTP_HOST`, emails are only written to the log. |
| `CAPTAIN_EMAILS` | Captains' emails, comma-separated. Set this so someone has captain access. |
| `TBA_API_KEY` | Match schedules and results from The Blue Alliance. A free Read API key from your account page there. |
| `SUBTEAMS`, `TEAM_TZ` | Optional. Override the team defaults in `env.py`. |

> **Set up Google sign-in before other people can reach the app.** Without it, nobody can sign in unless `ALLOW_EMAIL_LOGIN=1`, and that lets anyone sign in as anyone on the roster, including captains, just by typing their email. Never set it where other people can reach the app. API tokens work either way.

`.env`, `data/roster.csv` and `backups/` contain secrets or personal information. Don't publish them.

See [ARCHITECTURE.md](ARCHITECTURE.md) for how the code works.
