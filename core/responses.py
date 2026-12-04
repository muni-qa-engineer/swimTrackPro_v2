"""Consistent JSON API response envelopes and request payload parsing."""

from flask import jsonify, request


def get_payload():
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    if request.form:
        return request.form
    return request.args


def api_ok(data=None, message=None, status=200, **extra):
    body = {"success": True, "data": data, "error": None}
    if message:
        body["message"] = message
    if extra:
        body.update(extra)
    return jsonify(body), status


def api_error(message, status=400, code=None, **extra):
    body = {"success": False, "data": None, "error": message}
    if code:
        body["code"] = code
    if extra:
        body.update(extra)
    return jsonify(body), status
