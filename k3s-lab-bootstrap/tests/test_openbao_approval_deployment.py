"""The approval service's objects at zero replicas, and the two checks of D10. All of it runs on rendered
objects, with the Python of Ansible. The name starts with `test_openbao_` so the CI shards collect it."""
import collections
import json
import re
import unittest
from pathlib import Path

import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.plugins.loader import init_plugin_loader
from ansible.template import Templar, trust_as_template

ROOT = Path(__file__).resolve().parent.parent
ROLES = ROOT / "roles/stack/operator"
ROLE = ROLES / "approval-service"
OPENBAO = ROLES / "openbao"
NETPOL = ROOT / "roles/base/network-policies"
APPROVAL_NS, OWNER_NS, REQUESTS_NS = "dmf-approval", "openbao", "dmf-setup-requests"
NODE = "node-a"
# The values the role leaves empty on purpose. Tests fill them with literals.
REQUIRED = {"approval_service_image": "registry.example/slim@sha256:" + "0" * 64,
            "approval_service_audit_owner_port": 9100, "approval_service_internal_port": 9200,
            "approval_service_page_name": "approval.example.test", "approval_service_page_port": 9300,
            "approval_service_page_connection_limit": 7}

init_plugin_loader()
LOADER = DataLoader()


def defaults(role):
    return LOADER.load_from_file(str(role / "defaults/main.yml"))


def fill(step, value):
    if isinstance(value, str):
        return step.template(trust_as_template(value)) if "{{" in value else value
    if isinstance(value, (dict, list)):
        return {k: fill(step, v) for k, v in value.items()} if isinstance(value, dict) else [fill(step, v) for v in value]
    return value


def resolve(variables):
    """Resolve every `{{ }}` reference in the variables, as Ansible does for role defaults."""
    for _ in range(5):
        step = Templar(loader=LOADER, variables=variables)
        variables = {k: fill(step, v) for k, v in variables.items()}
    return variables


def world(role, **extra):
    """The variables of a role's play: the OpenBao defaults, then the role's own, then `extra`."""
    base = {"groups": {"k3s_control": [NODE]}, "dmf_storage_class": "local-path"}
    openbao = resolve({**defaults(OPENBAO), **base, "role_path": str(OPENBAO)})
    if role == OPENBAO:
        return {**openbao, **extra}
    return resolve({**defaults(role), **REQUIRED, "approval_service_openbao_defaults": openbao, **base, "role_path": str(role), **extra})


def render(role, name, variables):
    text = (role / "templates" / name).read_text()
    out = Templar(loader=LOADER, variables=variables).template(trust_as_template(text))
    return out if isinstance(out, str) else yaml.safe_dump(out)


def docs(name, **extra):
    return list(yaml.safe_load_all(render(ROLE, name, world(ROLE, **extra))))


def one(name, kind, obj_name, **extra):
    (found,) = [d for d in docs(name, **extra) if d["kind"] == kind and d["metadata"]["name"] == obj_name]
    return found


def owner(**extra):
    return one("deployment-audit-owner.yml.j2", "Deployment", "approval-audit-owner", **extra)


def service(**extra):
    return one("deployment-service.yml.j2", "Deployment", "approval-service", **extra)


def all_docs(**extra):
    return [d for t in sorted((ROLE / "templates").glob("*.j2")) for d in docs(t.name, **extra)]


def role_tasks():
    return yaml.safe_load((ROLE / "tasks/main.yml").read_text())


def condition(task_name, **extra):
    """The truth of an assert task's conditions under the given variables."""
    task = next(t for t in role_tasks() if t["name"] == task_name)
    that = task["ansible.builtin.assert"]["that"]
    templar = Templar(loader=LOADER, variables=world(ROLE, **extra))
    return all(templar.template(trust_as_template("{{ " + c + " }}")) for c in ([that] if isinstance(that, str) else that))


class Deployments(unittest.TestCase):
    def test_no_replica_runs_by_default_and_both_roll_out_with_recreate(self):
        self.assertEqual([defaults(ROLE)[k] for k in ("approval_service_replicas", "approval_service_audit_owner_replicas")], [0, 0])
        self.assertEqual([(d["spec"]["replicas"], d["spec"]["strategy"]) for d in (service(), owner())], [(0, {"type": "Recreate"})] * 2)

    def test_both_pods_are_pinned_to_the_record_node(self):
        for extra, node in (({}, NODE), ({"openbao_record_node": "node-b"}, "node-b")):
            for d in (service(**extra), owner(**extra)):
                self.assertEqual(d["spec"]["template"]["spec"]["nodeSelector"], {"kubernetes.io/hostname": node})

    def test_the_image_has_no_default_and_the_role_stops_without_it(self):
        self.assertEqual(defaults(ROLE)["approval_service_image"], "")
        refuse = "Refuse an empty image"
        self.assertFalse(condition(refuse, approval_service_image=""))
        self.assertTrue(condition(refuse))
        self.assertEqual({d["spec"]["template"]["spec"]["containers"][0]["image"] for d in (service(), owner())}, {REQUIRED["approval_service_image"]})

    def test_the_role_stops_without_a_port_or_with_two_owners(self):
        ports = "Refuse a missing port"
        self.assertTrue(condition(ports))
        for port in ("approval_service_audit_owner_port", "approval_service_internal_port"):
            self.assertFalse(condition(ports, **{port: ""}))
        self.assertFalse(condition("Refuse more than one audit owner", approval_service_audit_owner_replicas=2))

    def test_the_label_of_the_owner_differs_from_the_executors(self):
        label = owner()["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/name"]
        self.assertNotEqual(label, defaults(NETPOL)["network_policies_openbao_allow_executor_pod_label"])


