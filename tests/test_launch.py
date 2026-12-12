"""The desktop shortcut's launcher (`theseus-launch`): reuses a running app, and an app started this
way stops by itself once nobody has asked it anything for a while."""

import json
import threading
import time
import urllib.request

from theseus import launch
from theseus.app import App


def test_idle_app_stops_by_itself_but_not_while_pinged():
    app = App()
    done = threading.Event()
    threading.Thread(target=lambda: (app.serve_until_idle(1.0, check_s=0.1), done.set()), daemon=True).start()
    for _ in range(6):  # an open page keeps it alive
        with urllib.request.urlopen(app.url + "ping") as r:
            assert r.status == 204
        time.sleep(0.3)
    assert not done.is_set()
    assert done.wait(5)  # then it stops


def test_busy_app_does_not_stop():
    app = App()
    app.busy = 1
    done = threading.Event()
    threading.Thread(target=lambda: (app.serve_until_idle(0.2, check_s=0.05), done.set()), daemon=True).start()
    assert not done.wait(0.8)
    app.busy = 0
    assert done.wait(5)


def test_launch_reuses_a_running_app(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "data_dir", lambda env=None: str(tmp_path))
    app = App()
    thread = threading.Thread(target=app.serve_forever, daemon=True)
    thread.start()
    try:
        (tmp_path / launch.STATE_NAME).write_text(json.dumps({"url": app.url, "pid": 1}))
        opened = []
        assert launch.main(open_browser=opened.append) == 0
        assert opened == [app.url]
    finally:
        app.server.shutdown()
        thread.join(10)


def test_launch_starts_one_and_cleans_up(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "data_dir", lambda env=None: str(tmp_path))
    monkeypatch.setattr(launch, "IDLE_S", 0.5)
    serve = App.serve_until_idle
    monkeypatch.setattr(App, "serve_until_idle", lambda self, idle_s: serve(self, idle_s, check_s=0.1))
    (tmp_path / launch.STATE_NAME).write_text(json.dumps({"url": "http://127.0.0.1:9/nope/", "pid": 1}))  # stale
    opened = []
    assert launch.main(open_browser=opened.append) == 0
    assert opened and opened[0].startswith("http://127.0.0.1:") and "nope" not in opened[0]
    assert not (tmp_path / launch.STATE_NAME).exists()
