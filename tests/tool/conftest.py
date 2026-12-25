import threading

import pytest

from toolworlds import tinyshop


class Running:
    def __init__(self, server):
        self.server = server
        self.shop = server.shop
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(autouse=True)
def _no_pauses(monkeypatch):
    """A try that differs is made again at once: the test services need no pauses."""
    monkeypatch.setattr("flint.tool.replay.PAUSE", 0)


@pytest.fixture
def served():
    """Start a tinyshop on a free port."""
    running = []

    def start():
        r = Running(tinyshop.make_server())
        running.append(r)
        return r

    yield start
    for r in running:
        r.close()
