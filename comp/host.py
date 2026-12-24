"""The dashboard package, for its shared helpers (db, roles, sign-in...). Set by comp.register().

Importing it directly would be circular, because the dashboard asks comp which events are competitions.
"""
main = None