class Accounts(unittest.TestCase):
    def test_an_override_of_the_openbao_namespace_moves_everything_of_the_owner(self):
        moved = all_docs(openbao_namespace="other-ns")
        owned = [d for d in moved if d["metadata"]["name"].startswith("approval-audit-owner")]
        self.assertEqual(sorted(d["kind"] for d in owned), ["Deployment", "NetworkPolicy", "Service", "ServiceAccount"])
        self.assertEqual({d["metadata"]["namespace"] for d in owned}, {"other-ns"})
        subjects = [s for d in moved if d["kind"] == "ClusterRoleBinding" for s in d["subjects"]]
        self.assertIn({"kind": "ServiceAccount", "name": "approval-audit-owner", "namespace": "other-ns"}, subjects)

    def test_the_three_accounts_exist(self):
        found = {(d["metadata"]["namespace"], d["metadata"]["name"]) for d in all_docs() if d["kind"] == "ServiceAccount"}
        self.assertEqual(found, {(APPROVAL_NS, "approval-service"), (OWNER_NS, "approval-audit-owner"), (APPROVAL_NS, "approval-installer")})

    def test_no_openbao_role_names_one(self):
        # The standing Kubernetes-auth roles are the only roles the OpenBao role writes.
        roles = world(OPENBAO)["openbao_standing_k8s_auth_roles"]
        self.assertFalse({r["service_account"] for r in roles} & {"approval-service", "approval-audit-owner", "approval-installer"})
        self.assertEqual(len(roles), 4)

    def test_token_review_is_one_right_in_one_cluster_role(self):
        docs_ = all_docs()
        self.assertEqual([d["kind"] for d in docs_ if d["kind"] in {"Role", "RoleBinding"}], [])
        (role,) = [d for d in docs_ if d["kind"] == "ClusterRole"]
        self.assertEqual(role["rules"], [{"apiGroups": ["authentication.k8s.io"], "resources": ["tokenreviews"], "verbs": ["create"]}])
        (binding,) = [d for d in docs_ if d["kind"] == "ClusterRoleBinding"]
        self.assertEqual(binding["roleRef"]["name"], role["metadata"]["name"])
        self.assertEqual({(s["namespace"], s["name"]) for s in binding["subjects"]},
                         {(OWNER_NS, "approval-audit-owner"), (APPROVAL_NS, "approval-service")})


