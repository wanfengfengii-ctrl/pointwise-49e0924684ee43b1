import json
from dataclasses import dataclass
from functools import partial
from tempfile import TemporaryDirectory
from threading import Lock
from unittest.mock import patch
from urllib.parse import urlencode

import tests.support as support
from wire import WireError, fetch, make_server


@dataclass(frozen=True)
class Request:
    method: str
    url: str
    body: object
    headers: dict

    def forward(self, port):
        return fetch(port, self.method, self.url, self.body, headers=self.headers)


@dataclass(frozen=True)
class HeldExchange:
    request: Request
    result: tuple | None


class Relay:
    def __init__(self):
        self.target = None
        self.held = {}
        self._rules = []
        self._lock = Lock()
        self.http = support.RunningServer(make_server(0, self))

    def hold_next(self, label, phase, *, method="POST", path=None):
        if phase not in ("before", "after"):
            raise ValueError("phase must be before or after")
        with self._lock:
            self._rules.append((label, phase, method, path))

    def get(self, route):
        return partial(self._forward, *route)

    def _take_rule(self, method, path):
        with self._lock:
            for index, (_, _, candidate_method, candidate_path) in enumerate(self._rules):
                if method == candidate_method and candidate_path in (None, path):
                    label, phase, _, _ = self._rules.pop(index)
                    return label, phase
        return None, None

    def _forward(self, method, path, incoming):
        url = path + "?" + urlencode(incoming.query) if incoming.query else path
        local_headers = {"host", "connection", "content-length", "transfer-encoding", "accept-encoding"}
        headers = {name: value for name, value in incoming.headers.items() if name.lower() not in local_headers}
        request = Request(method, url, incoming.body, headers)
        label, phase = self._take_rule(method, path)
        if phase == "before":
            self.held[label] = HeldExchange(request, None)
            return 503, {"error": "request_held"}
        try:
            result = request.forward(self.target)
        except WireError:
            return 503, {"error": "relay_unavailable"}
        if phase == "after":
            self.held[label] = HeldExchange(request, result)
            return 503, {"error": "reply_held"}
        return result


class RelayRehearsal(support.Rehearsal):
    def __enter__(self):
        with patch.object(support, "LampRelay", Relay):
            return super().__enter__()


def require_equal(actual, expected):
    if actual != expected:
        raise AssertionError(f"Expected {expected!r}, got {actual!r}")


def main():
    with TemporaryDirectory(prefix="qinghe-group-scenario-") as directory, RelayRehearsal(directory) as env:
        preview = env.prepare()
        beta = env.relays["beta"]
        beta.hold_next("before-beta", "before", path="/execute")
        status, first = env.send(preview, "U", "A")
        require_equal((status, first["status"], first["flash_number"]), (200, "lit", 1))
        status, second = env.send(preview, "V", "B")
        require_equal((status, second["status"]), (200, "pending"))
        require_equal(beta.held["before-beta"].result, None)
        require_equal(env.flash("alpha", 1)[1]["request_id"], "U")
        require_equal(env.flash("beta", 1)[0], 404)
        status, incomplete = env.close_book()
        require_equal((status, incomplete), (200, {"status": "pending", "pending": ["V"]}))

        beta.hold_next("after-beta", "after", path="/execute")
        status, pending = env.send(preview, "V", "B")
        require_equal((status, pending["status"]), (200, "pending"))
        require_equal(beta.held["after-beta"].result[0], 200)
        require_equal(env.flash("beta", 1)[1]["request_id"], "V")

        env.restart()
        status, recovered = env.send(preview, "V", "B")
        require_equal((status, recovered["status"], recovered["flash_number"]), (200, "lit", 1))
        require_equal(env.flash("beta", 2)[0], 404)
        status, book = env.close_book()
        require_equal((status, book["status"]), (200, "closed"))
        recorded = [(row["request_id"], row["lamp"], row["number"], row["cue"]) for row in book["entries"]]
        require_equal(recorded, [("U", "alpha", 1, preview["cues"][0]), ("V", "beta", 1, preview["cues"][1])])
        require_equal(env.get("/read_book", book_id=book["book_id"]), (200, book))
        print(json.dumps({"interrupted": {"U": first, "V": second, "book": incomplete},
                          "recovered_book": book}, ensure_ascii=False))


if __name__ == "__main__":
    main()
