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

Then open http://localhost:8000. The script builds the image, creates `.env` with a random `SECRET_KEY` if there isn't one, and starts the container. Run it again after changing code or `.env`. Set `PORT` to use a different port: `PORT=9000 bash scripts/redeploy.sh`.

Data is stored in the Docker volume `memberdashboard-data`, so it survives rebuilds.

### With Docker Compose

Instead of the script, you can copy `.env.example` to `.env`, set `SECRET_KEY`, and run:

```bash
docker compose up -d --build
```

Set `HOST_PORT` in `.env` to use a different port. Both methods use the same container name and data volume, so pick one per machine. If the script already created the container, run `docker rm -f memberdashboard` before switching; the data stays in the volume.

## Configure it

Settings are environment variables, usually set in `.env`. `env.py` lists them all with their defaults, and `docker-compose.yml` passes them to the container. The main ones:

| Setting | Purpose |
| --- | --- |
| `SECRET_KEY` | Signs login sessions. Keep it private. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Turn on Google sign-in. |
| `PUBLIC_URL` | The site's public address, used for the Google sign-in redirect. |
| `ALLOW_EMAIL_LOGIN` | `1` keeps email-only sign-in available alongside Google. For testing only. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM` | Send email. Without `SMTP_HOST`, emails are only written to the log. |
| `CAPTAIN_EMAILS` | Captains' emails, comma-separated. Set this so someone has captain access. |
| `TBA_API_KEY` | Match schedules and results from The Blue Alliance. A free Read API key from your account page there. |
| `SUBTEAMS`, `TEAM_TZ` | Optional. Override the team defaults in `env.py`. |

> **Set up Google sign-in before other people can reach the app.** Without it, anyone can sign in as anyone on the roster, including captains, just by typing their email.

`.env`, `data/roster.csv` and `backups/` contain secrets or personal information. Don't publish them.

See [ARCHITECTURE.md](ARCHITECTURE.md) for how the code works.
