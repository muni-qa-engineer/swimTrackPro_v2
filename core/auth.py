"""Role-based access decorators supporting both HTML redirects and JSON API responses."""

from functools import wraps
from flask import flash, jsonify, redirect, request, session, url_for


def _wants_json():
    return (
        request.path.startswith("/api/")
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.is_json
    )


def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_name" not in session:
            if _wants_json():
                return jsonify({"success": False, "error": "Authentication required."}), 401
            return redirect(url_for("index"))
        return view(*args, **kwargs)

    return wrapped_view


def trainer_required(message="Only trainer can perform this action."):
    def decorator(view):
        @wraps(view)
        def wrapped_view(*args, **kwargs):
            if "user_name" not in session:
                if _wants_json():
                    return jsonify({"success": False, "error": "Authentication required."}), 401
                return redirect(url_for("index"))
            if session.get("role") != "trainer":
                if _wants_json():
                    return jsonify({"success": False, "error": message}), 403
                flash(message, "danger")
                return redirect(url_for("index"))
            return view(*args, **kwargs)

        return wrapped_view

    return decorator


def admin_required(message="Only admin can perform this action."):
    def decorator(view):
        @wraps(view)
        def wrapped_view(*args, **kwargs):
            if "user_name" not in session:
                if _wants_json():
                    return jsonify({"success": False, "error": "Authentication required."}), 401
                return redirect(url_for("index"))
            if session.get("role") != "admin":
                if _wants_json():
                    return jsonify({"success": False, "error": message}), 403
                flash(message, "danger")
                return redirect(url_for("index"))
            return view(*args, **kwargs)

        return wrapped_view

    return decorator
