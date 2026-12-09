"""Check-only recheck comment trigger in zuul.d/pipelines.yaml (AIDepartment#2243).

Runs Zuul 14.3.0's own status-matching method (`GithubRefFilter.matchesRequiredStatuses`, compiled alone from the
installed Zuul source as test_node_records.py compiles launcher methods) and `re2` against the triggers in
zuul.d/pipelines.yaml. Full trigger/require schema and GithubEventFilter validation also run in the pinned Zuul
scheduler container via AIDepartment's ci/zuul/testbed/check-github-gate.py.
"""
import ast
import importlib.util
import os
import types
import unittest

import re2
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FalseWithReason:
    def __init__(self, reason):
        self.reason = reason

    def __bool__(self):
        return False


def zuul_method(relative, name):
    spec = importlib.util.find_spec("zuul")
    if spec is None:
        raise RuntimeError('no Zuul: install tests/zuul-requirements.txt (README.md, "Tests")')
    path = os.path.join(os.path.dirname(spec.origin), relative)
    with open(path) as handle:
        tree = ast.parse(handle.read(), path)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            namespace = {"re2": re2, "FalseWithReason": FalseWithReason}
            exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), namespace)
            return namespace[name]
    raise RuntimeError(f"{name} not in Zuul's {relative}")


MATCHES_REQUIRED_STATUSES = zuul_method("driver/github/githubmodel.py", "matchesRequiredStatuses")


def load_pipelines():
    with open(os.path.join(ROOT, "zuul.d", "pipelines.yaml")) as handle:
        items = yaml.safe_load(handle)
    return {item["pipeline"]["name"]: item["pipeline"] for item in items if "pipeline" in item}


class RecheckPipelineTest(unittest.TestCase):
    def setUp(self):
        self.pipelines = load_pipelines()
        self.check = self.pipelines["check"]
        self.gate = self.pipelines["gate"]

    def _check_comment_triggers(self):
        return [t for t in self.check["trigger"]["github"] if t.get("action") == "comment"]

    def test_check_has_strict_recheck_trigger_and_trust_guard(self):
        triggers = self.check["trigger"]["github"]
        self.assertEqual(len(triggers), 2)
        self.assertEqual(triggers[0], {
            "event": "pull_request",
            "action": ["opened", "changed"],
            "permission": "write",
        })
        comment_triggers = self._check_comment_triggers()
        self.assertEqual(len(comment_triggers), 1)
        recheck = comment_triggers[0]
        self.assertEqual(recheck["event"], "pull_request")
        self.assertEqual(recheck["action"], "comment")
        self.assertEqual(recheck["comment"], r"(?i)^\s*recheck\s*$")
        self.assertEqual(recheck["permission"], "write")
        self.assertEqual(recheck["require"], {
            "open": True,
            "current-patchset": True,
            "status": "aid-zuul:aid/check:.*",
        })
        # check must never affect gate, nor add reopened or check_run re-run triggers.
        self.assertNotIn("supercedes", self.check)
        for trigger in triggers:
            actions = trigger.get("action")
            actions = actions if isinstance(actions, list) else [actions]
            self.assertNotIn("reopened", actions)
            self.assertNotEqual(trigger.get("event"), "check_run")

    def test_recheck_comment_matching_is_strict_and_isolated_from_gate(self):
        recheck_pattern = self._check_comment_triggers()[0]["comment"]
        gate_comment_triggers = [t for t in self.gate["trigger"]["github"] if t.get("action") == "comment"]
        self.assertEqual(len(gate_comment_triggers), 1)
        regate_pattern = gate_comment_triggers[0]["comment"]

        for matching in ("recheck", "RECHECK", "Recheck", "  recheck  ", "\nrecheck\n", "\trecheck\r\n"):
            with self.subTest(matching=matching):
                self.assertIsNotNone(re2.search(recheck_pattern, matching))
                self.assertIsNone(re2.search(regate_pattern, matching))

        for non_matching in (
            "",
            "   ",
            "please recheck",
            "recheck please",
            "recheck\nsee #2243",
            "recheck: flaky test",
            "recheck.",
            "regate",
            "check-external",
        ):
            with self.subTest(non_matching=non_matching):
                self.assertIsNone(re2.search(recheck_pattern, non_matching))

    def test_recheck_status_requirement_uses_zuul_fullmatch_and_blocks_unvouched_heads(self):
        required_status = self._check_comment_triggers()[0]["require"]["status"]
        ref_filter = types.SimpleNamespace(required_statuses=[required_status])

        for statuses in (
            ["aid-zuul:aid/check:failure"],
            ["aid-zuul:aid/check:cancelled"],
            ["aid-zuul:aid/check:success"],
            ["aid-zuul:aid/check:None"],
            ["other-app:lint:success", "aid-zuul:aid/check:failure"],
        ):
            with self.subTest(accepted=statuses):
                change = types.SimpleNamespace(status=statuses)
                self.assertTrue(MATCHES_REQUIRED_STATUSES(ref_filter, change))

        for statuses in (
            [],
            ["aid-zuul:aid/check-external:failure"],
            ["aid-zuul:aid/check-external:success"],
            ["aid-zuul:aid/gate:failure"],
            ["other-app:aid/check:failure"],
            ["aid-zuul:aid/check"],
        ):
            with self.subTest(rejected=statuses):
                change = types.SimpleNamespace(status=statuses)
                self.assertFalse(MATCHES_REQUIRED_STATUSES(ref_filter, change))


if __name__ == "__main__":
    unittest.main()
