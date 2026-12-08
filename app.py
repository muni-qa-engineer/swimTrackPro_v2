"""SwimTrackPro Flask application entry point using pooled DB connections and repository layers."""

from datetime import timedelta
import os
import time
from flask import Flask, flash, jsonify, redirect, request, session, url_for

from core.config import Config
from core.db import get_compat_pg_connection, release_request_db
from repositories import notice_repo
from routes.api_v1 import api_v1_bp, get_notice_identity
from services.demo_service import is_demo_session
from services.promotion_service import get_active_promotion
from swimtrackpro.routes.authentication import register_authentication_routes
from swimtrackpro.routes.bookings import register_bookings_routes
from swimtrackpro.routes.dashboard import register_dashboard_routes
from swimtrackpro.routes.deletions import register_deletions_routes
from swimtrackpro.routes.general import register_general_routes
from swimtrackpro.routes.makeup import register_makeup_routes
from swimtrackpro.routes.pages import register_page_routes
from swimtrackpro.routes.payments import register_payments_routes
from swimtrackpro.routes.swimmers import register_swimmer_routes
from swimtrackpro.runtime import configure as configure_runtime


def create_app():
    application = Flask(__name__)
    application.secret_key = Config.SECRET_KEY
    application.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=Config.PERMANENT_SESSION_DAYS)
    application.config["SESSION_REFRESH_EACH_REQUEST"] = True
    application.config["SESSION_COOKIE_NAME"] = Config.SESSION_COOKIE_NAME
    application.config["SESSION_COOKIE_HTTPONLY"] = Config.SESSION_COOKIE_HTTPONLY
    application.config["SESSION_COOKIE_SAMESITE"] = Config.SESSION_COOKIE_SAMESITE
    application.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB upload guard

    try:
        from flask_compress import Compress
        Compress(application)
    except ImportError:
        pass

    configure_runtime(get_pg_connection=get_compat_pg_connection)
    application.teardown_appcontext(release_request_db)

    @application.before_request
    def enforce_sliding_inactivity_session():
        """Expire authenticated sessions after 5 days (120h) of inactivity; slide window on activity."""
        if request.path.startswith("/static/") or request.path in ("/healthz", "/api/v1/health", "/service-worker.js", "/favicon.ico"):
            return None
        if "user_name" not in session:
            return None

        now_ts = int(time.time())
        idle_limit = max(int(Config.PERMANENT_SESSION_DAYS), 1) * 86400
        last_act = session.get("last_activity")
        if last_act is not None:
            try:
                if (now_ts - int(last_act)) >= idle_limit:
                    session.clear()
                    if request.path.startswith("/api/") or request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
                        return jsonify({"success": False, "error": "Session expired due to inactivity. Please log in again."}), 401
                    flash("Your session expired after 5 days of inactivity. Please log in again.", "warning")
                    return None
            except (TypeError, ValueError):
                pass

        if last_act is None or (now_ts - int(last_act)) >= 60:
            session["last_activity"] = now_ts
        return None

    @application.before_request
    def guard_demo_mode_writes():
        """Keep Swimmer Demo Mode strictly read-only so demo exploration never writes to Postgres."""
        if not is_demo_session() or request.method in ("GET", "HEAD", "OPTIONS"):
            return None
        allowed_demo_writes = {
            "/logout",
            "/demo/exit",
            "/demo/swimmer",
            "/login",
            "/api/complete_tour",
            "/api/pricing/quote",
            "/api/v1/pricing/quote",
            "/api/v1/slots/available",
            "/api/v1/slots/check-conflict",
            "/api/v1/notices/mark-read",
        }
        if request.path in allowed_demo_writes:
            return None
        msg = "Demo Mode is read-only. Exit Demo and sign in with your mobile number to save changes."
        if request.path.startswith("/api/") or request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"success": False, "demo_mode": True, "error": msg, "message": msg}), 403
        flash(msg, "info")
        return redirect(request.referrer or url_for("index"))

    @application.context_processor
    def inject_global_context():
        promo = get_active_promotion()
        role, _ut, ident, trainer_usernames = get_notice_identity()
        notice_ctx = (
            notice_repo.get_notices_for_user(role, ident, trainer_usernames=trainer_usernames)
            if role and ident
            else {"unread_notices_count": 0, "all_notices": []}
        )
        return {
            "active_promotion": promo,
            "unread_notices_count": notice_ctx["unread_notices_count"],
            "all_notices": notice_ctx["all_notices"],
            "current_id_number": session.get("id_number", ""),
        }

    @application.after_request
    def apply_cache_headers(response):
        if request.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=604800")
        elif "text/html" in (response.content_type or ""):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    application.register_blueprint(api_v1_bp)
    register_dashboard_routes(application)
    register_authentication_routes(application)
    register_page_routes(application)
    register_swimmer_routes(application)
    register_payments_routes(application)
    register_bookings_routes(application)
    register_deletions_routes(application)
    register_makeup_routes(application)
    register_general_routes(application)

    @application.errorhandler(404)
    def handle_404(_err):
        if request.path.startswith("/api/") or request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"success": False, "error": "Resource not found."}), 404
        return redirect(url_for("index"))

    @application.errorhandler(500)
    def handle_500(err):
        if request.path.startswith("/api/") or request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"success": False, "error": "Internal server error."}), 500
        return jsonify({"error": f"Server error: {err}"}), 500

    return application


app = create_app()
get_pg_connection = get_compat_pg_connection


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5001))
    app.run(host="0.0.0.0", port=port, debug=os.getenv("FLASK_DEBUG", "false").lower() == "true")
