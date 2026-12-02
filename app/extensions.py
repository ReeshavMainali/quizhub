import os
from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO

db = SQLAlchemy()

# Default to same-origin (None) to prevent Cross-Site WebSocket Hijacking.
# Set QUIZHUB_CORS_ORIGINS (comma-separated or "*") to override if needed.
_cors_env = os.environ.get("QUIZHUB_CORS_ORIGINS")
_cors_allowed = (
    "*" if _cors_env == "*"
    else [o.strip() for o in _cors_env.split(",") if o.strip()]
    if _cors_env
    else None
)

socketio = SocketIO(async_mode="threading", cors_allowed_origins=_cors_allowed)
