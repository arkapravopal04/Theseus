"""`theseus setup` / `setup ai` / `doctor`: AI tool detection and config merging, against a fake home
folder (never the real config files)."""

import json
import os
import sys
import urllib.parse

import pytest

from theseus import setup_flow as sf

ARGV = [sys.executable]  # a command that exists


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / "AppData" / "Roaming").mkdir(parents=True)
    (h / "AppData" / "Local").mkdir(parents=True)
    env = {"USERPROFILE": str(h), "HOME": str(h), "APPDATA": str(h / "AppData" / "Roaming"),
           "LOCALAPPDATA": str(h / "AppData" / "Local"), "XDG_CONFIG_HOME": str(h / ".config")}
    return h, env


def _clients(env):
    return {c.name: c for c in sf.find_ai_clients(env, which=lambda _: None)}


def test_nothing_installed_finds_nothing(home):
    assert _clients(home[1]) == {}


def test_finds_cursor_and_windsurf_by_their_folders(home):
    h, env = home
    (h / ".cursor").mkdir()
    (h / ".codeium" / "windsurf").mkdir(parents=True)
    found = _clients(env)
    assert found["Cursor"].path == str(h / ".cursor" / "mcp.json")
    assert found["Windsurf"].path.endswith("mcp_config.json")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows config folders")
def test_claude_desktop_store_build_wins_over_marker_folder(home):
    h, env = home
    (h / "AppData" / "Roaming" / "Claude").mkdir()  # the Store build leaves only a marker here
    store = h / "AppData" / "Local" / "Claude-Data" / "claude_abc"
    store.mkdir(parents=True)
    (store / "claude_desktop_config.json").write_text("{}")
    assert _clients(env)["Claude Desktop"].path == str(store / "claude_desktop_config.json")


def test_merge_keeps_other_servers_and_backs_up(home):
    h, env = home
    (h / ".cursor").mkdir()
    cfg = h / ".cursor" / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "keep": 1}))
    kind, text = sf.wire_ai_client(_clients(env)["Cursor"], ARGV)
    assert kind == "ok" and str(cfg) in text
    data = json.loads(cfg.read_text())
    assert data["keep"] == 1 and data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["theseus"] == {"command": ARGV[0], "args": ["mcp"]}
    assert json.loads((h / ".cursor" / "mcp.json.bak-theseus").read_text())["mcpServers"] == {"other": {"command": "x"}}
    # a second run changes nothing
    assert sf.wire_ai_client(_clients(env)["Cursor"], ARGV)[0] == "skip"


def test_invalid_json_is_left_alone(home):
    h, env = home
    (h / ".cursor").mkdir()
    cfg = h / ".cursor" / "mcp.json"
    cfg.write_text("{ // a comment\n}")
    kind, text = sf.wire_ai_client(_clients(env)["Cursor"], ARGV)
    assert kind == "bad" and "left" in text
    assert cfg.read_text() == "{ // a comment\n}"


def test_vscode_uses_servers_key_and_stdio_type(home):
    h, env = home
    user = sf._vscode_user_dir(env, str(h))
    os.makedirs(user)
    assert sf.wire_ai_client(_clients(env)["VS Code"], ARGV)[0] == "ok"
    data = json.loads(open(os.path.join(user, "mcp.json")).read())
    assert data == {"servers": {"theseus": {"type": "stdio", "command": ARGV[0], "args": ["mcp"]}}}


def test_status_reports_missing_and_stale_installs(home):
    h, env = home
    (h / ".cursor").mkdir()
    client = _clients(env)["Cursor"]
    assert sf.ai_client_status(client, ARGV)[0] == "skip"  # not set up is a choice, not a problem
    sf.wire_ai_client(client, ARGV)
    assert sf.ai_client_status(client, ARGV)[0] == "ok"
    gone = [str(h / "gone" / "theseus.exe")]
    sf.wire_ai_client(client, gone)
    kind, text = sf.ai_client_status(client, ARGV)
    assert kind == "bad" and "gone" in text


def test_not_interactive_without_yes_changes_nothing(home, monkeypatch):
    h, env = home
    (h / ".cursor").mkdir()
    monkeypatch.setattr(sf, "_repo_root", lambda: None)
    lines = []
    assert sf.run_setup(interactive=False, out=lines.append, env=env) == 0
    text = "\n".join(lines)
    assert "Would do" in text and "--yes" in text
    assert not (h / ".cursor" / "mcp.json").exists()


def test_yes_wires_ai_and_runs_self_test(home, monkeypatch):
    h, env = home
    (h / ".cursor").mkdir()
    monkeypatch.setattr(sf, "_repo_root", lambda: None)
    import theseus.mcp_server

    monkeypatch.setattr(theseus.mcp_server, "self_test", lambda: (True, 1.0, ""))
    lines = []
    assert sf.run_setup(yes=True, interactive=False, out=lines.append, env=env) == 0
    text = "\n".join(lines)
    assert "Cursor" in text and "added theseus" in text and "self-test passed" in text
    assert json.loads((h / ".cursor" / "mcp.json").read_text())["mcpServers"]["theseus"]


def test_interactive_no_skips(home, monkeypatch):
    h, env = home
    (h / ".cursor").mkdir()
    monkeypatch.setattr(sf, "_repo_root", lambda: None)
    lines = []
    sf.run_setup(interactive=True, out=lines.append, ask=lambda _: "n", env=env)
    assert "skipped" in "\n".join(lines)
    assert not (h / ".cursor" / "mcp.json").exists()


def test_vscode_link_is_the_documented_redirect():
    link = sf.vscode_install_link()
    assert link.startswith("https://vscode.dev/redirect?url=")
    inner = urllib.parse.unquote(link.split("url=", 1)[1])
    assert inner.startswith("vscode:mcp/install?")
    config = json.loads(urllib.parse.unquote(inner.split("?", 1)[1]))
    assert config == {"name": "theseus", "type": "stdio", "command": "theseus", "args": ["mcp"]}
