"""The command `coach dashboard` starts, and the server settings the pages insist on (D45).

Streamlit's defaults are wrong for health data: it listens on all network interfaces and sends
usage statistics. Command-line settings win over any config file, so these always apply.
"""

from __future__ import annotations

import sys
from pathlib import Path

DEFAULT_PORT = 8501
MAIN_SCRIPT = Path(__file__).with_name("main.py")
LOCAL_ADDRESSES = ("localhost", "127.0.0.1")
SERVER_SETTINGS = {
    "server.address": "localhost",
    "browser.gatherUsageStats": "false",
    "server.showEmailPrompt": "false",
    "client.toolbarMode": "viewer",
    "theme.base": "light",
    "theme.primaryColor": "#2a78d6",
    "server.fileWatcherType": "none",
}


def dashboard_command(port: int = DEFAULT_PORT) -> list[str]:
    settings = [f"--{name}={value}" for name, value in SERVER_SETTINGS.items()]
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(MAIN_SCRIPT),
        *settings,
        f"--server.port={port}",
    ]
