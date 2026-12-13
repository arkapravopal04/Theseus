"""`theseus setup` / `setup ai` / `doctor`: AI tool detection and config merging, against a fake home
folder (never the real config files)."""

import json
import os
import sys
import urllib.parse

import pytest

from theseus import setup_flow as sf

ARGV = [sys.executable]  # a command that exists


@pytest.fixture(autouse=True)
def _no_real_memory(tmp_path, monkeypatch):
    """setup ai remembers replaced entries in theseus's data folder: a temporary one here."""
    monkeypatch.setattr(sf, "_replaced_file", lambda: str(tmp_path / "replaced.json"))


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


def test_cursor_link_is_the_documented_format():
    import base64
    link = sf.cursor_install_link()
    assert link.startswith("https://cursor.com/en/install-mcp?name=theseus&config=")
    encoded = urllib.parse.unquote(link.split("config=", 1)[1])
    assert json.loads(base64.b64decode(encoded)) == {"command": "theseus", "args": ["mcp"]}


def test_readme_buttons_match_the_links():
    readme = open(os.path.join(os.path.dirname(__file__), "..", "docs", "guide.md"), encoding="utf-8").read()
    assert f"]({sf.cursor_install_link()})" in readme
    assert f"]({sf.vscode_install_link()})" in readme


def test_remove_takes_out_only_this_installs_entry(home):
    h, env = home
    (h / ".cursor").mkdir()
    cfg = h / ".cursor" / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    client = _clients(env)["Cursor"]
    sf.wire_ai_client(client, ARGV)
    kind, text = sf.unwire_ai_client(client, ARGV)
    assert kind == "ok" and "removed" in text
    assert json.loads(cfg.read_text()) == {"mcpServers": {"other": {"command": "x"}}}
    assert sf.unwire_ai_client(client, ARGV)[0] == "skip"  # nothing left to remove

    sf.wire_ai_client(client, ["C:/elsewhere/theseus.exe"])  # another install's entry stays
    kind, text = sf.unwire_ai_client(client, ARGV)
    assert kind == "skip" and "another install" in text
    assert "theseus" in json.loads(cfg.read_text())["mcpServers"]


def test_remove_leaves_unreadable_config_alone(home):
    h, env = home
    (h / ".cursor").mkdir()
    cfg = h / ".cursor" / "mcp.json"
    cfg.write_text("{ // a comment\n}")
    assert sf.unwire_ai_client(_clients(env)["Cursor"], ARGV)[0] == "skip"
    assert cfg.read_text() == "{ // a comment\n}"


def test_remove_puts_back_the_install_that_was_there_before(home, tmp_path):
    h, env = home
    (h / ".cursor").mkdir()
    cfg = h / ".cursor" / "mcp.json"
    other = tmp_path / "pipx" / "theseus.exe"
    other.parent.mkdir()
    other.write_text("")
    cfg.write_text(json.dumps({"mcpServers": {"theseus": {"command": str(other), "args": ["mcp"]}}}))
    client = _clients(env)["Cursor"]
    assert "updated" in sf.wire_ai_client(client, ARGV)[1]
    kind, text = sf.unwire_ai_client(client, ARGV)
    assert kind == "ok" and "switched theseus back" in text
    assert json.loads(cfg.read_text())["mcpServers"]["theseus"] == {"command": str(other), "args": ["mcp"]}
    assert not (tmp_path / "replaced.json").exists()


def test_remove_does_not_put_back_an_install_that_is_gone(home, tmp_path):
    h, env = home
    (h / ".cursor").mkdir()
    cfg = h / ".cursor" / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"theseus": {"command": str(tmp_path / "gone.exe"), "args": ["mcp"]}}}))
    client = _clients(env)["Cursor"]
    sf.wire_ai_client(client, ARGV)
    assert "removed" in sf.unwire_ai_client(client, ARGV)[1]
    assert json.loads(cfg.read_text())["mcpServers"] == {}