class Objects(unittest.TestCase):
    def test_three_services_select_pods_that_do_not_run_and_each_has_one_named_port(self):
        # Case 60: the page's Service is one of three, a ClusterIP with the one port `page`.
        services = [d for d in all_docs() if d["kind"] == "Service"]
        self.assertEqual(sorted((d["metadata"]["namespace"], d["metadata"]["name"], d["spec"].get("type", "ClusterIP"), d["spec"]["selector"][NAME],
                                 tuple((p["name"], p["port"], p["targetPort"]) for p in d["spec"]["ports"])) for d in services),
                         [(APPROVAL_NS, "approval-service-internal", "ClusterIP", "approval-service", (("internal", 9200, 9200),)),
                          (APPROVAL_NS, "approval-service-page", "ClusterIP", "approval-service", (("page", 9300, 9300),)),
                          (OWNER_NS, "approval-audit-owner", "ClusterIP", "approval-audit-owner", (("owner", 9100, 9100),))])
        for d in services:
            self.assertEqual(set(d["spec"]) - {"type", "selector", "ports"}, set(), d["metadata"]["name"])

    def test_the_pods_are_created_after_both_policy_tasks(self):
        names = [t["name"] for t in role_tasks()]
        pods = names.index("Create the audit owner and the service")
        for template in ("network.yml.j2", "exposure.yml.j2"):
            policy = next(i for i, t in enumerate(role_tasks()) if template in str(t))
            self.assertLess(policy, pods, template)

    def test_three_policies_one_route_and_no_other_kind_of_exposure_render(self):
        # Cases 60 and 62: exact sets. No Ingress, no other route kind, no policy for the installer (decision 131).
        docs_ = all_docs()
        self.assertEqual(sorted(d["metadata"]["name"] for d in docs_ if d["kind"] == "NetworkPolicy"),
                         ["approval-audit-owner-allow-from-service", "approval-service-allow-from-console", "approval-service-page-allow-from-ingress",
                          "openbao-allow-from-approval-service"])
        self.assertEqual([(d["metadata"]["namespace"], d["metadata"]["name"]) for d in docs_ if d["kind"] == "IngressRouteTCP"], [(APPROVAL_NS, "approval-service-page")])
        self.assertEqual(sorted(collections.Counter(d["kind"] for d in docs_).items()),
                         [("ClusterRole", 1), ("ClusterRoleBinding", 1), ("Deployment", 2), ("IngressRouteTCP", 1), ("MiddlewareTCP", 1), ("NetworkPolicy", 4),
                          ("PersistentVolumeClaim", 2), ("Service", 3), ("ServiceAccount", 3)])

    def test_the_owner_policy_admits_only_tcp_on_the_owners_port(self):
        policy = one("network.yml.j2", "NetworkPolicy", OWN_POLICY)
        self.assertEqual([(policy["metadata"]["namespace"], r["ports"]) for r in policy["spec"]["ingress"]], [(OWNER_NS, [{"protocol": "TCP", "port": 9100}])])

    def test_the_claims_of_the_service_render_and_the_record_volume_is_not_duplicated(self):
        claims = [(d["kind"], d["metadata"]["name"], d["metadata"]["namespace"]) for d in docs("volumes.yml.j2")]
        self.assertEqual(claims, [("PersistentVolumeClaim", "approval-state", APPROVAL_NS), ("PersistentVolumeClaim", "approval-counter", APPROVAL_NS)])
        self.assertNotIn(defaults(OPENBAO)["openbao_record_pvc_name"], {d["metadata"]["name"] for d in all_docs()})

    def test_the_owner_writes_the_record_and_the_revoker_only_reads_it(self):
        record = defaults(OPENBAO)["openbao_record_pvc_name"]
        pod = owner()["spec"]["template"]["spec"]
        self.assertEqual(pod["volumes"], [{"name": "record", "persistentVolumeClaim": {"claimName": record}}])
        self.assertEqual(pod["containers"][0]["volumeMounts"], [{"name": "record", "mountPath": defaults(OPENBAO)["openbao_record_mount_path"]}])
        revoker = yaml.safe_load(render(OPENBAO, "revoker-deployment.yml.j2", world(OPENBAO)))["spec"]["template"]["spec"]
        self.assertEqual(revoker["volumes"][1]["persistentVolumeClaim"], {"claimName": record, "readOnly": True})

    def test_the_catalogue_copy_is_the_original_byte_for_byte_but_for_its_namespace(self):
        task = next(t for t in role_tasks() if t["name"] == "Render the copy of the setup catalogue")
        self.assertIn("/templates/catalogue-configmap.yml.j2", task["kubernetes.core.k8s"]["definition"])
        names = next(t for t in role_tasks() if t["name"] == "Resolve the name of the catalogue ConfigMap")["ansible.builtin.set_fact"]
        variables = {**world(ROLE), **fill(Templar(loader=LOADER, variables=world(ROLE)), names)}
        for var, value in task["vars"].items():  # no task variable may refer back to itself, even through a default
            for ref in re.findall(r"approval_service_\w+", value):
                self.assertNotIn(var, str(defaults(ROLE).get(ref, "")), (var, ref))
        original = render(OPENBAO, "catalogue-configmap.yml.j2", world(OPENBAO))
        copy = render(OPENBAO, "catalogue-configmap.yml.j2", resolve({**variables, **task["vars"]}))
        self.assertIn(f'namespace: "{REQUESTS_NS}"', original)  # without it the replace below is a no-op
        self.assertEqual(copy, original.replace(f'namespace: "{REQUESTS_NS}"', f'namespace: "{APPROVAL_NS}"'))
        self.assertGreater(len(yaml.safe_load(copy)["data"]), 1)


class Unwired(unittest.TestCase):
    def test_exactly_one_playbook_includes_the_role_the_sandbox_imports_it_after_650_and_the_capability_line_is_present(self):
        files = list((ROOT / "playbooks").rglob("*.yml")) + list(ROOT.glob("*.yml"))
        self.assertEqual([f.name for f in files if "stack/operator/approval-service" in f.read_text()], ["655-approval-service.yml"])
        sandbox = (ROOT / "bootstrap-sandbox-provision-post-seed.yml").read_text()
        self.assertRegex(sandbox, r"playbooks/650-dmf-cms\.yml\n  tags: \[[^\]]*\]\n- import_playbook: playbooks/655-approval-service\.yml")
        self.assertNotIn("655-approval-service", (ROOT / "bootstrap-provision-post-seed.yml").read_text())
        self.assertIn("approval-page", (ROOT / "install-capabilities.txt").read_text())


# Selectors. The workloads are the rendered Deployments of this role and the openbao role, plus named stand-ins.
# Nothing reads a cluster: the reading against live workloads waits for an environment.
NAME, INSTANCE = "app.kubernetes.io/name", "app.kubernetes.io/instance"
CONSOLE_NS, INGRESS_NS = "dmf-cms", "kube-system"
SERVICE_POD = (APPROVAL_NS, "approval-service")
OWN_POLICY = "approval-audit-owner-allow-from-service"


def pods():
    found = [(d["metadata"]["namespace"], dict(d["spec"]["template"]["metadata"]["labels"]))
             for d in (service(), owner(), yaml.safe_load(render(OPENBAO, "revoker-deployment.yml.j2", world(OPENBAO))))]
    openbao = defaults(NETPOL)
    return found + [(OWNER_NS, {NAME: openbao["network_policies_openbao_service_name"]}),  # the OpenBao pods
                    (OWNER_NS, {NAME: openbao["network_policies_openbao_allow_executor_pod_label"]}),  # the executor, not yet deployed
                    ("external-secrets", {NAME: "external-secrets"}),
                    ("monitoring", {NAME: "prometheus-blackbox-exporter"}),  # the health probe; the chart sets this label
                    (APPROVAL_NS, {NAME: "bystander"}),  # someone else's workload in the approval namespace
                    ("elsewhere", {NAME: "approval-service"}),  # the service's label in another namespace
                    (CONSOLE_NS, {NAME: "dmf-cms"}),  # the console
                    (CONSOLE_NS, {NAME: "bystander"}),  # someone else's workload in the console's namespace
                    (INGRESS_NS, {NAME: "traefik", INSTANCE: "traefik-kube-system"}),  # the bundled controller
                    ("traefik-private", {NAME: "traefik", INSTANCE: "traefik-private-traefik-private"})]  # the second controller, which the page policy must not admit


