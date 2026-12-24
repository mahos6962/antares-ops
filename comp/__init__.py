"""The Comp section: everything for competitions, at /comp and /api/comp.

It lives beside the rest of the app and never changes it. app.py turns it on with
comp.register(app); see comp/README.md.
"""
import sys

from flask import url_for

from . import host



def edit_url(event_id):
    """Where to edit an event that belongs to a competition, or None for any other event."""
    from . import logic
    comp_id = logic.edit_id(event_id)
    return url_for("comp.edit", comp_id=comp_id) if comp_id else None


def register(app):
    host.main = sys.modules[app.import_name]  # app.py, fully loaded by the time it calls this
    from . import api, pages, schema
    schema.create(host.main)
    app.register_blueprint(pages.bp)
    app.register_blueprint(api.bp)
