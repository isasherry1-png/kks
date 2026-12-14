"""Launcher script for KKS Technologies Attandance Calulator."""

import os
import webbrowser
from threading import Timer

import uvicorn

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    if host in ("127.0.0.1", "localhost"):
        Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    uvicorn.run("app.main:app", host=host, port=port, reload=False)