def policies():
    out = [d for t in ("network.yml.j2", "exposure.yml.j2") for d in docs(t) if d["kind"] == "NetworkPolicy"]
    templar = Templar(loader=LOADER, variables=resolve(defaults(NETPOL)))
    definitions = [t["kubernetes.core.k8s"]["definition"] for t in yaml.safe_load((NETPOL / "tasks/main.yml").read_text())]
    return out + [fill(templar, d) for d in definitions if d["kind"] == "NetworkPolicy"]


def matches(selector, labels):
    return all(labels.get(k) == v for k, v in (selector or {}).get("matchLabels", {}).items())


def named(cluster, ns_ok, pod_selector):
    return sorted((ns, p[NAME]) for ns, p in cluster if ns_ok(ns) and matches(pod_selector, p))


def reading(policy, cluster):
    home = policy["metadata"]["namespace"]
    hit = named(cluster, lambda ns: ns == home, policy["spec"]["podSelector"])
    peers = [named(cluster, (lambda ns, peer=peer: matches(peer["namespaceSelector"], {"kubernetes.io/metadata.name": ns}))
                   if "namespaceSelector" in peer else (lambda ns: ns == home), peer.get("podSelector"))
             for rule in policy["spec"].get("ingress", []) for peer in rule.get("from", []) if "ipBlock" not in peer]
    return hit, peers


OPENBAO_POD, EXECUTOR, REVOKER = (OWNER_NS, "openbao"), (OWNER_NS, "approval-executor"), (OWNER_NS, "token-revoker")
EXPECTED = {  # policy: (pods it selects, pods each peer selects)
    "openbao-default-deny-ingress": ([OPENBAO_POD], []),
    "openbao-allow-from-eso-and-peers": ([OPENBAO_POD], [[OPENBAO_POD], [("external-secrets", "external-secrets")]]),
    "openbao-allow-from-approval-executor": ([OPENBAO_POD], [[EXECUTOR]]),
    "openbao-allow-from-token-revoker": ([OPENBAO_POD], [[REVOKER]]),
    "openbao-allow-from-health-probe": ([OPENBAO_POD], [[("monitoring", "prometheus-blackbox-exporter")]]),
    "approval-executor-allow-cluster-internal": ([EXECUTOR], "every pod"),  # its peer is every namespace, by design
    OWN_POLICY: ([(OWNER_NS, "approval-audit-owner")], [[(APPROVAL_NS, "approval-service")]]),
    "openbao-allow-from-approval-service": ([OPENBAO_POD], [[SERVICE_POD]]),  # not the executor or the revoker
    "approval-service-allow-from-console": ([SERVICE_POD], [[(CONSOLE_NS, "dmf-cms")]]),  # not the bystander of the console's namespace
    "approval-service-page-allow-from-ingress": ([SERVICE_POD], [[(INGRESS_NS, "traefik")]]),  # not the second controller
}


def unmodeled(policy):
    """Selectors with a form other than matchLabels. The model doesn't read them, so they fail the check."""
    peers = [p for rule in policy["spec"].get("ingress", []) for p in rule.get("from", [])]
    return [s for s in [policy["spec"]["podSelector"]] + [p[k] for p in peers for k in ("podSelector", "namespaceSelector") if k in p] if set(s) - {"matchLabels"}]


def selector_problems(cluster):
    found, everyone = [], sorted((ns, p[NAME]) for ns, p in cluster)  # the peer "every pod" of the executor's policy
    for policy in policies():
        name, got = policy["metadata"]["name"], reading(policy, cluster)
        if unmodeled(policy):
            found.append(f"{name} uses a selector form the test doesn't model: {unmodeled(policy)}")
            continue
        want_hit, want_peers = EXPECTED.get(name, (None, None))  # a policy the table doesn't name never matches
        if got != (want_hit, [everyone] if want_peers == "every pod" else want_peers):
            found.append(f"{name} selects {got[0]} and admits {got[1]}")
    return found


class Selectors(unittest.TestCase):
    def test_every_selector_of_every_policy_selects_only_the_pods_it_names(self):
        self.assertEqual(selector_problems(pods()), [])
        self.assertEqual({p["metadata"]["name"] for p in policies()}, set(EXPECTED))

    def test_a_workload_added_later_is_caught(self):
        for ns, name in ((OWNER_NS, "approval-audit-owner"), (APPROVAL_NS, "approval-service"), (OWNER_NS, "openbao"), (OWNER_NS, "token-revoker")):
            self.assertTrue(selector_problems(pods() + [(ns, {NAME: name, "extra": "yes"})]), name)


PAGE_NAME, PAGE_PORT, INTERNAL_PORT = "approval.example.test", 9300, 9200


def keys(node):
    """Every mapping key in a rendered object, at any depth."""
    if isinstance(node, dict):
        return set(node) | {k for v in node.values() for k in keys(v)}
    return {k for v in node for k in keys(v)} if isinstance(node, list) else set()


