"""Opt-in real-browser contract: BORELIA_BROWSER_E2E=1 python -m pytest -q <this file>."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

from backend.main import SessionLocal, app
from backend.models import AuditLog, WellMember
from test_crosswell_preview_api import _payload, _well, _write_counts

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.environ.get("BORELIA_BROWSER_E2E") != "1", reason="opt-in Node/Playwright browser check")
def test_viewer_previews_real_api_without_saved_picks(make_well, tmp_path):
    source = _well(make_well, "Source UI fixture", 125, "m", 4)
    target = _well(make_well, "Target UI fixture", 133, "ft", 20, factor=1.1)
    denied = _well(make_well, "Restricted UI fixture", 135, "m", 15)
    with SessionLocal.begin() as db:
        db.add(WellMember(well_id=denied["well_id"], subject="fixture-member", role="viewer"))
    payload = _payload(source, target)
    fixture = tmp_path / "input.json"
    fixture.write_text(json.dumps({"valid": payload, "forbidden": _payload(source, denied)}))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(app=app, log_level="warning", lifespan="off")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            before = _write_counts()
            subprocess.run(
                ["node", "scripts/e2e_crosswell_preview.js", f"http://127.0.0.1:{port}", str(fixture)],
                cwd=ROOT, check=True, timeout=75,
            )
            with SessionLocal() as db:
                # The full viewer fetches its first display curve with a separate
                # audited POST during startup. No other new audit route is allowed.
                assert _write_counts()[:3] == before[:3]
                rows = db.query(AuditLog).order_by(AuditLog.id).offset(before[3]).all()
                assert all(re.fullmatch(r"/api/log-runs/[0-9]+/data", row.route_path) and row.action == "write:post"
                           for row in rows)
        finally:
            server.should_exit = True
            thread.join(timeout=8)