def test_finds_the_other_ai_tools_by_their_folders(home):
    h, env = home
    vscode = sf._app_user_dir(env, str(h), "Code")
    cursor_user = sf._app_user_dir(env, str(h), "Cursor")
    os.makedirs(os.path.join(vscode, "globalStorage", "saoudrizwan.claude-dev"))
    os.makedirs(os.path.join(cursor_user, "globalStorage", "rooveterinaryinc.roo-cline"))
    os.makedirs(sf._app_user_dir(env, str(h), "Code - Insiders"))
    (h / ".gemini").mkdir()
    (h / ".gemini" / "settings.json").write_text("{}")
    for folder in (".codex", ".kiro", ".lmstudio", ".copilot", os.path.join(".aws", "amazonq")):
        os.makedirs(h / folder)
    found = _clients(env)
    assert found["Cline"].path.endswith(os.path.join("saoudrizwan.claude-dev", "settings", "cline_mcp_settings.json"))
    assert found["Roo Code (Cursor)"].path.endswith(os.path.join("settings", "mcp_settings.json"))
    assert found["VS Code Insiders"].key == "servers"
    assert found["Gemini CLI"].path == str(h / ".gemini" / "settings.json")
    assert found["Codex"].fmt == "toml"
    assert found["Kiro"].path == str(h / ".kiro" / "settings" / "mcp.json")
    assert {"LM Studio", "Amazon Q", "Copilot CLI"} <= set(found)
    assert found["Copilot CLI"].entry(ARGV)["type"] == "stdio"


def test_gemini_folder_alone_is_not_gemini_cli(home):
    h, env = home
    (h / ".gemini").mkdir()  # Antigravity makes this folder too
    assert "Gemini CLI" not in _clients(env)


def test_codex_toml_keeps_everything_else(home):
    h, env = home
    (h / ".codex").mkdir()
    cfg = h / ".codex" / "config.toml"
    original = 'model = "o3"  # mine\n\n[mcp_servers.other]\ncommand = "x"\nargs = ["y"]\n'
    cfg.write_text(original)
    client = _clients(env)["Codex"]
    argv = [r"C:\Users\me\theseus's\theseus.exe"]  # a quote in the path must survive
    assert sf.wire_ai_client(client, argv)[0] == "ok"
    import tomllib

    data = tomllib.loads(cfg.read_text())
    assert data["model"] == "o3" and data["mcp_servers"]["other"] == {"command": "x", "args": ["y"]}
    assert data["mcp_servers"]["theseus"] == {"command": argv[0], "args": ["mcp"]}
    assert sf.wire_ai_client(client, argv)[0] == "skip"
    assert sf.ai_client_status(client, argv)[0] == "ok" or "gone" in sf.ai_client_status(client, argv)[1]
    assert sf.unwire_ai_client(client, argv)[0] == "ok"
    assert cfg.read_text() == original


def test_codex_replacing_an_entry_keeps_its_place(home):
    h, env = home
    (h / ".codex").mkdir()
    cfg = h / ".codex" / "config.toml"
    cfg.write_text('[mcp_servers.theseus]\ncommand = "old"\nargs = ["mcp"]\n\n[mcp_servers.theseus.env]\nA = "1"\n\n[profiles.x]\nmodel = "y"\n')
    assert sf.wire_ai_client(_clients(env)["Codex"], ARGV)[0] == "ok"
    import tomllib

    text = cfg.read_text()
    data = tomllib.loads(text)
    assert data["mcp_servers"]["theseus"] == {"command": ARGV[0], "args": ["mcp"]}
    assert data["profiles"] == {"x": {"model": "y"}}
    assert text.index("mcp_servers.theseus") < text.index("profiles.x")


def test_invalid_toml_is_left_alone(home):
    h, env = home
    (h / ".codex").mkdir()
    cfg = h / ".codex" / "config.toml"
    cfg.write_text("this is = = not toml")
    kind, text = sf.wire_ai_client(_clients(env)["Codex"], ARGV)
    assert kind == "bad" and "left" in text
    assert cfg.read_text() == "this is = = not toml"