def admitted(**extra):
    """What the policies of the approval namespace that select the service's pods admit together:
    (peer namespace, peer pod, protocol, port). A peer without both selectors, or with an address block, fails."""
    found = set()
    for policy in (p for p in policies() if p["metadata"]["namespace"] == APPROVAL_NS and matches(p["spec"]["podSelector"], {NAME: "approval-service"})):
        for rule in policy["spec"]["ingress"]:
            for peer in rule["from"]:
                assert set(peer) == {"namespaceSelector", "podSelector"}, peer
                ns = peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
                found |= {(ns, peer["podSelector"]["matchLabels"][NAME], p["protocol"], p["port"]) for p in rule["ports"]}
    return found


class Exposure(unittest.TestCase):
    def test_one_route_on_the_entry_point_asks_for_the_page_name_and_the_pages_port_only(self):
        # Case 60. The whole spec is compared, so any key beyond these fails.
        (route,) = [d for d in all_docs() if d["kind"] == "IngressRouteTCP"]
        self.assertEqual((route["apiVersion"], route["metadata"]["namespace"]), ("traefik.io/v1alpha1", APPROVAL_NS))
        self.assertEqual(route["spec"], {"entryPoints": ["websecure"],
                                         "routes": [{"match": f"HostSNI(`{PAGE_NAME}`)",
                                                     "middlewares": [{"name": "approval-service-page-limit", "namespace": APPROVAL_NS}],
                                                     "services": [{"name": "approval-service-page", "port": "page"}]}],
                                         "tls": {"passthrough": True}})
        (page,) = [d for d in all_docs() if d["kind"] == "Service" and d["metadata"]["name"] == "approval-service-page"]
        self.assertEqual([p["name"] for p in page["spec"]["ports"]], ["page"])

    def test_the_route_names_the_one_limit_per_client_address_and_the_service_holds_none(self):
        # Case 64. The route's middleware reference equals the rendered middleware's name and namespace.
        (route,) = [d for d in all_docs() if d["kind"] == "IngressRouteTCP"]
        (limit,) = [d for d in all_docs() if d["kind"] == "MiddlewareTCP"]
        self.assertEqual(limit["apiVersion"], "traefik.io/v1alpha1")
        self.assertEqual(limit["spec"], {"inFlightConn": {"amount": REQUIRED["approval_service_page_connection_limit"]}})
        (ref,) = route["spec"]["routes"][0]["middlewares"]
        self.assertEqual((ref["name"], ref["namespace"]), (limit["metadata"]["name"], limit["metadata"]["namespace"]))
        self.assertEqual(limit["metadata"]["namespace"], APPROVAL_NS)
        (other,) = [d for d in all_docs(approval_service_page_connection_limit=3) if d["kind"] == "MiddlewareTCP"]
        self.assertEqual(other["spec"]["inFlightConn"]["amount"], 3)
        # The service's own configuration sets no connection limit.
        self.assertNotIn("inflightconn", json.dumps(docs("deployment-service.yml.j2")).lower())

    def test_a_limit_that_is_empty_or_not_an_integer_of_at_least_one_stops_the_role(self):
        # Case 64. The variable has no default and the stop runs before the first object.
        check = "Refuse a missing connection limit"
        names = [t["name"] for t in role_tasks()]
        self.assertLess(names.index(check), names.index("Create the approval namespace"))
        self.assertEqual(defaults(ROLE)["approval_service_page_connection_limit"], 20)
        self.assertTrue(condition(check))
        for bad in ("", "many", "0", "-1", "1.5", 0, "5\n"):
            self.assertFalse(condition(check, approval_service_page_connection_limit=bad), repr(bad))
        for good in (1, "1", 250):
            self.assertTrue(condition(check, approval_service_page_connection_limit=good), repr(good))

    def test_a_name_that_is_not_an_exact_host_name_or_a_port_that_is_not_an_integer_stops_the_role(self):
        # Case 60. The role stops before it renders: the asserts run before the first object.
        names = [t["name"] for t in role_tasks()]
        name_check, port_check = "Refuse a missing or inexact page name", "Refuse a missing page port"
        self.assertLess(max(names.index(name_check), names.index(port_check)), names.index("Create the approval namespace"))
        self.assertTrue(condition(name_check))
        for bad in ("", "*.example.test", "approval.example.test:443", "approval`.example.test", "Approval.example.test", "approval.example.test\n",
                    ".example.test", "approval..example.test", "approval-.example.test", "approval example.test"):
            self.assertFalse(condition(name_check, approval_service_page_name=bad), repr(bad))
        self.assertTrue(condition(port_check))
        for bad in ("", "https", "93.0", "-1", "0", "65536", 0, 65536):
            self.assertFalse(condition(port_check, approval_service_page_port=bad), repr(bad))
        for good in (1, 65535, "1", "65535"):
            self.assertTrue(condition(port_check, approval_service_page_port=good), repr(good))

    def test_a_page_port_equal_to_another_listeners_port_or_an_over_long_name_stops_the_role(self):
        # Case 60. Equal to the internal port, the page policy would admit the controller on the
        # internal listener; equal to the owner's port, on the owner's.
        port_check = "Refuse a missing page port"
        self.assertFalse(condition(port_check, approval_service_page_port=REQUIRED["approval_service_internal_port"]))
        self.assertFalse(condition(port_check, approval_service_page_port=REQUIRED["approval_service_audit_owner_port"]))
        self.assertFalse(condition(port_check, approval_service_page_port=str(REQUIRED["approval_service_internal_port"])))
        # A label is at most 63 characters and the whole name at most 253.
        name_check = "Refuse a missing or inexact page name"
        label63, label64 = "a" * 63, "a" * 64
        self.assertTrue(condition(name_check, approval_service_page_name=label63))
        self.assertFalse(condition(name_check, approval_service_page_name=label64))
        self.assertFalse(condition(name_check, approval_service_page_name=f"{label64}.example.test"))
        name253 = ".".join([label63] * 3 + ["a" * 61])
        self.assertEqual(len(name253), 253)
        self.assertTrue(condition(name_check, approval_service_page_name=name253))
        self.assertFalse(condition(name_check, approval_service_page_name=name253 + "a"))
        self.assertFalse(condition(name_check, approval_service_page_name=name253[:-1] + ".b"))

    def test_the_role_defaults_give_the_port_and_no_name_and_an_empty_name_or_port_stops_the_role(self):
        # Case 60: with the role's own defaults the page has the port 8443 and no name.
        raw = defaults(ROLE)
        self.assertEqual(raw["approval_service_page_port"], 8443)
        self.assertEqual(fill(Templar(loader=LOADER, variables={}), raw["approval_service_page_name"]), "")
        self.assertEqual(fill(Templar(loader=LOADER, variables={"dmf_approval_page_name": "set.example.test"}), raw["approval_service_page_name"]), "set.example.test")
        self.assertFalse(condition("Refuse a missing or inexact page name", approval_service_page_name=""))
        self.assertFalse(condition("Refuse a missing page port", approval_service_page_port=""))

    def test_no_rendered_object_reaches_the_internal_listener_or_the_owner_from_outside_the_cluster(self):
        # Cases 60 and 62. No node port, load balancer, host port or host network, and the one route names the page's port only.
        docs_ = all_docs()
        self.assertEqual([d["metadata"]["name"] for d in docs_ if d["kind"] == "Service" and d["spec"].get("type", "ClusterIP") != "ClusterIP"], [])
        self.assertEqual(keys(docs_) & {"nodePort", "hostPort", "hostNetwork", "externalIPs", "loadBalancerIP", "externalName"}, set())
        routed = [(s["name"], s["port"]) for d in docs_ if d["kind"] == "IngressRouteTCP" for r in d["spec"]["routes"] for s in r["services"]]
        self.assertEqual(routed, [("approval-service-page", "page")])

    def test_the_two_policies_admit_the_controller_on_the_pages_port_and_the_console_on_the_internal_port(self):
        # Case 62. The union of both policies, and nothing for the installer (decision 131).
        self.assertEqual(admitted(), {(INGRESS_NS, "traefik", "TCP", PAGE_PORT), (CONSOLE_NS, "dmf-cms", "TCP", INTERNAL_PORT)})
        moved = {"cms_namespace": "other-console", "cluster_ingress_service_namespace": "other-ingress"}
        self.assertEqual({p["spec"]["ingress"][0]["from"][0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
                          for p in docs("exposure.yml.j2", **moved) if p["kind"] == "NetworkPolicy"}, {"other-console", "other-ingress"})
        for policy in (p for p in policies() if p["metadata"]["namespace"] == APPROVAL_NS):
            self.assertEqual(policy["spec"]["policyTypes"], ["Ingress"])
        self.assertEqual([p["metadata"]["name"] for p in policies() if "installer" in json.dumps(p)], [])

    def test_no_object_carries_a_proxy_header_a_certificate_or_any_bound_but_the_pages_limit(self):
        # Decisions 129, 130 and 137: nothing forwards an address, names a certificate or limits connections,
        # except the one MiddlewareTCP with inFlightConn that the page's route names. The service's own
        # Secret volume is the one place that names a Secret.
        docs_ = all_docs()
        self.assertEqual([d["metadata"]["name"] for d in docs_ if "secretName" in keys(d)], ["approval-service"])
        self.assertEqual(keys(docs_) & {"proxyProtocol", "forwardedHeaders", "certResolver", "options", "domains",
                                        "store", "serversTransport", "ingressClassName", "trustedIPs", "insecure"}, set())
        self.assertEqual({d["kind"] for d in docs_} & {"Middleware", "TLSStore", "TLSOption", "ServersTransport", "ServersTransportTCP",
                                                         "Certificate", "Secret", "Ingress", "IngressRoute", "HelmChartConfig"}, set())
        (limit,) = [d for d in docs_ if d["kind"] == "MiddlewareTCP"]
        self.assertEqual(limit["spec"], {"inFlightConn": {"amount": 7}})
        # The limit object is the only place that names a bound, and only the page's route names a middleware.
        rest = [d for d in docs_ if d is not limit]
        self.assertNotIn("inflightconn", json.dumps(rest).lower())
        self.assertEqual([d["kind"] for d in rest if "middlewares" in keys(d)], ["IngressRouteTCP"])
        for word in ("x-forwarded", "proxy", "ratelimit"):
            self.assertNotIn(word, json.dumps(docs_).lower())


# Rights: a model of the cluster's RBAC. It reads Role, RoleBinding, ClusterRole and ClusterRoleBinding objects,
# the rendered ones of this role and the cluster's own as fixtures. The allowlist is the cluster administrators
# (subjects bound to cluster-admin), the cluster's controllers and the kubelets.
WRITES = {"create", "update", "patch"}
REACHING = [  # (api group, resource, verbs) that reach a token of the accounts or a pod running as one
    ("", "serviceaccounts/token", {"create"}), ("", "secrets", {"create"}), ("", "serviceaccounts", {"impersonate"}),
    ("", "pods", WRITES), ("", "pods/ephemeralcontainers", WRITES), ("", "pods/exec", {"create", "get"}),
    ("", "pods/attach", {"create", "get"}), ("", "nodes/proxy", {"create", "get"}), ("", "replicationcontrollers", WRITES),
    *(("apps", r, WRITES) for r in ("deployments", "replicasets", "statefulsets", "daemonsets")),
    *(("batch", r, WRITES) for r in ("jobs", "cronjobs")),
]
CONTROLLERS = ["deployment-controller", "replicaset-controller", "job-controller", "statefulset-controller", "tokens-controller"]

def cluster_grant(name, rules, subjects):
    ref = {"kind": "ClusterRole", "name": name}
    return [{"kind": "ClusterRole", "metadata": {"name": name}, "rules": rules},
            {"kind": "ClusterRoleBinding", "metadata": {"name": name}, "roleRef": ref, "subjects": subjects}]


def rbac_docs(extra=()):
    """Every RBAC object the check reads: the cluster's own fixtures, this role's rendered ones, then `extra`."""
    node = [{"apiGroups": [""], "resources": ["serviceaccounts/token", "pods"], "verbs": sorted(WRITES)}]
    controllers = [{"apiGroups": ["", "apps", "batch"], "verbs": sorted(WRITES), "resources": ["pods", "secrets", "deployments", "jobs"]}]
    fixtures = (cluster_grant("cluster-admin", [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}], [{"kind": "Group", "name": "system:masters"}])
                + cluster_grant("system:node", node, [{"kind": "Group", "name": "system:nodes"}])
                + cluster_grant("system:controllers", controllers, [{"kind": "ServiceAccount", "namespace": "kube-system", "name": n} for n in CONTROLLERS]))
    return fixtures + [d for d in all_docs() if "Role" in d["kind"]] + list(extra)


