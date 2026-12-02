import os
from app import create_app
from app.extensions import socketio

app = create_app()

if __name__ == "__main__":
    # Default to localhost so the host control panel and answers aren't exposed
    # on public/shared WiFi. Set QUIZHUB_HOST=0.0.0.0 if you intentionally want
    # another device on a trusted network to reach /display.
    host = os.environ.get("QUIZHUB_HOST", "127.0.0.1")
    port = int(os.environ.get("QUIZHUB_PORT", "5000"))
    debug = os.environ.get("QUIZHUB_DEBUG", "").lower() in ("1", "true", "yes")
    socketio.run(app, host=host, port=port, debug=debug, allow_unsafe_werkzeug=True)
