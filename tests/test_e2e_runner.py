"""Master E2E Test Suite Runner for Astra Desktop Assistant.

Discovers, categorizes, and executes all test suites across the 4-tier verification hierarchy:
- Tier 1: Category-Partition Testing
- Tier 2: Boundary Value Analysis (BVA)
- Tier 3: Pairwise Combinatorial Testing
- Tier 4: Real-World Workload Testing

Produces a formatted verification report and enforces exit code 0 on 100% pass.
"""

import os
import sys
import time
import unittest
from pathlib import Path
from typing import Dict, List, Tuple

# Ensure project root is in sys.path
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Import individual test modules
from astra_assistant.tests.test_core_integration import TestCoreIntegration
from astra_assistant.tests.test_bridge import TestBridge
from astra_assistant.tests.test_flow_engine import TestFlowEngine
from astra_assistant.tests.test_tts_fallback import TestTTSFallback
from astra_assistant.tests.test_ui_contracts import TestUIContracts
from astra_assistant.tests.test_tray_and_assets import TestTrayAndAssets


TEST_CLASSES = [
    TestCoreIntegration,
    TestBridge,
    TestFlowEngine,
    TestTTSFallback,
    TestUIContracts,
    TestTrayAndAssets,
]


def classify_tests_by_tier() -> Dict[str, unittest.TestSuite]:
    """Sorts all test cases into 4 tiers based on method naming convention."""
    loader = unittest.TestLoader()
    tiers = {
        "Tier 1 (Category-Partition)": unittest.TestSuite(),
        "Tier 2 (Boundary Value Analysis)": unittest.TestSuite(),
        "Tier 3 (Pairwise Combinatorial)": unittest.TestSuite(),
        "Tier 4 (Real-World Workloads)": unittest.TestSuite(),
        "General / Acceptance": unittest.TestSuite(),
    }

    for test_cls in TEST_CLASSES:
        test_names = loader.getTestCaseNames(test_cls)
        for name in test_names:
            case = test_cls(name)
            lower_name = name.lower()
            if "tier1" in lower_name:
                tiers["Tier 1 (Category-Partition)"].addTest(case)
            elif "tier2" in lower_name:
                tiers["Tier 2 (Boundary Value Analysis)"].addTest(case)
            elif "tier3" in lower_name:
                tiers["Tier 3 (Pairwise Combinatorial)"].addTest(case)
            elif "tier4" in lower_name:
                tiers["Tier 4 (Real-World Workloads)"].addTest(case)
            else:
                tiers["General / Acceptance"].addTest(case)

    return tiers


def run_tier(tier_name: str, suite: unittest.TestSuite) -> Tuple[int, int, int, List[str]]:
    """Runs a single test tier and returns (passed, failed, skipped, error_details)."""
    if suite.countTestCases() == 0:
        return 0, 0, 0, []

    import io
    stream = io.StringIO()
    runner = unittest.TextTestRunner(stream=stream, verbosity=0)
    result = runner.run(suite)

    failed = len(result.failures) + len(result.errors)
    skipped = len(result.skipped)
    passed = result.testsRun - failed - skipped

    errors = []
    for test, err in result.failures + result.errors:
        errors.append(f"FAILED: {test.id()}\n{err}")

    return passed, failed, skipped, errors


def run_all_e2e_tests() -> int:
    """Executes all tiers, displays formatted summary, and returns process exit code."""
    print("=" * 76)
    print("ASTRA DESKTOP ASSISTANT — MASTER AUTOMATED TEST SUITE RUNNER")
    print("=" * 76)
    print(f"Python Runtime: {sys.version.split()[0]} ({sys.platform})")
    print(f"Project Root:   {PROJECT_ROOT}")
    print("-" * 76)

    tiers = classify_tests_by_tier()
    start_time = time.time()

    total_passed = 0
    total_failed = 0
    total_skipped = 0
    all_errors = []

    for tier_name, suite in tiers.items():
        count = suite.countTestCases()
        if count == 0:
            continue

        passed, failed, skipped, errors = run_tier(tier_name, suite)
        total_passed += passed
        total_failed += failed
        total_skipped += skipped
        all_errors.extend(errors)

        status_str = "PASSED" if failed == 0 else "FAILED"
        print(f"[{tier_name:<34}] : {status_str:<6} ({passed}/{count} passed, {skipped} skipped)")

    duration = time.time() - start_time
    total_tests = total_passed + total_failed + total_skipped

    print("-" * 76)
    print(f"SUMMARY: Total Tests: {total_tests} | Passed: {total_passed} | Failed: {total_failed} | Skipped: {total_skipped}")
    print(f"Execution Duration: {duration:.3f} seconds")

    if all_errors:
        print("\n" + "=" * 76)
        print("FAILURE DETAILS:")
        print("=" * 76)
        for err in all_errors:
            print(err)
            print("-" * 76)
        print("\nOVERALL STATUS: FAILED")
        print("=" * 76)
        return 1

    print("OVERALL STATUS: 100% SUCCESS — ALL ACCEPTANCE CRITERIA SATISFIED")
    print("=" * 76)
    return 0


class TestE2ERunnerSuite(unittest.TestCase):
    """TestCase wrapper enabling unittest discovery of test_e2e_runner.py."""

    def test_run_complete_suite(self):
        exit_code = run_all_e2e_tests()
        self.assertEqual(exit_code, 0, "All tests in master runner must pass cleanly")


if __name__ == "__main__":
    exit_code = run_all_e2e_tests()
    sys.exit(exit_code)
