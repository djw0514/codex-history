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
from tempfile import TemporaryDirectory
import threading
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from codex_history import accounts, archives, config_edit, locations, profiles, runtime, sandbox, storage, terminal


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received_model = json.loads(data)["model"]
        if b"allow-history-772" not in data or b"omit-history-773" in data:
            self.server.rejected.set()
            self.send_error(400)
            return
        self.server.approved.set()
        self.reply("Synthetic reply from local fixture")

    def reply(self, text):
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
    return profiles.Profile(name, name, home, "managed")


def command(profile, *args):
    subprocess.run([*terminal.find_cli(), *args], capture_output=True, check=True,
                   timeout=25, env=terminal.child_env(profile.home), cwd=profile.home.parent)


def exercise(base, service, other):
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
    a = simulated_home(base, "A", service.server_port)
    b = simulated_home(other, "B", service.server_port)
    active = []
    try:
        for profile in (a, b):
            accounts.change_login(profile, True, method=accounts.LoginMethod.API_KEY,
                                  secret="local-test-placeholder-" + profile.name)
            active.append(profile)
        first, second = accounts.inspect_account(a), accounts.inspect_account(b)
        assert first.method == second.method == "apiKey"
        raw, current = config_edit.model_setting(b)
        assert current == "gpt-5"
        config_edit.set_model(b, "gpt-5-mini", expected=raw)
        assert accounts.inspect_account(a, project).model == "gpt-5"
        assert accounts.inspect_account(b, project).model == "gpt-5-mini"
        print("Verified isolated API key logins and model selection through the application.")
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
        moved = locations.relocate(b, "sessions", base / "transferred")
        moved.remove_previous()
        assert (b.home / "sessions").resolve() == moved.active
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
        assert service.received_model == "gpt-5-mini", service.received_model
        print("Approved text received over loopback. Omitted text absent. Local response stored.")
        extra = accounts.handoff(b, second, project, "after relocation")
        restored = locations.relocate(b, "sessions", None)
        restored.remove_previous()
        with accounts.Server(b) as cli:
            for ident in (target, extra):
                assert cli.call("thread/resume", {"threadId": ident, "excludeTurns": True})["thread"]["id"] == ident
        # This fixture's temporary home will disappear at exit. Remove only its test junction.
        assert moved.active.resolve() == b.home / "sessions"
        moved.active.rmdir()
        print(f"CLI resumed sessions before and after moving {other.drive} -> {base.drive} and back.")
        registry = profiles.Registry(base / "backup-registry", b.home)
        rows, warnings = storage.catalog(registry.sources)
        assert len(rows) == 3 and not warnings
        backup = base / "fixture.zip"
        assert archives.backup(registry, rows, backup) == len(rows)
        assert archives.restore(registry, backup) == len(rows)
        copies, warnings = storage.catalog([p for p in registry.sources if p.kind == "archive"])
        assert len(copies) == len(rows) and not warnings
        copy = next(r for r in copies.values() if r["id"] == target)
        transcript = list(storage.preview(copy))
        assert transcript == list(storage.preview(rows[target]))
        assert any("Synthetic reply" in message for _, message in transcript)
        print("Verified ZIP backup and restore of real CLI records with a simulated conversation.")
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
        other = stack.enter_context(TemporaryDirectory(prefix="codex-history-transfer-"))
        exercise(base, service, Path(other))
