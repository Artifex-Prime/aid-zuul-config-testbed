"""The two VM nodes' launcher records (AIDepartment#2695): Zuul 14.3.0 registers a static node once, from its label as
it is then, and keeps that record while the node stays in its provider. A label change (host-key-checking) reaches the
node only through a new record: the node leaves its provider (the launcher deregisters and deletes it), then comes back
(registered afresh). These tests run Zuul's own launcher methods, taken from the installed zuul/launcher/server.py's
source (as test_rehearsal.py takes JobGraph: the tests install Zuul with --no-deps, README.md, "Tests"), against
stand-ins for its ZooKeeper API."""
import ast
import contextlib
import importlib.util
import os
import types
import unittest
import uuid

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PROJECT = "github.com%2Fkristofk%2Faid-zuul-config"
# The records as zuul-web listed them on 2026-12-02 (/api/tenant/aid/nodes), by provider.
LIVE = {"aid-thunderbox-staging": ("staging-node.zuul-staging.svc.cluster.local", "ee429492eb7d5716ba27c3078b937930"),
        "aid-thunderbox-rehearsal": ("rehearsal-node.zuul-staging.svc.cluster.local", "3fa6f15d697653e8822eeef2873e9c49")}


class NodeExistsError(Exception):
    pass


def zuul_source(relative, functions=(), constants=()):
    """Functions (methods of any class) and module constants from an installed Zuul module's source, compiled alone."""
    spec = importlib.util.find_spec("zuul")
    if spec is None:
        raise RuntimeError('no Zuul: install tests/zuul-requirements.txt (README.md, "Tests")')
    path = os.path.join(os.path.dirname(spec.origin), relative)
    with open(path) as handle:
        tree = ast.parse(handle.read(), path)
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in functions:
            namespace = {"NodeExistsError": NodeExistsError}
            exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), namespace)
            found[node.name] = namespace[node.name]
        if isinstance(node, ast.Assign) and any(getattr(target, "id", None) in constants for target in node.targets):
            namespace = {"uuid": uuid}
            exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), namespace)
            found.update({name: namespace[name] for name in constants if name in namespace})
    missing = (set(functions) | set(constants)) - set(found)
    if missing:
        raise RuntimeError(f"not in Zuul's {relative}: {sorted(missing)}")
    return found


ZUUL = {**zuul_source("launcher/server.py", functions=("_registerStaticNodes", "_deRegisterStaticNodes")),
        **zuul_source("driver/static/staticprovider.py", constants=("NODE_NAMESPACE",))}


def providers():
    with open(os.path.join(ROOT, "zuul.d", "providers.yaml")) as handle:
        items = yaml.safe_load(handle)
    return {item["provider"]["name"]: item["provider"] for item in items if "provider" in item}


def node_id(provider, node):
    """A static node's record id, as Zuul's StaticProvider makes it: the provider, the node's name, port and user."""
    key = " ".join([f"{CONFIG_PROJECT}/{provider['name']}", node["name"], str(node.get("connection-port", 22)),
                    str(node.get("username") or provider["images"][0]["username"])])
    return uuid.uuid5(ZUUL["NODE_NAMESPACE"], key).hex


class Launcher:
    """A stand-in for Zuul's launcher where its static-node methods reach out: the records it holds, the registrations
    it asks for, the states it sets."""

    def __init__(self, records=()):
        self.records = {record.uuid: record for record in records}
        self.requested = []
        self.states = []
        self.log = types.SimpleNamespace(info=lambda *args: None)
        self.api = types.SimpleNamespace(getProviderNode=self.records.get, getProviderNodes=lambda: list(self.records.values()))

    def createZKContext(self, lock, log):
        return contextlib.nullcontext()

    def _requestNode(self, label, request, provider, log, ctx, static_node=None):
        self.requested.append((static_node.node_id, label.host_key_checking))

    def _bestEffortLockAndSetNodeState(self, ctx, node, state, log):
        self.states.append((node.uuid, state))


def record(provider_name, uuid_hex):
    return types.SimpleNamespace(uuid=uuid_hex, provider=f"{CONFIG_PROJECT}/{provider_name}", main_node_id=None,
                                 State=types.SimpleNamespace(DEREGISTER="deregister"))


def provider_object(provider):
    """The parsed provider as the launcher's methods read it: its canonical name, its nodes by id, its labels."""
    labels = {label["name"]: types.SimpleNamespace(host_key_checking=label.get("host-key-checking", True))
              for label in provider["labels"]}
    nodes = {node_id(provider, node): types.SimpleNamespace(node_id=node_id(provider, node), label=node["label"])
             for node in provider["nodes"]}
    return types.SimpleNamespace(canonical_name=f"{CONFIG_PROJECT}/{provider['name']}", nodes=nodes, labels=labels)


class NodeRecordTest(unittest.TestCase):

    def test_the_record_ids_are_zuuls(self):
        # The formula reproduces the live records' ids, so these tests speak of the records the launcher holds.
        for name, (host, live) in LIVE.items():
            provider = {"name": name, "images": [{"username": "zuul"}]}
            self.assertEqual(node_id(provider, {"name": host, "connection-port": 22}), live, name)

    def test_a_node_left_in_its_provider_keeps_its_record_whatever_its_label_becomes(self):
        # Why the retirement is needed: a record that exists is never registered again, so its host_key_checking stays.
        provider = {"name": "aid-thunderbox-staging", "images": [{"username": "zuul"}],
                    "nodes": [{"name": LIVE["aid-thunderbox-staging"][0], "label": "aid-staging-node", "connection-port": 22}],
                    "labels": [{"name": "aid-staging-node", "host-key-checking": False}]}
        launcher = Launcher([record("aid-thunderbox-staging", LIVE["aid-thunderbox-staging"][1])])
        ZUUL["_registerStaticNodes"](launcher, provider_object(provider))
        ZUUL["_deRegisterStaticNodes"](launcher, provider_object(provider))
        self.assertEqual(launcher.requested, [], "an existing record is not registered again")
        self.assertEqual(launcher.states, [], "nor deregistered while its node is in the provider")

    def test_this_configuration_retires_or_registers_both_vm_nodes(self):
        configured = providers()
        launcher = Launcher([record(name, live) for name, (_, live) in LIVE.items()])
        for name in LIVE:
            ZUUL["_deRegisterStaticNodes"](launcher, provider_object(configured[name]))
        if all(not configured[name]["nodes"] for name in LIVE):
            # The retirement (this pull request): both records deregistered, which the launcher then deletes.
            self.assertEqual(sorted(launcher.states), sorted((live, "deregister") for _, live in LIVE.values()))
        else:
            # The return: each node registered afresh, once its old record is gone, with its label's host-key-checking.
            self.assertEqual(launcher.states, [], "a node in its provider is not deregistered")
            fresh = Launcher()
            for name in LIVE:
                ZUUL["_registerStaticNodes"](fresh, provider_object(configured[name]))
            self.assertEqual(sorted(fresh.requested), sorted((live, False) for _, live in LIVE.values()))


if __name__ == "__main__":
    unittest.main()
