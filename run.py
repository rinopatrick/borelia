#!/usr/bin/env python3
"""Borelia — quick start script."""
import os
import subprocess
import sys


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("❌ Python 3.11+ is required.")
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    port = sys.argv[1] if len(sys.argv) > 1 else "8000"
    host = os.getenv("BORELIA_HOST", "127.0.0.1")
    print(f"🚀 Starting Borelia on http://{host}:{port}")
    subprocess.run([
        sys.executable, "-m", "uvicorn",
        "backend.main:app",
        "--host", host,
        "--port", port,
        "--reload",
    ])


if __name__ == "__main__":
    main()
