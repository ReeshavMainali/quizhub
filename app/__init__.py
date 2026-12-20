import hmac
import os
import secrets
from flask import Flask, abort, request, session
from .extensions import db, socketio


def _load_or_create_secret_key(instance_path):
    env_key = os.environ.get("QUIZHUB_SECRET_KEY")
    if env_key:
        return env_key
    key_path = os.path.join(instance_path, ".secret_key")
    if os.path.exists(key_path):
        with open(key_path, "r", encoding="utf-8") as f:
            stored = f.read().strip()
            if stored:
                return stored
    generated = secrets.token_hex(32)
    with open(key_path, "w", encoding="utf-8") as f:
        f.write(generated)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return generated


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)

    os.makedirs(app.instance_path, exist_ok=True)
    upload_dir = os.path.join(app.root_path, "static", "uploads")
    os.makedirs(upload_dir, exist_ok=True)

    app.config.update(
        SECRET_KEY=_load_or_create_secret_key(app.instance_path),
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{os.path.join(app.instance_path, 'quizhub.db')}",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        UPLOAD_FOLDER=upload_dir,
        MAX_CONTENT_LENGTH=25 * 1024 * 1024,  # 25MB cap on uploads (images/audio for AV rounds)
        CSRF_ENABLED=True,
    )

    if test_config:
        app.config.update(test_config)
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    def _get_csrf_token():
        token = session.get("_csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf_token"] = token
        return token

    @app.context_processor
    def inject_csrf():
        return {"csrf_token": _get_csrf_token}

    @app.before_request
    def check_csrf():
        if not app.config.get("CSRF_ENABLED", True):
            return
        if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return
        if request.path.startswith("/socket.io"):
            return
        expected = session.get("_csrf_token")
        submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not expected or not submitted or not hmac.compare_digest(expected, submitted):
            abort(400, description="Invalid or missing CSRF token.")

    from . import models  # noqa: F401  (ensure models are registered before create_all)
    # Import the event handlers before init_app so they are queued on the
    # extension and replayed onto every Socket.IO server this factory creates.
    # Registering them after init_app only attaches them to the first app.
    from . import sockets  # noqa: F401

    db.init_app(app)
    socketio.init_app(app)

    with app.app_context():
        db.create_all()
        from sqlalchemy import inspect, text

        team_columns = {c["name"] for c in inspect(db.engine).get_columns("teams")}
        if "avatar_filename" not in team_columns:
            with db.engine.begin() as conn:
                conn.execute(text("ALTER TABLE teams ADD COLUMN avatar_filename VARCHAR(255)"))

    from .routes import bp as routes_bp
    app.register_blueprint(routes_bp)

    return app
