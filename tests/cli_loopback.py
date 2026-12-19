"""Optional real CLI smoke test. Uses only new test homes and a loopback Responses fixture.

Run from the repository root with python -B tests/cli_loopback.py on Windows.
This does not exercise real OAuth, subscription quotas or model inference.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from codex_history import accounts, profiles, runtime, sandbox, storage, terminal


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if b"allow-history-772" not in data or b"omit-history-773" in data:
            self.server.rejected.set()
            self.send_error(400)
            return
        self.server.approved.set()
        text = "Synthetic reply from local fixture"
        msg = {"type": "message", "id": "msg_mock", "status": "completed", "role": "assistant",
               "content": [{"type": "output_text", "text": text, "annotations": []}]}
        events = [
            dict(type="response.created", response=dict(id="resp_mock", status="in_progress", output=[])),
            dict(type="response.output_item.added", output_index=0, item={**msg, "status": "in_progress", "content": []}),
            dict(type="response.output_text.delta", delta=text, item_id=msg["id"], content_index=0, output_index=0),
            dict(type="response.output_item.done", output_index=0, item=msg),
            dict(type="response.completed", response=dict(id="resp_mock", status="completed", output=[msg])),
        ]
        raw = "".join(f"event: {v['type']}\ndata: {json.dumps(v)}\n\n" for v in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def simulated_home(base, name, port):
    home = base / name
    home.mkdir()
    (home / "config.toml").write_text(f"""cli_auth_credentials_store = "file"
model = "gpt-5"
model_provider = "local_fixture"
check_for_update_on_startup = false
[analytics]
enabled = false
[model_providers.local_fixture]
name = "Local test only"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
requires_openai_auth = true
""", encoding="utf8")
    # Synthetic API key mode is only permitted on the default-CLI path.
    return profiles.Profile(name, name, home, "default")


def command(profile, *args, data=None):
    subprocess.run([*terminal.find_cli(), *args], input=data, capture_output=True, check=True,
                   timeout=25, env=terminal.child_env(profile.home), cwd=profile.home.parent)


def exercise(base, service):
    reg = profiles.Registry(base / "registry", base / "empty")
    managed = [reg.create("profile1"), reg.create("profile2")]
    checks, errors = sandbox.prepare_profiles(managed)
    assert not errors
    for profile in managed:
        if checks[profile.key].ok:
            assert sandbox.selection(profile)[0] == "mxc"
            command(profile, "sandbox", "--include-managed-config", "--permission-profile", ":workspace",
                    "--", "cmd.exe", "/d", "/c", "echo", "MXC_OK")
        else:
            assert sandbox.selection(profile)[0] is None
    print("Verified MXC settings on", sum(c.ok for c in checks.values()), "of", len(managed), "temporary homes.")
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(not identity.method for identity in pool.map(accounts.inspect_account, managed))
    with accounts.Server(managed[0]) as cli:
        config = cli.call("config/read", {"includeLayers": False})["config"]
        assert config["features"]["respect_system_proxy"] is True
        if checks[managed[0].key].ok:
            assert config["windows"]["sandbox"] == "mxc"
    print("Managed homes reported signed out. App Server loaded the system proxy feature.")
    project = base / "project test"
    project.mkdir()
    a, b = [simulated_home(base, name, service.server_port) for name in ("A", "B")]
    active = []
    try:
        for profile in (a, b):
            command(profile, "login", "--with-api-key", data=b"local-test-placeholder-" + profile.name.encode() + b"\n")
            active.append(profile)
        first, second = accounts.inspect_account(a), accounts.inspect_account(b)
        assert first.method == second.method == "apiKey"
        blank = accounts.handoff(b, second, project, "")
        with accounts.Server(b) as cli:
            assert cli.call("thread/resume", {"threadId": blank, "excludeTurns": True})["thread"]["id"] == blank
            assert b.row_key(blank) in runtime.scan([b])[1]
        assert not runtime.is_locked(runtime.lock_path(b, blank))
        original = accounts.handoff(a, first, project, "omit-history-773")
        target = accounts.handoff(b, second, project, "allow-history-772")
        rows, warnings = storage.catalog([a, b])
        assert len(rows) == 3 and not warnings and original != target
        assert not service.approved.is_set() and not service.rejected.is_set()
        print("Empty handoff, lock acquisition/release and separate local histories passed.")
        with accounts.Server(b) as cli:
            info = cli.call("thread/resume", {"threadId": target, "excludeTurns": True})
            assert info["thread"]["id"] == target
            try:
                cli.call("thread/read", {"threadId": original})
            except ValueError:
                pass
            else:
                raise AssertionError("Unexpected session from other home")
            cli.call("turn/start", {"threadId": target, "input": [{"type": "text", "text": "fixture only"}]})
            for _ in range(40):
                time.sleep(.25)
                row = storage.catalog([b])[0][b.row_key(target)]
                if any("Synthetic reply" in msg for _, msg in storage.preview(row)):
                    break
            else:
                raise AssertionError("Missing local response")
        assert service.approved.is_set() and not service.rejected.is_set()
        print("Approved text received over loopback. Omitted text absent. Local response stored.")
        # Exercise the application's confirmed logout against a disposable default CLI home.
        with patch.dict(os.environ, CODEX_HOME=str(a.home)):
            default = profiles.Registry(base / "logout-registry").default
            assert default.home == a.home
            accounts.change_login(default, False, confirmed_default=a.home.resolve(strict=True))
        active.remove(a)
        assert not accounts.inspect_account(a).method and accounts.inspect_account(b).method == "apiKey"
    finally:
        for profile in active:
            command(profile, "logout")
    assert not accounts.inspect_account(b).method
    print("Confirmed default CLI logout left the second synthetic login intact.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run tests without -O.")
    base = ROOT / "build" / ("cli-test-" + uuid4().hex)
    base.mkdir(parents=True)
    os.environ.pop("CODEX_SQLITE_HOME", None)
    # The fixture listens only on loopback. Keep synthetic requests out of any machine proxy.
    os.environ["NO_PROXY"] = ",".join(filter(None, (os.environ.get("NO_PROXY"), "127.0.0.1,localhost,::1")))
    with ExitStack() as stack:
        service = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Fixture))
        service.approved, service.rejected = threading.Event(), threading.Event()
        threading.Thread(target=service.serve_forever, daemon=True).start()
        stack.callback(service.shutdown)
        exercise(base, service)
