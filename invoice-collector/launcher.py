"""Entry point.

    pythonw launcher.py            open the app (starts the local server if needed)
    pythonw launcher.py --collect  collect in the background, no window (scheduled task)
"""

from __future__ import annotations

import socket
import sys
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from invoice_collector import config  # noqa: E402

URL = f"http://127.0.0.1:{config.PORT}/"


def _log_to_file() -> None:
    # pythonw has no console: keep output in a log file.
    log = open(config.data_dir() / "app.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log


def server_running() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", config.PORT)) == 0


def main() -> None:
    if sys.executable.lower().endswith("pythonw.exe"):
        _log_to_file()

    if "--collect" in sys.argv:
        if server_running():
            # The app is open: let it run the collection so the screen updates.
            import requests

            requests.post(URL + "api/collect", json={}, headers={"X-App": "1"}, timeout=10)
            return
        from invoice_collector import collector

        collector.run(interactive=False)
        return

    if server_running():
        webbrowser.open(URL)
        return

    import threading

    from invoice_collector import server

    def open_when_ready():
        for _ in range(50):
            if server_running():
                webbrowser.open(URL)
                return
            time.sleep(0.2)

    threading.Thread(target=open_when_ready, daemon=True).start()
    server.serve()


if __name__ == "__main__":
    main()
