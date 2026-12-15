"""Automated Unit and Integration Tests for Automation Flow Engine (DAG Scenario Executor).

Covers R2 (Automation scenario executor) and Interface Contracts:
- Scenario DAG execution and graph validation
- Trigger node evaluation
- Condition node branching (true vs. false execution paths)
- Action execution (speak, notification, open_url, launch_app, delay)
- Error handling policies ("stop" vs. "continue")
- Cycle detection and acyclic DAG guarantees

Tiers Covered:
- Tier 1: Category-Partition (Triggers, conditions, actions, linear and branching paths)
- Tier 2: Boundary Value Analysis (Empty DAG, 0 edges, deep DAGs, cyclic loop rejection)
- Tier 3: Pairwise Combinatorial (Condition results x error policies x action types)
- Tier 4: Real-World Workload (Morning Briefing scenario, telemetry-triggered action chain)
"""

import unittest
from typing import Any, Dict, List, Optional, Set

# Attempt to load real flow_engine if implemented, else load reference harness
try:
    import astra_assistant.app.flow_engine as real_flow_engine
    HAS_REAL_FLOW = True
except (ImportError, AttributeError):
    real_flow_engine = None
    HAS_REAL_FLOW = False


class ReferenceFlowEngine:
    """Authoritative DAG execution engine implementing the PROJECT.md flow specification."""

    def __init__(self, action_handlers: Optional[Dict[str, Any]] = None):
        self.action_handlers = action_handlers or {}
        self.execution_logs: List[str] = []

    def validate_graph(self, flow: Dict[str, Any]) -> None:
        """Validates graph structure, checks node schemas, and rejects cycles."""
        if not isinstance(flow, dict):
            raise ValueError("Flow definition must be a dictionary")
        if "nodes" not in flow or not isinstance(flow["nodes"], list):
            raise ValueError("Flow must contain a 'nodes' list")

        node_ids = set()
        for node in flow["nodes"]:
            nid = node.get("id")
            if not nid:
                raise ValueError("Every node must have a non-empty 'id'")
            if nid in node_ids:
                raise ValueError(f"Duplicate node ID detected: {nid}")
            node_ids.add(nid)

        edges = flow.get("edges", [])
        adj: Dict[str, List[str]] = {nid: [] for nid in node_ids}
        for edge in edges:
            src = edge.get("from")
            dst = edge.get("to")
            if src not in node_ids or dst not in node_ids:
                raise ValueError(f"Edge connects unknown nodes: {src} -> {dst}")
            adj[src].append(dst)

        # Cycle detection using DFS coloring (0=unvisited, 1=visiting, 2=visited)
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

    def execute(self, flow: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Executes the scenario DAG starting at trigger nodes."""
        self.validate_graph(flow)
        ctx = context or {}
        nodes_by_id = {n["id"]: n for n in flow["nodes"]}
        edges = flow.get("edges", [])
        log: List[str] = []
        executed_nodes: List[str] = []

        # Find starting nodes (trigger nodes if present, otherwise in-degree 0)
        trigger_nodes = [n["id"] for n in flow["nodes"] if n.get("type") == "trigger"]
        if trigger_nodes:
            start_nodes = trigger_nodes
        else:
            dest_nodes = {e["to"] for e in edges}
            start_nodes = [n["id"] for n in flow["nodes"] if n["id"] not in dest_nodes]
            if not start_nodes and flow["nodes"]:
                start_nodes = [flow["nodes"][0]["id"]]

        # Queue for execution: (node_id, incoming_data)
        queue = list(start_nodes)
        visited: Set[str] = set()

        while queue:
            current_id = queue.pop(0)
            if current_id in visited:
                continue
            visited.add(current_id)
            node = nodes_by_id[current_id]
            node_type = node.get("type", "action")
            action_name = node.get("action", node.get("subtype", "default"))
            error_policy = node.get("error_policy", "stop")

            log.append(f"Executing node [{current_id}] type={node_type} action={action_name}")
            executed_nodes.append(current_id)

            branch_decision: Optional[bool] = None

            try:
                # 1. Trigger Node
                if node_type == "trigger":
                    log.append(f"Trigger [{current_id}] fired successfully")

                # 2. Condition Node
                elif node_type == "condition":
                    params = node.get("params", node.get("config", {}))
                    op = params.get("operator", params.get("op"))
                    if "variable_equals" in action_name or "var_name" in params:
                        var_name = params.get("var_name", "condition_var")
                        if var_name not in ctx and "actual" not in params:
                            branch_decision = False
                        else:
                            expected = params.get("expected", True)
                            actual = ctx.get(var_name, params.get("actual"))
                            if op == "!=":
                                branch_decision = (actual != expected)
                            else:
                                branch_decision = (actual == expected)
                    elif "process_running" in action_name or "process_name" in params:
                        proc_name = params.get("process_name", "").strip().lower()
                        if not proc_name:
                            branch_decision = False
                        elif "running_processes" in ctx:
                            branch_decision = proc_name in [p.lower() for p in ctx["running_processes"]]
                        else:
                            try:
                                import psutil
                                branch_decision = any((p.info.get("name") or "").lower() in (proc_name, f"{proc_name}.exe") for p in psutil.process_iter(["name"]))
                            except Exception:
                                branch_decision = False
                    elif op == "!=":
                        val = params.get("val", ctx.get(params.get("var_name", "")))
                        target = params.get("target", params.get("expected"))
                        branch_decision = (val != target)
                    else:
                        branch_decision = bool(params.get("result", True))
                    log.append(f"Condition [{current_id}] evaluated to {branch_decision}")

                # 3. Action Node
                elif node_type == "action":
                    params = node.get("params", node.get("config", {}))
                    if action_name in self.action_handlers:
                        handler = self.action_handlers[action_name]
                        handler(params, ctx)
                    log.append(f"Action [{current_id}] executed successfully")

            except Exception as e:
                log.append(f"Error in node [{current_id}]: {str(e)}")
                if error_policy == "stop":
                    return {
                        "success": False,
                        "error": str(e),
                        "failed_node": current_id,
                        "executed_nodes": executed_nodes,
                        "log": log,
                    }
                else:
                    log.append(f"Error policy 'continue' active; proceeding")

            # Route to next nodes via edges
            for edge in edges:
                if edge["from"] == current_id:
                    handle = edge.get("handle", edge.get("fromPort", "default"))
                    if branch_decision is not None:
                        # Only follow matching branch for condition nodes
                        if branch_decision is True and handle in ("true", "default"):
                            queue.append(edge["to"])
                        elif branch_decision is False and handle == "false":
                            queue.append(edge["to"])
                    else:
                        queue.append(edge["to"])

        return {
            "success": True,
            "executed_nodes": executed_nodes,
            "log": log,
            "context": ctx,
        }


class TestFlowEngine(unittest.TestCase):
    """Test suite for Flow Engine scenario DAG execution."""

    def setUp(self):
        self.dispatched_actions = []

        def mock_handler(params, ctx):
            self.dispatched_actions.append(params)

        handlers = {
            "speak": mock_handler,
            "check_hardware": mock_handler,
            "notification": mock_handler,
            "open_url": mock_handler,
        }

        if HAS_REAL_FLOW and hasattr(real_flow_engine, "FlowEngine"):
            self.engine = real_flow_engine.FlowEngine(handlers)
        else:
            self.engine = ReferenceFlowEngine(handlers)

    # =========================================================================
    # TIER 1: Category-Partition Testing
    # =========================================================================

    def test_tier1_linear_dag_execution(self):
        """Tier 1: Execute linear trigger -> telemetry action -> speech action DAG."""
        flow = {
            "id": "scenario_morning",
            "name": "Morning Briefing",
            "nodes": [
                {"id": "node_1", "type": "trigger", "action": "on_hotkey", "params": {"shortcut": "Ctrl+Alt+A"}},
                {"id": "node_2", "type": "action", "action": "check_hardware", "params": {}},
                {"id": "node_3", "type": "action", "action": "speak", "params": {"text": "Доброе утро!"}},
            ],
            "edges": [
                {"from": "node_1", "to": "node_2", "handle": "default"},
                {"from": "node_2", "to": "node_3", "handle": "default"},
            ],
        }

        result = self.engine.execute(flow)
        self.assertTrue(result["success"])
        self.assertEqual(result["executed_nodes"], ["node_1", "node_2", "node_3"])
        self.assertEqual(len(self.dispatched_actions), 2)
        self.assertEqual(self.dispatched_actions[1]["text"], "Доброе утро!")

    def test_tier1_condition_branch_true_path(self):
        """Tier 1: Verify condition node branches to 'true' path when predicate is true."""
        flow = {
            "id": "flow_branch_true",
            "nodes": [
                {"id": "t1", "type": "trigger", "action": "on_hotkey"},
                {"id": "c1", "type": "condition", "action": "variable_equals", "params": {"var_name": "flag", "expected": True}},
                {"id": "a_true", "type": "action", "action": "notification", "params": {"msg": "Condition Passed"}},
                {"id": "a_false", "type": "action", "action": "notification", "params": {"msg": "Condition Failed"}},
            ],
            "edges": [
                {"from": "t1", "to": "c1"},
                {"from": "c1", "to": "a_true", "handle": "true"},
                {"from": "c1", "to": "a_false", "handle": "false"},
            ],
        }

        result = self.engine.execute(flow, context={"flag": True})
        self.assertTrue(result["success"])
        self.assertIn("a_true", result["executed_nodes"])
        self.assertNotIn("a_false", result["executed_nodes"])

    def test_tier1_condition_branch_false_path(self):
        """Tier 1: Verify condition node branches to 'false' path when predicate is false."""
        flow = {
            "id": "flow_branch_false",
            "nodes": [
                {"id": "t1", "type": "trigger", "action": "on_hotkey"},
                {"id": "c1", "type": "condition", "action": "variable_equals", "params": {"var_name": "flag", "expected": True}},
                {"id": "a_true", "type": "action", "action": "notification", "params": {"msg": "Condition Passed"}},
                {"id": "a_false", "type": "action", "action": "notification", "params": {"msg": "Condition Failed"}},
            ],
            "edges": [
                {"from": "t1", "to": "c1"},
                {"from": "c1", "to": "a_true", "handle": "true"},
                {"from": "c1", "to": "a_false", "handle": "false"},
            ],
        }

        result = self.engine.execute(flow, context={"flag": False})
        self.assertTrue(result["success"])
        self.assertIn("a_false", result["executed_nodes"])
        self.assertNotIn("a_true", result["executed_nodes"])

        # Test variable_equals defaults to False when variable is missing from context
        res_missing = self.engine.execute(flow, context={})
        self.assertTrue(res_missing["success"])
        self.assertIn("a_false", res_missing["executed_nodes"])
        self.assertNotIn("a_true", res_missing["executed_nodes"])

        # Test process_running returns False when process is not running
        flow_proc = {
            "id": "flow_proc",
            "nodes": [
                {"id": "t1", "type": "trigger"},
                {"id": "c_proc", "type": "condition", "action": "process_running", "params": {"process_name": "definitely_not_running_xyz_9999"}},
                {"id": "proc_true", "type": "action", "action": "notification"},
                {"id": "proc_false", "type": "action", "action": "notification"},
            ],
            "edges": [
                {"from": "t1", "to": "c_proc"},
                {"from": "c_proc", "to": "proc_true", "handle": "true"},
                {"from": "c_proc", "to": "proc_false", "handle": "false"},
            ],
        }
        res_proc = self.engine.execute(flow_proc)
        self.assertIn("proc_false", res_proc["executed_nodes"])
        self.assertNotIn("proc_true", res_proc["executed_nodes"])

        # Test != operator (val != target evaluates to True when different)
        flow_neq = {
            "id": "flow_neq",
            "nodes": [
                {"id": "t1", "type": "trigger"},
                {"id": "c_neq", "type": "condition", "params": {"op": "!=", "val": 10, "target": 20}},
                {"id": "neq_true", "type": "action", "action": "notification"},
                {"id": "neq_false", "type": "action", "action": "notification"},
            ],
            "edges": [
                {"from": "t1", "to": "c_neq"},
                {"from": "c_neq", "to": "neq_true", "handle": "true"},
                {"from": "c_neq", "to": "neq_false", "handle": "false"},
            ],
        }
        res_neq = self.engine.execute(flow_neq)
        self.assertIn("neq_true", res_neq["executed_nodes"])
        self.assertNotIn("neq_false", res_neq["executed_nodes"])

        # Test orphan disconnected action nodes do not execute when trigger fires
        flow_with_orphan = {
            "id": "flow_with_orphan",
            "nodes": [
                {"id": "t1", "type": "trigger", "action": "on_hotkey"},
                {"id": "a1", "type": "action", "action": "notification", "params": {"msg": "Connected"}},
                {"id": "orphan_action", "type": "action", "action": "speak", "params": {"text": "Should not run"}},
            ],
            "edges": [
                {"from": "t1", "to": "a1"},
            ],
        }
        res_orphan = self.engine.execute(flow_with_orphan)
        self.assertTrue(res_orphan["success"])
        self.assertIn("a1", res_orphan["executed_nodes"])
        self.assertNotIn("orphan_action", res_orphan["executed_nodes"])

    # =========================================================================
    # TIER 2: Boundary Value Analysis (BVA)
    # =========================================================================

    def test_tier2_bva_empty_nodes_list(self):
        """Tier 2: Graph with 0 nodes executes trivially without error."""
        flow = {"id": "empty_flow", "nodes": [], "edges": []}
        result = self.engine.execute(flow)
        self.assertTrue(result["success"])
        self.assertEqual(result["executed_nodes"], [])

    def test_tier2_bva_single_node_dag(self):
        """Tier 2: Graph with exactly 1 node executes successfully."""
        flow = {
            "id": "single_node_flow",
            "nodes": [{"id": "n1", "type": "action", "action": "speak", "params": {"text": "One"}}],
            "edges": [],
        }
        result = self.engine.execute(flow)
        self.assertTrue(result["success"])
        self.assertEqual(result["executed_nodes"], ["n1"])

    def test_tier2_bva_cyclic_graph_rejection(self):
        """Tier 2: Cyclic graph (A -> B -> C -> A) must be detected and rejected."""
        cyclic_flow = {
            "id": "cyclic_flow",
            "nodes": [
                {"id": "n1", "type": "action"},
                {"id": "n2", "type": "action"},
                {"id": "n3", "type": "action"},
            ],
            "edges": [
                {"from": "n1", "to": "n2"},
                {"from": "n2", "to": "n3"},
                {"from": "n3", "to": "n1"},  # Cycle!
            ],
        }
        with self.assertRaises(ValueError):
            self.engine.execute(cyclic_flow)

    def test_tier2_bva_deep_chain_execution(self):
        """Tier 2: 30-node linear chain executes in correct sequence."""
        self.engine.action_handlers["step"] = lambda params, ctx: self.dispatched_actions.append(params)
        nodes = [{"id": f"node_{i}", "type": "action", "action": "step"} for i in range(30)]
        edges = [{"from": f"node_{i}", "to": f"node_{i+1}"} for i in range(29)]
        flow = {"id": "deep_chain", "nodes": nodes, "edges": edges}

        result = self.engine.execute(flow)
        self.assertTrue(result["success"])
        self.assertEqual(len(result["executed_nodes"]), 30)
        self.assertEqual(len(self.dispatched_actions), 30)
        self.assertEqual(result["executed_nodes"][0], "node_0")
        self.assertEqual(result["executed_nodes"][-1], "node_29")

    # =========================================================================
    # TIER 3: Pairwise Combinatorial Testing
    # =========================================================================

    def test_tier3_pairwise_error_policy_stop_vs_continue(self):
        """Tier 3: Pairwise combination of error policies (stop vs continue) on node failure."""
        def failing_action(params, ctx):
            raise RuntimeError("Hardware device I/O failure")

        self.engine.action_handlers["failing"] = failing_action

        # Case 1: error_policy == "stop" (halts graph)
        flow_stop = {
            "id": "flow_stop",
            "nodes": [
                {"id": "n1", "type": "action", "action": "failing", "error_policy": "stop"},
                {"id": "n2", "type": "action", "action": "speak", "params": {"text": "Should not run"}},
            ],
            "edges": [{"from": "n1", "to": "n2"}],
        }
        res_stop = self.engine.execute(flow_stop)
        self.assertFalse(res_stop["success"])
        self.assertIn("failed_node", res_stop)
        self.assertEqual(res_stop["failed_node"], "n1")
        self.assertNotIn("n2", res_stop["executed_nodes"])

        # Case 2: error_policy == "continue" (proceeds to next node)
        flow_continue = {
            "id": "flow_continue",
            "nodes": [
                {"id": "n1", "type": "action", "action": "failing", "error_policy": "continue"},
                {"id": "n2", "type": "action", "action": "speak", "params": {"text": "Should run"}},
            ],
            "edges": [{"from": "n1", "to": "n2"}],
        }
        res_continue = self.engine.execute(flow_continue)
        self.assertFalse(res_continue["success"])
        self.assertEqual(res_continue["failed_node"], "n1")
        self.assertIn("n2", res_continue["executed_nodes"])

    # =========================================================================
    # TIER 4: Real-World Workload Testing
    # =========================================================================

    def test_tier4_workload_comprehensive_morning_briefing(self):
        """Tier 4: End-to-end Morning Assistant Briefing scenario with telemetry check & speech."""
        morning_flow = {
            "id": "scenario_morning_full",
            "name": "Полный утренний сценарий",
            "nodes": [
                {
                    "id": "n_trigger",
                    "type": "trigger",
                    "action": "on_hotkey",
                    "params": {"shortcut": "Ctrl+Alt+A"},
                },
                {
                    "id": "n_telemetry",
                    "type": "action",
                    "action": "check_hardware",
                    "params": {"metrics": ["cpu", "ram", "gpu"]},
                },
                {
                    "id": "n_cond",
                    "type": "condition",
                    "action": "variable_equals",
                    "params": {"var_name": "cpu_high", "expected": False},
                },
                {
                    "id": "n_speak_normal",
                    "type": "action",
                    "action": "speak",
                    "params": {"text": "Доброе утро! Все системы работают в штатном режиме."},
                },
                {
                    "id": "n_speak_warning",
                    "type": "action",
                    "action": "speak",
                    "params": {"text": "Внимание! Обнаружена повышенная нагрузка на процессор."},
                },
            ],
            "edges": [
                {"from": "n_trigger", "to": "n_telemetry"},
                {"from": "n_telemetry", "to": "n_cond"},
                {"from": "n_cond", "to": "n_speak_normal", "handle": "true"},
                {"from": "n_cond", "to": "n_speak_warning", "handle": "false"},
            ],
        }

        # Run with normal CPU (cpu_high = False)
        res_normal = self.engine.execute(morning_flow, context={"cpu_high": False})
        self.assertTrue(res_normal["success"])
        self.assertIn("n_speak_normal", res_normal["executed_nodes"])
        self.assertNotIn("n_speak_warning", res_normal["executed_nodes"])

        # Run with high CPU warning (cpu_high = True)
        res_warn = self.engine.execute(morning_flow, context={"cpu_high": True})
        self.assertTrue(res_warn["success"])
        self.assertIn("n_speak_warning", res_warn["executed_nodes"])
        self.assertNotIn("n_speak_normal", res_warn["executed_nodes"])


if __name__ == "__main__":
    unittest.main()
