"""What every JSON endpoint shares: the error format and the description at /api/openapi.json.

Each feature adds its own endpoints to API_PATHS, at the end of its file.
"""
from flask import jsonify, request
from werkzeug.exceptions import HTTPException

from .core import app, AUDIENCES, KINDS, RSVP, STATUSES
from .roles import ROLES

API_PATHS = {}  # "/api/...": its description, filled in by every feature


# Auth: "Authorization: Bearer <token>" with a token made on the API page (/api-access).
# Every endpoint is described in /api/openapi.json so each can become an MCP tool.
def api_error(status, message):
    return jsonify({"error": {"status": status, "message": message}}), status


@app.errorhandler(HTTPException)
def handle_http_error(e):
    if request.path.startswith("/api/"):
        return api_error(e.code, e.description)
    return e


def _op(summary, op_id, params=(), body=None, response="object"):
    op = {"summary": summary, "operationId": op_id, "security": [{"bearer": []}],
          "responses": {"200": {"description": "OK", "content": {"application/json": {
              "schema": {"$ref": f"#/components/schemas/{response}"} if response != "object" else {"type": "object"}}}},
              "401": {"$ref": "#/components/responses/Error"}, "404": {"$ref": "#/components/responses/Error"}}}
    if params:
        op["parameters"] = list(params)
    if body:
        op["requestBody"] = {"required": True, "content": {"application/json": {"schema": body}}}
        op["responses"]["400"] = {"$ref": "#/components/responses/Error"}
    return op


EVENT_ID = {"name": "event_id", "in": "path", "required": True, "schema": {"type": "integer"}}


@app.get("/api/openapi.json")
def api_openapi():
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Antares 6962 Member Dashboard API", "version": "1.0",
                 "description": "Team events, RSVPs, announcements and people. Authenticate with "
                                "'Authorization: Bearer <token>' (create a token on the API page, /api-access). "
                                "Times are local ISO 8601 (YYYY-MM-DDTHH:MM)."},
        "servers": [{"url": request.host_url.rstrip("/")}],
        "paths": API_PATHS,
        "components": {
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
            "responses": {"Error": {"description": "Error", "content": {"application/json": {"schema": {
                "type": "object", "properties": {"error": {"type": "object", "properties": {
                    "status": {"type": "integer"}, "message": {"type": "string"}}}}}}}}},
            "schemas": {
                "Announcement": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "body": {"type": "string"}, "author": {"type": ["string", "null"]},
                    "created_at": {"type": "string"},
                    "audience": {"type": ["string", "null"], "description": "Subteam, or null for everyone"}}},
                "Member": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "name": {"type": "string"}, "email": {"type": "string"},
                    "subteams": {"type": "array", "items": {"type": "string"}},
                    "roles": {"type": "array", "items": {"type": "string", "enum": ROLES},
                              "description": "Empty for a regular member"}, "drive_team": {"type": "boolean"}}},
                "Event": {"type": "object", "properties": {
                    "id": {"type": "integer"}, "title": {"type": "string"},
                    "kind": {"type": "string", "enum": KINDS}, "starts_at": {"type": "string"},
                    "ends_at": {"type": ["string", "null"]}, "location": {"type": "string"},
                    "description": {"type": "string"}, "audience": {"type": "string", "enum": list(AUDIENCES)},
                    "series_id": {"type": ["string", "null"]},
                    "my_rsvp": {"type": ["object", "null"], "properties": {
                        "response": {"type": "string", "enum": list(RSVP)}, "reason": {"type": "string"},
                        "comment": {"type": "string"}, "arrival": {"type": "string"}},
                        "description": "null means coming (the default)"},
                    "my_attendance": {"type": ["string", "null"], "enum": STATUSES + [None]}}},
            },
        },
    }
    return jsonify(spec)
