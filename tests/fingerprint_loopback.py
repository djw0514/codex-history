"""Optional integration test. Uses a fake API key, a loopback server and a cached public bank."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

import lmfpd

from cli_loopback import accounts, Fixture, ROOT, simulated_home, storage, ThreadingHTTPServer
from codex_history import fingerprints


class Model(Fixture):
    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(payload)
        # Synthetic alternating small/large values exercise the scoring path.
        self.reply(" ".join(str(1 + (i * 149) % 355) for i in range(332)))


def main():
    cache = ROOT / "build" / "dubias-env" / "data.bin"
    if not cache.is_file():
        raise SystemExit("First cache the public bank with lmfpd.load(cache='build/dubias-env/data.bin').")
    detector = lmfpd.load(cache=cache, ttl=float("inf"))
    with TemporaryDirectory(dir=ROOT / "build") as folder, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        base = Path(folder)
        server.requests = []
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            profile = simulated_home(base, "test", server.server_port)
            store = fingerprints.Store(base)
            with patch.dict(os.environ, CODEX_HOME=str(profile.home), CODEX_SQLITE_HOME="",
                            NO_PROXY="localhost,127.0.0.1,::1"), patch.object(lmfpd, "load", return_value=detector):
                accounts.change_login(profile, True, method=accounts.LoginMethod.API_KEY, secret="local-test-placeholder")
                for _ in range(2):
                    message = fingerprints.Probe(profile, True).run(store)
                    assert not message, message
                status = store.status(profile)
                print(status.description, "requests:", len(server.requests))
                assert len(server.requests) == 3 and "最相似" in status.result
                assert all(p["model"] == "gpt-5" for p in server.requests)
                assert not storage.catalog([profile])[0], "Fingerprint left a session in history"
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
