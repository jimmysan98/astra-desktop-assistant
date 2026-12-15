"""Exercise real built-ins and the bridge without starting apps, browsers or audio."""
from pathlib import Path
from unittest.mock import Mock

import pytest

from astra_assistant.app import flow_engine as flow
from astra_assistant.app.assistant_services import EXAMPLE, validate_commands
from astra_assistant.app.bridge import AstraBridge


@pytest.fixture
def effects(monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    spy = Mock()
    spy.browser.return_value = True
    spy.file.return_value = True
    monkeypatch.setattr(flow.subprocess, "Popen", spy.spawn)
    monkeypatch.setattr(flow.webbrowser, "open", spy.browser)
    monkeypatch.setattr(Path, "is_file", lambda path: spy.file(str(path)))
    monkeypatch.setattr(flow.time, "sleep", spy.delay)
    return spy


def action(name, params, **extra):
    return {"id": "target", "type": "action", "action": name, "params": params, **extra}


def chain(node):
    return {
        "nodes": [{"id": "first", "action": "record"}, node, {"id": "last", "action": "record"}],
        "edges": [{"from": "first", "to": "target"}, {"from": "target", "to": "last"}],
    }


def assert_blocked(node, effects):
    engine = flow.FlowEngine({"record": effects.record})
    graph = chain(dict(node, error_policy="continue"))
    with pytest.raises(ValueError):
        engine.execute(graph)
    effects.record.assert_not_called()
    effects.browser.assert_not_called()
    effects.spawn.assert_not_called()
    effects.delay.assert_not_called()


@pytest.mark.parametrize("path", [
    "", None, 123, "script.bat", "other.exe", r".\calc.exe", "C:app.exe", r"\win\app.exe",
    r"\\host\share\x.exe", "//host/share/x.exe", r"\\?\C:\x.exe", r"\\.\pipe\x.exe",
    r'C:\A B\x.exe --option', r'"C:\A B\x.exe"', r"C:\a.exe b.exe", r"C:\a.exe & b.exe",
    r"C:\a.exe:stream.exe", r"C:\A\..\evil.exe", "C:\\a\x00b.exe", "C:\\a\nb.exe",
    r"C:\a\*.exe", r"C:\x|y.exe", r"C:\%TMP%\a.exe",
])
def test_bad_executable_never_starts_any_node(effects, path):
    assert_blocked(action("launch_app", {"path": path}), effects)
    effects.file.assert_not_called()
    with pytest.raises(ValueError):
        validate_commands([dict(EXAMPLE, action="app", target=path)])


@pytest.mark.parametrize("key", ["arguments", "args", "cmd", "shell"])
def test_legacy_arguments_rejected(effects, key):
    assert_blocked({"id": "target", "subtype": "launch_app",
                    "config": {"path": "calc.exe", key: ["-x"]}}, effects)


@pytest.mark.parametrize("url", [
    None, {}, "", "javascript:bad()", "file:///C:/test", "steam://open", "https://",
    "http:/example.org", "https://user:pw@example.org", "https://@example.org", "https://[bad",
    "https://example.org:99999", "https://example.org:bad", "https://a\\b", "https://exa mple.org",
    "https://exa\nmple.org", "https://exa\u00a0mple.org", "https://%40example.org",
])
def test_bad_url_never_starts_any_node(effects, url):
    assert_blocked(action("open_url", {"url": url}), effects)
    with pytest.raises(ValueError):
        validate_commands([dict(EXAMPLE, action="url", target=url)])


@pytest.mark.parametrize("node", [
    action("missing", {}), action("record", []), action("record", None),
    action("launch_app", {"path": "calc.exe"}, config={"path": "x.cmd"}),
    action("open_url", {"url": "https://example.org"}, config=None),
    action("record", {}, type="unknown"), action("delay", {"ms": -1}),
    action("delay", {"milliseconds": True}), action("delay", {"milliseconds": float("nan")}),
    action("delay", {"milliseconds": 60001}, type="flow_control"),
    action("time_range", {"start": "24:00", "end": "09:00"}, type="condition"),
    action("missing", {}, type="condition"), action("speak", {"text": " "}),
    action("variable_equals", {"var_name": []}, type="condition"),
    action("process_running", {"process_name": 4}, type="condition"),
    action("telemetry_threshold", {"threshold": "NaN"}, type="condition"),
])
def test_invalid_params_are_fatal_before_dispatch(effects, node):
    assert_blocked(node, effects)


def test_disabled_network_even_on_unreachable_branch(effects, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "yes")
    graph = chain({"id": "target", "type": "condition", "action": "variable_equals",
                   "params": {"var_name": "flag", "expected": True}})
    graph["nodes"][-1] = dict(action("open_url", {"url": "https://example.org"}), id="last")
    with pytest.raises(ValueError):
        flow.FlowEngine({"record": effects.record}).execute(graph, {"flag": False})
    effects.record.assert_not_called()
    effects.browser.assert_not_called()


def test_missing_executable_blocked_before_dispatch(effects):
    effects.file.return_value = False
    assert_blocked(action("launch_app", {"path": r"C:\My Tools\app.exe"}), effects)


@pytest.mark.parametrize("name", ["notepad.exe", "CALC.EXE", "mspaint.exe"])
def test_fixed_shortcuts_use_system32_never_path(effects, name, monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    graph = {"nodes": [{"id": "one", "subtype": "launch_app", "config": {"path": name}}]}
    assert flow.FlowEngine().execute(graph)["success"]
    expected = str(Path(r"C:\Windows") / "System32" / name.lower())
    effects.spawn.assert_called_once_with([expected], shell=False)
    effects.file.assert_called_with(expected)


def test_preserve_path_with_spaces_and_url_without_logging_query(effects):
    path = r"C:\Program Files\Мой редактор\editor.exe"
    url = "https://example.org/path?private=HIDDEN&k=1"
    result = flow.FlowEngine().execute({"nodes": [action("launch_app", {"path": path}),
                                                 dict(action("open_url", {"url": url}), id="site")]})
    assert result["success"] and result["executed_nodes"] == ["target", "site"]
    effects.spawn.assert_called_once_with([path], shell=False)
    effects.browser.assert_called_once_with(url)
    assert "HIDDEN" not in str(result["log"])


@pytest.mark.parametrize("policy", ["stop", "continue"])
@pytest.mark.parametrize("failure", ["browser", "refused", "spawn"])
def test_runtime_failure_reports_attempts_and_policy(effects, policy, failure):
    if failure == "spawn":
        effects.spawn.side_effect = OSError("launch failed")
        node = action("launch_app", {"path": "notepad.exe"})
    else:
        if failure == "browser":
            effects.browser.side_effect = OSError("failed")
        else:
            effects.browser.return_value = False
        node = action("open_url", {"url": "https://example.org"})
    engine = flow.FlowEngine({"record": effects.record})
    result = engine.execute(chain(dict(node, error_policy=policy)))
    assert result["success"] is False and result["failed_node"] == "target" and result["error"]
    assert result["executed_nodes"] == ["first", "target"] + (["last"] if policy == "continue" else [])
    assert effects.record.call_count == (2 if policy == "continue" else 1)
    assert result["failed_nodes"] == ["target"]
    assert not any("[target]" in line and "выполнено" in line for line in result["log"])
    assert engine.execution_logs == result["log"]


def test_bridge_does_not_fake_success(effects):
    engine = flow.FlowEngine({"record": effects.record})
    bridge = AstraBridge(flow_engine=engine)
    result = bridge.execute_flow(chain(action("unknown", {})))
    assert result["success"] is False and result["executed_nodes"] == []
    assert result["failed_node"] == "target" and result["log"]
    effects.record.assert_not_called()
    result = bridge.execute_flow({"nodes": [action("speak", {"text": "Тест"})]})
    assert not result["success"] and result["failed_node"] == "target"
    bridge.flow_engine = None
    assert not bridge.execute_flow({"nodes": []})["success"]


@pytest.mark.parametrize("now,start,end,branch", [
    ("12:00", "09:00", "18:00", "yes"), ("23:59", "22:00", "06:00", "yes"),
    ("00:00", "22:00", "06:00", "yes"), ("06:00", "22:00", "06:00", "yes"),
    ("06:01", "22:00", "06:00", "no"), ("22:00", "22:00", "06:00", "yes"),
    ("09:00", "09:00", "09:00", "yes"), ("09:01", "09:00", "09:00", "no"),
])
def test_clock_branches_and_custom_actions(now, start, end, branch, monkeypatch):
    monkeypatch.setattr(flow.time, "strftime", lambda fmt: now)
    engine = flow.FlowEngine()
    engine.register_action("collect", lambda params, ctx: ctx.update(params))
    graph = {"nodes": [
        {"id": "when", "type": "condition", "subtype": "time_range", "config": {"start": start, "end": end}},
        {"id": "yes", "action": "collect", "params": {"choice": "yes"}},
        {"id": "no", "action": "collect", "config": {"choice": "no"}},
    ], "edges": [{"from": "when", "to": "yes"}, {"from": "when", "to": "no", "fromPort": "FALSE"}]}
    result = engine.execute(graph)
    assert result["executed_nodes"] == ["when", branch] and result["context"]["choice"] == branch


@pytest.mark.parametrize("invalid", [
    {"id": "bad", "action": "record", "error_policy": "skip"},
    {"id": "bad", "action": "record", "subtype": "other"},
    {"id": [], "action": "record"}, 1, None,
])
def test_malformed_nodes_rejected_without_dispatch(invalid, effects):
    with pytest.raises(ValueError):
        flow.FlowEngine({"record": effects.record}).execute({"nodes": [{"id": "ok", "action": "record"}, invalid]})
    effects.record.assert_not_called()


def test_preflight_rejects_bad_edges_and_overlarge_graphs(effects):
    engine = flow.FlowEngine({"record": effects.record})
    graph = chain(action("record", {}))
    for edge in ({"from": "first", "to": "last", "handle": "false"},
                 {"from": "first", "to": "target"}, {"from": [], "to": "missing"},
                 {"from": "last", "to": "first"}):
        with pytest.raises(ValueError):
            engine.execute(dict(graph, edges=graph["edges"] + [edge]))
    with pytest.raises(ValueError):
        engine.execute({"nodes": [{"id": f"n{i}", "action": "record"} for i in range(97)]})
    effects.record.assert_not_called()


def test_registered_executor_cannot_bypass_validation(effects):
    bridge = AstraBridge()
    bridge.flow_executor = effects.run
    result = bridge.execute_flow({"nodes": [action("open_url", {"url": "file:///forbidden"})]})
    assert not result["success"] and result["executed_nodes"] == []
    effects.run.assert_not_called()


def test_validated_input_is_stable_and_offline_rechecked(effects, monkeypatch):
    graph = chain(action("open_url", {"url": "https://example.org"}))
    def change_input(params, ctx):
        graph["nodes"][1]["params"]["url"] = "https://different.example"
    engine = flow.FlowEngine({"record": change_input})
    assert engine.execute(graph)["success"]
    effects.browser.assert_called_once_with("https://example.org")
    engine.register_action("record", lambda params, ctx: monkeypatch.setenv("ASTRA_OFFLINE", "1"))
    assert not engine.execute(graph)["success"]
    assert effects.browser.call_count == 1


def test_builtin_telemetry_errors_are_not_sample_data(effects, monkeypatch):
    from astra_assistant.app import core_ffi
    monkeypatch.setattr(core_ffi, "get_hardware_metrics", Mock(side_effect=OSError("unavailable")))
    result = flow.FlowEngine().execute({"nodes": [action("check_hardware", {})]})
    assert not result["success"] and "telemetry" not in result["context"]


def test_default_flows_validate_without_running_them(effects):
    engine = flow.FlowEngine()
    for graph in flow.DEFAULT_WORKFLOWS:
        engine.validate_graph(graph)


def test_multiple_runtime_errors_keep_the_first_failure_and_actual_notifications(effects):
    effects.spawn.side_effect = OSError("failed")
    effects.browser.side_effect = OSError("https://example.org/?token=PRIVATE")
    graph = {"nodes": [
        action("launch_app", {"path": "calc.exe"}, error_policy="continue"),
        dict(action("notification", {"title": "Тест", "message": "Середина"}), id="middle"),
        dict(action("open_url", {"url": "https://example.org/?token=PRIVATE"}), id="end"),
    ], "edges": [{"from": "target", "to": "middle"}, {"from": "middle", "to": "end"}]}
    result = flow.FlowEngine().execute(graph)
    assert not result["success"] and result["failed_node"] == "target"
    assert result["failed_nodes"] == ["target", "end"]
    assert result["executed_nodes"] == ["target", "middle", "end"]
    assert result["notifications"] == [{"title": "Тест", "message": "Середина"}]
    assert "PRIVATE" not in str(result)


@pytest.mark.parametrize("params", [{}, {"var_name": []}, {"threshold": "NaN"}, {"result": "false"}])
def test_legacy_conditions_preflight(params, effects):
    assert_blocked({"id": "target", "type": "condition", "config": params}, effects)
