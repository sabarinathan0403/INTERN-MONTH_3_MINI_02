"""Flask application factory and entrypoint for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import logging

from flask import Flask, jsonify, render_template, request

from config import Config
from db import apply_migrations, close_db
from routes.api import api_bp
from routes.auth import auth_bp
from routes.main import main_bp
from security import get_csrf_token, load_current_user, verify_csrf_request
from seed import seed_database


def create_app(config_class: type[Config] = Config, auto_seed: bool = True) -> Flask:
    """Create and configure the Flask application."""
    app = Flask(__name__)
    app.config.from_object(config_class)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    apply_migrations(app.config["DATABASE_PATH"])
    if auto_seed and not app.config.get("TESTING", False):
        seed_database(app.config["DATABASE_PATH"])

    app.teardown_appcontext(close_db)
    app.before_request(load_current_user)
    app.before_request(verify_csrf_request)
    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.jinja_env.globals["project_title"] = app.config["PROJECT_TITLE"]

    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp)

    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    def _render_error(status_code: int, title: str, message: str):
        if request.path.startswith("/api/"):
            return jsonify({"error": message, "code": f"HTTP_{status_code}"}), status_code
        return render_template(
            "error.html",
            status_code=status_code,
            error_title=title,
            error_message=message,
        ), status_code

    @app.errorhandler(400)
    def handle_400(err):
        return _render_error(400, "Invalid Request", getattr(err, "description", "Malformed request."))

    @app.errorhandler(403)
    def handle_403(err):
        return _render_error(
            403,
            "Access Restricted",
            getattr(err, "description", "You are not authorized to access this resource."),
        )

    @app.errorhandler(404)
    def handle_404(_err):
        return _render_error(404, "Page Not Found", "The requested workshop route or record does not exist.")

    @app.errorhandler(409)
    def handle_409(err):
        return _render_error(409, "Conflict Detected", getattr(err, "description", "A concurrent update conflict occurred."))

    @app.errorhandler(500)
    def handle_500(err):
        app.logger.exception("Unhandled server exception: %s", err)
        return _render_error(500, "Service Interruption", "An unexpected internal error occurred. No sensitive details were exposed.")

     return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=app.config["PORT"], debug=app.config["FLASK_ENV"] == "development", threaded=True)