def allowed(s):
    return (s["kind"] == "Group" and s["name"] in {"system:masters", "system:nodes"}) or \
        (s["kind"] == "ServiceAccount" and s.get("namespace") == "kube-system" and s["name"] in CONTROLLERS)


def reaches(rules):
    covers = lambda granted, wanted: "*" in granted or bool(set(granted) & set(wanted))  # noqa: E731
    return any(covers(r.get("apiGroups", []), [g]) and covers(r.get("resources", []), [res]) and covers(r.get("verbs", []), v) for r in rules for g, res, v in REACHING)


def rights_problems(docs_):
    """Subjects off the allowlist whose bindings reach a token or a pod, cluster-wide or in either namespace."""
    rules = {(d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d["rules"] for d in docs_ if d["kind"] in {"Role", "ClusterRole"}}
    found = set()
    for b in (d for d in docs_ if d["kind"] in {"RoleBinding", "ClusterRoleBinding"}):
        ns = b["metadata"].get("namespace")
        ref = b["roleRef"]
        if (ns and ns not in {APPROVAL_NS, OWNER_NS}) or ref["name"] == "cluster-admin":
            continue
        if reaches(rules.get((ref["kind"], ns if ref["kind"] == "Role" else None, ref["name"]), [])):
            found |= {(s["kind"], s["name"]) for s in b["subjects"] if not allowed(s)}
    return sorted(found)


def granted(ns, rules):
    return [{"kind": "Role", "metadata": {"name": "test", "namespace": ns}, "rules": rules},
            {"kind": "RoleBinding", "metadata": {"name": "test", "namespace": ns}, "roleRef": {"kind": "Role", "name": "test"},
             "subjects": [{"kind": "ServiceAccount", "name": "test-account", "namespace": "test"}]}]


class Rights(unittest.TestCase):
    def test_every_subject_that_reaches_a_token_or_a_pod_is_on_the_allowlist(self):
        self.assertEqual(rights_problems(rbac_docs()), [])

    def test_a_rendered_role_with_only_create_on_secrets_or_on_deployments_is_caught(self):
        for ns, group, resource in ((APPROVAL_NS, "", "secrets"), (OWNER_NS, "apps", "deployments")):
            rules = [{"apiGroups": [group], "resources": [resource], "verbs": ["create"]}]
            self.assertEqual(rights_problems(rbac_docs(granted(ns, rules))), [("ServiceAccount", "test-account")], resource)
            self.assertEqual(rights_problems(rbac_docs(granted("elsewhere", rules))), [], resource)



CERT_MANAGER = ROOT / "roles/base/cert-manager"


def pod_flags(**extra):
    args = service(**extra)["spec"]["template"]["spec"]["containers"][0]["args"]
    return dict(zip(args[::2], args[1::2]))


def volume(name, **extra):
    pod = service(**extra)["spec"]["template"]["spec"]
    (vol,) = [v for v in pod["volumes"] if v["name"] == name]
    (mount,) = [m for m in pod["containers"][0]["volumeMounts"] if m["name"] == name]
    return vol, mount


def pod_host(**extra):
    return pod_flags(**extra)["--store-url"].split("//")[1].split(":")[0]


def store_host_listed(host, **extra):
    """The truth of the cert-manager check for `host`, under the certificate role's defaults and `extra`."""
    (task,) = yaml.safe_load((CERT_MANAGER / "tasks/assert-openbao-store-host.yml").read_text())
    variables = resolve({**LOADER.load_from_file(str(CERT_MANAGER / "defaults/main.yml")), "cert_manager_openbao_namespace": OWNER_NS,
                         "dmf_service_hosts_effective": [], **extra, "cert_manager_openbao_store_host": host})
    return Templar(loader=LOADER, variables=variables).template(trust_as_template("{{ " + task["ansible.builtin.assert"]["that"] + " }}"))


class StoreCall(unittest.TestCase):
    def test_the_key_is_an_optional_read_only_directory_mount_of_the_installers_secret(self):
        vol, mount = volume("unseal-key")
        self.assertEqual(vol["secret"], {"secretName": "approval-unseal-key", "optional": True, "defaultMode": 0o440})
        self.assertEqual(mount, {"name": "unseal-key", "mountPath": "/unseal-key", "readOnly": True})  # no subPath: a new Secret reaches the pod
        self.assertEqual(pod_flags()["--unseal-key-file"], "/unseal-key/private-key")

    def test_the_stores_ca_is_a_directory_mount_of_the_published_configmap_and_nothing_restarts_the_pod_for_it(self):
        vol, mount = volume("store-ca")
        (publish,) = [t for t in role_tasks() if t["name"] == "Publish the secret store CA certificate for the service"]
        published = fill(Templar(loader=LOADER, variables={**world(ROLE), "cert_manager_openbao_ca_bundle_pem": "PEM"}), publish["kubernetes.core.k8s"]["definition"])
        self.assertEqual((published["kind"], published["metadata"]["name"], published["metadata"]["namespace"]), ("ConfigMap", vol["configMap"]["name"], APPROVAL_NS))
        self.assertEqual(mount, {"name": "store-ca", "mountPath": "/store-ca", "readOnly": True})
        self.assertEqual(pod_flags()["--store-ca-file"], "/store-ca/ca.crt")
        self.assertEqual(set(service()["spec"]["template"]["metadata"]["annotations"]), {"checksum/page-tls"})

    def test_the_configmap_is_published_before_the_pods_and_carries_the_ca_under_the_mounted_file_name(self):
        names = [t["name"] for t in role_tasks()]
        self.assertLess(names.index("Publish the secret store CA certificate for the service"), names.index("Create the audit owner and the service"))
        publish = role_tasks()[names.index("Publish the secret store CA certificate for the service")]
        published = fill(Templar(loader=LOADER, variables={**world(ROLE), "cert_manager_openbao_ca_bundle_pem": "PEM"}), publish["kubernetes.core.k8s"]["definition"])
        self.assertEqual(published["data"], {"ca.crt": "PEM"})

    def test_the_store_address_is_the_stores_service_over_https(self):
        self.assertEqual(pod_flags()["--store-url"], "https://openbao.openbao.svc.cluster.local:8200")
        self.assertEqual(pod_flags(openbao_namespace="other-ns")["--store-url"], "https://openbao.other-ns.svc.cluster.local:8200")
        # No setting names the URL on its own: the host the check sees is the host the pod calls.
        self.assertEqual(pod_flags(approval_service_store_url="https://elsewhere:1")["--store-url"], "https://openbao.openbao.svc.cluster.local:8200")

    def test_the_store_policy_admits_only_the_services_pods_on_the_stores_port(self):
        policy = one("network.yml.j2", "NetworkPolicy", "openbao-allow-from-approval-service")
        self.assertEqual(policy["metadata"]["namespace"], OWNER_NS)
        (rule,) = policy["spec"]["ingress"]
        self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 8200}])
        self.assertEqual(rule["from"], [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": APPROVAL_NS}},
                                         "podSelector": {"matchLabels": {NAME: "approval-service"}}}])

    def test_the_role_refuses_a_store_host_the_certificate_does_not_list(self):
        # The service checks the host name against the certificate's names, so a name that is missing
        # fails every unlock. The role runs the cert-manager check before it publishes the CA ConfigMap.
        names = [t["name"] for t in role_tasks()]
        check = role_tasks()[names.index("Check that the store's certificate lists the host the service calls")]
        self.assertLess(names.index(check["name"]), names.index("Publish the secret store CA certificate for the service"))
        self.assertEqual(check["vars"]["cert_manager_openbao_store_host"], "{{ approval_service_store_host }}")
        self.assertTrue(store_host_listed(pod_host()))
        self.assertEqual(pod_host(openbao_namespace="other-ns"), "openbao.other-ns.svc.cluster.local")
        self.assertFalse(store_host_listed(pod_host(openbao_namespace="other-ns"), openbao_namespace="other-ns"))

    def test_an_overridden_store_namespace_passes_when_the_certificate_names_are_overridden_to_match(self):
        names = ["openbao", "openbao.other-ns", "openbao.other-ns.svc", "openbao.other-ns.svc.cluster.local"]
        self.assertTrue(store_host_listed(pod_host(openbao_namespace="other-ns"), openbao_namespace="other-ns",
                                          cert_manager_openbao_base_dns_names=names))

    def test_an_empty_secret_configmap_or_field_name_stops_the_role(self):
        refuse = "Refuse an empty page TLS or command setting"
        self.assertTrue(condition(refuse))
        for name in ("approval_service_unseal_key_secret", "approval_service_unseal_key_field", "approval_service_store_ca_configmap"):
            self.assertFalse(condition(refuse, **{name: " "}), name)


if __name__ == "__main__":
    unittest.main()
