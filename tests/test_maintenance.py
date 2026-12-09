"""Exercise the operator's maintenance patch in both directions on a private copy."""
from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "maintenance/suspend-admissions.patch"
FILES = ("zuul.d/pipelines.yaml", "zuul.d/scratch.yaml")
NORMAL = {
    "periodic-0200": {"timer": [{"time": "0 2 * * *"}]},
    "periodic-0300": {"timer": [{"time": "0 3 * * *"}]},
    "periodic-scratch": {"timer": [{"time": "0 * * * *"}]},
    "post": {"github": [{"event": "push", "ref": "^refs/heads/main$"}]},
}


def layout(directory):
    return [entry for name in FILES
            for entry in yaml.safe_load((directory / name).read_text())]


def affected(entries):
    return {p["name"]: p for entry in entries if (p := entry.get("pipeline"))
            and p["name"] in NORMAL}


class MaintenanceTest(unittest.TestCase):
    def test_suspend_and_restore(self):
        with tempfile.TemporaryDirectory() as work:
            checkout = Path(work)
            (checkout / "zuul.d").mkdir()
            for name in FILES:
                shutil.copyfile(ROOT / name, checkout / name)

            initial = layout(checkout)
            before = affected(initial)
            self.assertEqual(before.keys(), NORMAL.keys())
            suspended = all(p["trigger"] == {} for p in before.values())
            expected = deepcopy(initial)
            for name, pipeline in affected(expected).items():
                self.assertEqual(pipeline["trigger"], {} if suspended else NORMAL[name])
                pipeline["trigger"] = NORMAL[name] if suspended else {}

            # The same suite runs on the preparatory, activation and restoration commits.
            forward = ["git", "apply", str(PATCH)]
            reverse = ["git", "apply", "--reverse", str(PATCH)]
            first, second = (reverse, forward) if suspended else (forward, reverse)
            subprocess.run(first, cwd=checkout, check=True)
            self.assertEqual(layout(checkout), expected)
            subprocess.run(second, cwd=checkout, check=True)
            for name in FILES:
                self.assertEqual((checkout / name).read_bytes(), (ROOT / name).read_bytes())
