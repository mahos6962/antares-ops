"""Who is what: roles and subteams, and how they're stored and shown."""
from .core import app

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
