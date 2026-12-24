"""Restrict the optional Osmo Client server to this picker's read-only API."""
import hmac
import json
import os
from pathlib import Path
import sys
import threading
from urllib.parse import urlsplit

GET = {"/api/cameras", "/api/status", "/api/media", "/api/media/thumb", "/api/media/file"}
POST = {"/api/cameras/connect", "/api/cameras/scan", "/api/media/mode/on",
        "/api/media/mode/off", "/api/media/refresh", "/api/link/off"}


def protect_handler(base, secret):
    class Protected(base):
        def allowed(self, paths):
            return (self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                    and hmac.compare_digest(self.headers.get("X-Media-Picker-Token", "").encode(), secret.encode())
                    and urlsplit(self.path).path in paths)

        def do_GET(self):
            if self.allowed(GET):
                super().do_GET()
            else:
                self.send_error(403)

        def do_POST(self):
            if self.allowed(POST):
                super().do_POST()
            else:
                self.send_error(403)

        def log_message(self, *args):
            pass
    return Protected


def main():
    engine = Path(sys.argv[1]).resolve()
    ready = Path(os.environ.pop("PICKER_DJI_READY"))
    secret = os.environ.pop("PICKER_DJI_TOKEN")
    sys.path.insert(0, str(engine))
    os.chdir(engine)
    from client import server
    import osmo_client

    original = server._Server
    class PrivateServer(original):
        def __init__(self, address, handler):
            super().__init__(address, protect_handler(handler, secret))
            temp = ready.with_suffix(".tmp")
            temp.write_text(json.dumps({"port": self.server_port}))
            os.replace(temp, ready)
    server._Server = PrivateServer

    if sys.platform.startswith("linux"):
        parent = os.getppid()
        def watchdog():
            import signal
            import time
            while os.getppid() == parent:
                time.sleep(2)
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=watchdog, daemon=True).start()
    sys.argv = ["osmo_client.py", "--port", "0", "--off", "--no-browser",
                "--no-delete", "--downloads", str(ready.parent / "unused")]
    osmo_client.main()


if __name__ == "__main__":
    main()
