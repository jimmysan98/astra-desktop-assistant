"""Astra Desktop Assistant — Automation Flow Engine (DAG Scenario Executor).

Module: astra_assistant.app.flow_engine
Reference Specification: ORIGINAL_REQUEST.md (R2, R4), PROJECT.md (Feature 10)
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import subprocess
import time
import webbrowser
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from astra_assistant.app.config import DEFAULT_WORKFLOWS, config
from .action_targets import local_executable, web_url
from .voice_access import offline

logger = logging.getLogger("astra_assistant.flow_engine")

MAX_NODES, MAX_EDGES = 96, 192  # ui/dashboard/flow_graph.mjs
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_METRICS = ("cpu", "ram", "gpu")


class FlowValidationError(ValueError):
    def __init__(self, node_id: str, message: str) -> None:
        self.node_id = node_id
        super().__init__(f"Узел [{node_id}]. {message}")


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _text(value, limit=512):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit and "\0" not in value


def _validate_params(kind, action, params):
    """Check built-ins without invoking any handlers, including on inactive branches."""
    if kind == "trigger":
        if action not in ("default", "on_hotkey", "voice_command", "interval",
                          "check_hardware", "telemetry_threshold"):
            raise ValueError("Неизвестный триггер.")
        if action == "interval" and not _number(params.get("seconds"), 1, 86400):
            raise ValueError("Интервал должен быть от 1 до 86400 секунд.")
        if action == "voice_command" and not _text(params.get("phrase")):
            raise ValueError("Укажите фразу для запуска.")
        if action == "on_hotkey" and "shortcut" in params and not _text(params["shortcut"]):
            raise ValueError("Укажите сочетание клавиш.")
    elif kind == "condition":
        if action == "default":
            # Older graphs sometimes omit the predicate name.
            if "var_name" in params:
                action = "variable_equals"
            elif "process_name" in params:
                action = "process_running"
            elif any(k in params for k in ("metric", "operator", "op", "threshold", "target")):
                action = "telemetry"
            elif type(params.get("result", params.get("expected"))) is bool:
                return
            else:
                raise ValueError("Выберите условие.")
        if action == "time_range":
            if any(not isinstance(params.get(k), str) or not _TIME.fullmatch(params[k]) for k in ("start", "end")):
                raise ValueError("Укажите начало и конец в формате ЧЧ:ММ.")
        elif action == "variable_equals":
            if (not _text(params.get("var_name", "condition_var"))
                    or params.get("operator", params.get("op", "==")) not in ("==", "!=")):
                raise ValueError("Проверьте переменную и оператор сравнения.")
        elif action == "process_running":
            if not _text(params.get("process_name")):
                raise ValueError("Укажите имя процесса.")
        elif action not in ("telemetry_threshold", "telemetry"):
            raise ValueError("Неизвестное условие.")
    elif action == "launch_app":
        if set(params) != {"path"}:
            raise ValueError("Укажите только путь к EXE без аргументов.")
        local_executable(params["path"], system_apps=True)
    elif action == "open_url":
        if set(params) != {"url"}:
            raise ValueError("Укажите только адрес сайта.")
        web_url(params["url"])
    elif action == "delay":
        if (set(params) not in ({"ms"}, {"milliseconds"})
                or not _number(params.get("milliseconds", params.get("ms")), 0, 60000)):
            raise ValueError("Задержка должна быть от 0 до 60000 мс.")
    elif action in ("speak", "speak_tts"):
        if not _text(params.get("text"), 4096) or ("voice_id" in params and not _text(params["voice_id"], 160)):
            raise ValueError("Проверьте текст для озвучивания и идентификатор голоса.")
    elif action == "notification":
        if any(not _text(params[k]) for k in ("title", "message", "msg") if k in params):
            raise ValueError("Проверьте заголовок и текст уведомления.")
    elif action == "check_hardware":
        metrics = params.get("metrics", [])
        if not isinstance(metrics, list) or len(metrics) > 3 or any(m not in _METRICS for m in metrics):
            raise ValueError("Выберите CPU, RAM или GPU.")

    if kind in ("trigger", "condition") and action in ("telemetry", "telemetry_threshold", "check_hardware"):
        if (params.get("metric", "cpu") not in _METRICS
                or params.get("operator", params.get("op", ">")) not in (">", "<", "==", "!=", ">=", "<=")
                or ("val" in params and not _number(params["val"], 0, 100))
                or not _number(params.get("threshold", params.get("target", 80)), 0, 100)):
            raise ValueError("Проверьте показатель, оператор и порог нагрузки.")


# ---------------------------------------------------------------------------
# Flow Engine Class
# ---------------------------------------------------------------------------
class FlowEngine:
    """Asynchronous and synchronous Directed Acyclic Graph (DAG) scenario execution engine."""

    def __init__(self, action_handlers: Optional[Dict[str, Callable[[Dict[str, Any], Dict[str, Any]], Any]]] = None) -> None:
        self.action_handlers: Dict[str, Callable[[Dict[str, Any], Dict[str, Any]], Any]] = {}
        self.flows_catalog: Dict[str, Dict[str, Any]] = {}
        self.execution_logs: List[str] = []

        # 1. Register default built-in action handlers
        self._register_default_handlers()

        # 2. Register custom injected handlers (if provided)
        if action_handlers:
            self.action_handlers.update(action_handlers)

        # 3. Load default workflows into catalog
        self.load_default_flows()

    # -----------------------------------------------------------------------
    # Handler Registration
    # -----------------------------------------------------------------------
    def register_action(self, name: str, handler: Callable[[Dict[str, Any], Dict[str, Any]], Any]) -> None:
        """Register or override an action handler function."""
        self.action_handlers[name] = handler

    def _register_default_handlers(self) -> None:
        """Set up standard action handlers for speak, telemetry, notifications, etc."""
        def handle_speak(params: Dict[str, Any], ctx: Dict[str, Any]) -> Any:
            raise RuntimeError("Голосовой сервис не подключён.")

        def handle_check_hardware(params: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, float]:
            from astra_assistant.app import core_ffi
            metrics = core_ffi.get_hardware_metrics()
            if not metrics:
                raise RuntimeError("Телеметрия недоступна.")
            ctx["telemetry"] = metrics
            for metric in _METRICS:
                key = f"{metric}_percent"
                ctx[key] = metrics.get(key, metrics.get(metric, 0.0))
            return metrics

        def handle_notification(params: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, str]:
            title = params.get("title", "Astra Assistant")
            msg = params.get("message", params.get("msg", ""))
            return {"title": title, "message": msg}

        def handle_open_url(params: Dict[str, Any], ctx: Dict[str, Any]) -> None:
            if offline():
                raise RuntimeError("В автономном режиме открытие сайта отключено.")
            try:
                opened = webbrowser.open(web_url(params["url"]))
            except Exception as exc:
                # Browser exceptions can contain the full URL, including private query values.
                raise RuntimeError("Не удалось открыть сайт в браузере.") from exc
            if not opened:
                raise RuntimeError("Браузер не принял адрес сайта.")

        def handle_launch_app(params: Dict[str, Any], ctx: Dict[str, Any]) -> None:
            path = local_executable(params["path"], system_apps=True)
            try:
                subprocess.Popen([str(path)], shell=False)
            except OSError as exc:
                raise RuntimeError("Не удалось запустить программу. Проверьте файл и права доступа.") from exc

        def handle_delay(params: Dict[str, Any], ctx: Dict[str, Any]) -> None:
            ms = params.get("milliseconds", params.get("ms", 100))
            time.sleep(ms / 1000.0)

        self.action_handlers["speak"] = handle_speak
        self.action_handlers["speak_tts"] = handle_speak
        self.action_handlers["check_hardware"] = handle_check_hardware
        self.action_handlers["notification"] = handle_notification
        self.action_handlers["open_url"] = handle_open_url
        self.action_handlers["launch_app"] = handle_launch_app
        self.action_handlers["delay"] = handle_delay

    # -----------------------------------------------------------------------
    # Graph Validation & Cycle Detection
    # -----------------------------------------------------------------------
    def validate_graph(self, flow: Dict[str, Any]) -> None:
        """Validate flow JSON schema and guarantee acyclic DAG properties.

        Raises:
            ValueError: If schema is invalid, node IDs duplicate, or cycles exist.
        """
        if not isinstance(flow, dict):
            raise ValueError("Flow definition must be a dictionary")
        if "nodes" not in flow or not isinstance(flow["nodes"], list):
            raise ValueError("Flow must contain a 'nodes' list")

        if len(flow["nodes"]) > MAX_NODES:
            raise ValueError("Слишком много узлов сценария.")
        node_ids: Set[str] = set()
        kinds = {}
        for node in flow["nodes"]:
            if not isinstance(node, dict):
                raise ValueError("Узел должен быть объектом.")
            nid = node.get("id")
            if not isinstance(nid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", nid):
                raise ValueError("Every node must have a non-empty 'id'")
            if nid in node_ids:
                raise ValueError(f"Duplicate node ID detected: {nid}")
            node_ids.add(nid)
            kinds[nid] = node.get("type", "action")

        edges = flow.get("edges", [])
        if not isinstance(edges, list):
            raise ValueError("Flow 'edges' must be a list")
        if len(edges) > MAX_EDGES:
            raise ValueError("Слишком много связей сценария.")

        adj: Dict[str, List[str]] = {nid: [] for nid in node_ids}
        links = set()
        for edge in edges:
            if not isinstance(edge, dict):
                raise ValueError("Edge must be a dictionary")
            src = edge.get("from")
            dst = edge.get("to")
            if not isinstance(src, str) or not isinstance(dst, str) or src not in node_ids or dst not in node_ids:
                raise ValueError("Связь указывает на отсутствующий узел.")
            handle = edge.get("handle", edge.get("fromPort", "default"))
            if not isinstance(handle, str) or kinds[dst] == "trigger":
                raise FlowValidationError(src, "Недопустимая связь.")
            handle = handle.lower()
            if kinds[src] == "condition" and handle == "default":
                handle = "true"
            allowed = ("true", "false") if kinds[src] == "condition" else ("default",)
            if handle not in allowed or (src, dst, handle) in links:
                raise FlowValidationError(src, "Недопустимая или повторяющаяся ветвь.")
            links.add((src, dst, handle))
            adj[src].append(dst)

        # Cycle detection using 3-color DFS (0 = unvisited, 1 = visiting/grey, 2 = visited/black)
        visited: Dict[str, int] = {nid: 0 for nid in node_ids}

        def dfs(node: str) -> None:
            visited[node] = 1
            for neighbor in adj[node]:
                if visited[neighbor] == 1:
                    raise ValueError(f"Cycle detected in flow graph involving node: {neighbor}")
                if visited[neighbor] == 0:
                    dfs(neighbor)
            visited[node] = 2

        for nid in node_ids:
            if visited[nid] == 0:
                dfs(nid)

        for node in flow["nodes"]:
            nid = node["id"]
            kind = kinds[nid]
            action = node.get("action", node.get("subtype", "default"))
            params = node.get("params", node.get("config", {}))
            if (kind not in ("trigger", "condition", "action", "flow_control")
                    or not _text(action, 100) or node.get("error_policy", "stop") not in ("stop", "continue")
                    or ("subtype" in node and node["subtype"] != action)
                    or ("params" in node and "config" in node) or not isinstance(params, dict)):
                raise FlowValidationError(nid, "Проверьте тип узла, параметры и политику ошибки.")
            if ((kind in ("action", "flow_control") and not callable(self.action_handlers.get(action)))
                    or (kind == "flow_control" and action != "delay")):
                raise FlowValidationError(nid, "Неизвестное действие.")
            try:
                _validate_params(kind, action, params)
            except ValueError as exc:
                raise FlowValidationError(nid, str(exc)) from exc

    def prepare(self, flow: Dict[str, Any]) -> Dict[str, Any]:
        """Freeze validated input and check runtime prerequisites before the first action."""
        graph = copy.deepcopy(flow)
        self.validate_graph(graph)
        for node in graph["nodes"]:
            if node.get("type", "action") != "action":
                continue
            name = node.get("action", node.get("subtype"))
            if name == "open_url" and offline():
                raise FlowValidationError(node["id"], "В автономном режиме открытие сайта отключено.")
            if name == "launch_app":
                params = node.get("params", node.get("config"))
                path = local_executable(params["path"], system_apps=True)
                if not path.is_file():
                    raise FlowValidationError(node["id"], "Файл программы не найден.")
                params["path"] = str(path)
        return graph

    # -----------------------------------------------------------------------
    # Workflow Execution (Synchronous Entrypoint)
    # -----------------------------------------------------------------------
    def execute(self, flow: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute scenario DAG starting at trigger nodes.

        Returns:
            Dict containing:
                "success": bool
                "executed_nodes": List[str]
                "log": List[str]
                "context": Dict[str, Any]
                (plus "error" and "failed_node" on the first execution failure)
        """
        flow = self.prepare(flow)

        ctx = dict(context) if context is not None else {}
        nodes = flow.get("nodes", [])
        if not nodes:
            return {
                "success": True,
                "executed_nodes": [],
                "log": ["В сценарии нет узлов."],
                "context": ctx,
            }

        nodes_by_id: Dict[str, Dict[str, Any]] = {n["id"]: n for n in nodes}
        edges: List[Dict[str, Any]] = flow.get("edges", [])

        log: List[str] = []
        executed_nodes: List[str] = []
        failure = {}
        failed_nodes = []
        notifications = []

        # Find entry/starting nodes (trigger nodes if present, otherwise in-degree 0)
        trigger_nodes = [n["id"] for n in nodes if n.get("type") == "trigger"]
        if trigger_nodes:
            start_nodes = trigger_nodes
        else:
            dest_nodes = {e["to"] for e in edges}
            start_nodes = [n["id"] for n in nodes if n["id"] not in dest_nodes]
            if not start_nodes and nodes:
                start_nodes = [nodes[0]["id"]]

        queue: List[str] = list(start_nodes)
        visited_nodes: Set[str] = set()

        while queue:
            current_id = queue.pop(0)
            if current_id in visited_nodes:
                continue
            visited_nodes.add(current_id)

            node = nodes_by_id[current_id]
            node_type = node.get("type", "action")
            action_name = node.get("action", node.get("subtype", "default"))
            error_policy = node.get("error_policy", "stop")

            executed_nodes.append(current_id)

            branch_decision: Optional[bool] = None

            try:
                # 1. Trigger Node Evaluation
                if node_type == "trigger":
                    log.append(f"Начало сценария [{current_id}]")

                # 2. Condition Node Evaluation
                elif node_type == "condition":
                    params = node.get("params", node.get("config", {}))
                    branch_decision = self._evaluate_condition(action_name, params, ctx)
                    log.append(f"Условие [{current_id}] — {'да' if branch_decision else 'нет'}")

                # 3. Action Node Execution
                elif node_type in ("action", "flow_control"):
                    params = node.get("params", node.get("config", {}))
                    result = self.action_handlers[action_name](params, ctx)
                    if action_name == "notification" and isinstance(result, dict):
                        notifications.append(result)
                    log.append(f"Действие [{current_id}] выполнено")

            except Exception as e:
                err_msg = str(e) or "Не удалось выполнить шаг."
                log.append(f"Ошибка в узле [{current_id}]. {err_msg}")
                failed_nodes.append(current_id)
                if not failure:
                    failure = {"error": err_msg, "failed_node": current_id}
                if error_policy == "stop":
                    break
                log.append("Продолжаю выполнение по настройкам узла.")
                if node_type == "condition":
                    # An unavailable predicate cannot authorize both branches.
                    continue

            # Route edges to subsequent nodes
            for edge in edges:
                if edge.get("from") == current_id:
                    handle = str(edge.get("handle", edge.get("fromPort", "default"))).lower()
                    target_id = edge.get("to")
                    if not target_id:
                        continue

                    if branch_decision is not None:
                        # Follow matching condition branch
                        if branch_decision is True and handle in ("true", "default"):
                            queue.append(target_id)
                        elif branch_decision is False and handle == "false":
                            queue.append(target_id)
                    else:
                        queue.append(target_id)

        self.execution_logs.extend(log)
        return {
            "success": not failure,
            **failure,
            "failed_nodes": failed_nodes,
            "notifications": notifications,
            "executed_nodes": executed_nodes,
            "log": log,
            "context": ctx,
        }

    # -----------------------------------------------------------------------
    # Asynchronous Execution Support
    # -----------------------------------------------------------------------
    async def execute_async(self, flow: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Asynchronously execute flow graph in thread pool without blocking event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self.execute, flow, context)

    # -----------------------------------------------------------------------
    # Condition Evaluator
    # -----------------------------------------------------------------------
    def _evaluate_condition(self, action_name: str, params: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
        """Evaluate condition predicate based on params and runtime context."""
        op = params.get("operator", params.get("op"))

        if action_name == "time_range":
            now = time.strftime("%H:%M")
            start, end = params["start"], params["end"]
            return start <= now <= end if start <= end else now >= start or now <= end

        # Case 1: variable equality
        if action_name == "variable_equals" or (action_name == "default" and "var_name" in params):
            var_name = params.get("var_name", "condition_var")
            if var_name not in ctx and "actual" not in params:
                return False
            expected = params.get("expected", params.get("target", True))
            actual = ctx.get(var_name, params.get("actual", params.get("val")))
            condition_op = op or "=="
            if condition_op == "!=":
                return actual != expected
            return bool(actual == expected)

        # Case 2: process running check
        if action_name == "process_running" or (action_name == "default" and "process_name" in params):
            proc_name = params.get("process_name", "").strip().lower()
            if not proc_name:
                return False
            if "running_processes" in ctx:
                return proc_name in [p.lower() for p in ctx["running_processes"]]
            try:
                import psutil
                for proc in psutil.process_iter(["name"]):
                    try:
                        pname = (proc.info.get("name") or "").lower()
                        if pname == proc_name or pname == f"{proc_name}.exe":
                            return True
                    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                        continue
                return False
            except Exception as e:
                logger.debug(f"psutil process check error: {e}")
                return False

        # Case 3: telemetry threshold or operator comparison
        if "telemetry" in action_name or "metric" in params or op is not None or "threshold" in params or "target" in params:
            metric = params.get("metric", "cpu")
            target = float(params.get("threshold", params.get("target", 80.0)))
            val = float(ctx.get(f"{metric}_percent", ctx.get(metric, params.get("val", 0.0))))
            comparison_op = op or ">"
            if comparison_op == ">":
                return val > target
            elif comparison_op == ">=":
                return val >= target
            elif comparison_op == "<":
                return val < target
            elif comparison_op == "<=":
                return val <= target
            elif comparison_op == "!=":
                return val != target
            elif comparison_op == "==":
                return val == target
            return val == target

        # Case 4: direct explicit boolean flag
        if "result" in params:
            return bool(params["result"])

        return bool(params.get("expected", True))

    # -----------------------------------------------------------------------
    # Workflow Catalog Management
    # -----------------------------------------------------------------------
    def load_default_flows(self) -> None:
        """Load default pre-configured workflows from configuration."""
        for flow in config.workflows or DEFAULT_WORKFLOWS:
            fid = flow.get("id")
            if fid:
                self.flows_catalog[fid] = copy.deepcopy(flow)

    def get_flows(self) -> List[Dict[str, Any]]:
        """Return list of all registered workflow DAGs."""
        return list(self.flows_catalog.values())

    def get_flow(self, flow_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve a specific workflow by its ID."""
        return self.flows_catalog.get(flow_id)

    def save_flow(self, flow: Dict[str, Any]) -> str:
        """Validate and store a workflow DAG in catalog."""
        self.validate_graph(flow)
        fid = flow.get("id", f"flow_{int(time.time() * 1000)}")
        flow["id"] = fid
        self.flows_catalog[fid] = copy.deepcopy(flow)
        return fid

    def delete_flow(self, flow_id: str) -> bool:
        """Remove workflow from catalog."""
        if flow_id in self.flows_catalog:
            del self.flows_catalog[flow_id]
            return True
        return False

    def run_flow_by_id(self, flow_id: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute a registered workflow by its identifier."""
        flow = self.get_flow(flow_id)
        if not flow:
            return {
                "success": False,
                "error": f"Workflow with ID '{flow_id}' not found",
                "log": [f"Error: Unknown flow ID '{flow_id}'"],
            }
        return self.execute(flow, context=context)
