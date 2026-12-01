"""The approval service's objects at zero replicas: what renders, and the two checks of D10.

Everything runs on rendered objects. No check reads a cluster. Run it with the Python of Ansible.
The file name starts with `test_openbao_` so the CI shards that take that glob collect it.
"""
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
            "approval_service_audit_owner_port": 9100, "approval_service_internal_port": 9200}

init_plugin_loader()
LOADER = DataLoader()


def defaults(role):
    return LOADER.load_from_file(str(role / "defaults/main.yml"))


def fill(step, value):
    if isinstance(value, str):
        return step.template(trust_as_template(value)) if "{{" in value else value
    if isinstance(value, dict):
        return {k: fill(step, v) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(step, v) for v in value]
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
    own = {**defaults(role), **REQUIRED, "approval_service_openbao_defaults": openbao,
           **base, "role_path": str(role)}
    return resolve({**own, **extra})


def render(role, name, variables):
    text = (role / "templates" / name).read_text()
    out = Templar(loader=LOADER, variables=variables).template(trust_as_template(text))
    return out if isinstance(out, str) else yaml.safe_dump(out)


def docs(name, **extra):
    return list(yaml.safe_load_all(render(ROLE, name, world(ROLE, **extra))))


def one(name, kind, obj_name, **extra):
    found = [d for d in docs(name, **extra) if d["kind"] == kind and d["metadata"]["name"] == obj_name]
    assert len(found) == 1, (name, kind, obj_name, len(found))
    return found[0]


def owner(**extra):
    return one("deployment-audit-owner.yml.j2", "Deployment", "approval-audit-owner", **extra)


def service(**extra):
    return one("deployment-service.yml.j2", "Deployment", "approval-service", **extra)


def all_docs(**extra):
    out = []
    for t in sorted((ROLE / "templates").glob("*.j2")):
        out += list(yaml.safe_load_all(render(ROLE, t.name, world(ROLE, **extra))))
    return out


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
        # The zero is the default of a value, so no override is needed to keep pods away.
        self.assertEqual([defaults(ROLE)[k] for k in ("approval_service_replicas", "approval_service_audit_owner_replicas")], [0, 0])
        for d in (service(), owner()):
            self.assertEqual(d["spec"]["replicas"], 0)
            self.assertEqual(d["spec"]["strategy"], {"type": "Recreate"})

    def test_both_pods_are_pinned_to_the_record_node(self):
        for d in (service(), owner()):
            self.assertEqual(d["spec"]["template"]["spec"]["nodeSelector"], {"kubernetes.io/hostname": NODE})
        moved = {"openbao_record_node": "node-b"}
        for d in (service(**moved), owner(**moved)):
            self.assertEqual(d["spec"]["template"]["spec"]["nodeSelector"], {"kubernetes.io/hostname": "node-b"})

    def test_the_image_has_no_default_and_the_role_stops_without_it(self):
        self.assertEqual(defaults(ROLE)["approval_service_image"], "")
        refuse = "Refuse an empty image"
        self.assertFalse(condition(refuse, approval_service_image=""))
        self.assertTrue(condition(refuse))
        for d in (service(), owner()):
            self.assertEqual(d["spec"]["template"]["spec"]["containers"][0]["image"], REQUIRED["approval_service_image"])

    def test_the_role_stops_without_a_port_or_with_two_owners(self):
        ports = "Refuse a missing port"
        self.assertTrue(condition(ports))
        for port in ("approval_service_audit_owner_port", "approval_service_internal_port"):
            self.assertFalse(condition(ports, **{port: ""}))
        self.assertFalse(condition("Refuse more than one audit owner", approval_service_audit_owner_replicas=2))

    def test_the_label_of_the_owner_is_not_one_the_openbao_rules_admit(self):
        # Slice B's rules admit the pods labelled with these names. The owner carries none of them.
        admitted = {v for k, v in defaults(NETPOL).items() if k.startswith("network_policies_openbao_allow_") and k.endswith("_pod_label")}
        admitted |= {defaults(NETPOL)["network_policies_openbao_service_name"]}
        label = owner()["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/name"]
        self.assertEqual(label, "approval-audit-owner")
        self.assertNotIn(label, admitted)


class Accounts(unittest.TestCase):
    def test_the_three_accounts_exist(self):
        found = {(d["metadata"]["namespace"], d["metadata"]["name"]) for d in all_docs() if d["kind"] == "ServiceAccount"}
        self.assertEqual(found, {(APPROVAL_NS, "approval-service"), (OWNER_NS, "approval-audit-owner"), (APPROVAL_NS, "approval-installer")})

    def test_no_openbao_role_names_one(self):
        # The standing Kubernetes-auth roles are the only roles the OpenBao role writes.
        roles = world(OPENBAO)["openbao_standing_k8s_auth_roles"]
        self.assertEqual(len(roles), 4)
        self.assertFalse({r["service_account"] for r in roles} & {"approval-service", "approval-audit-owner", "approval-installer"})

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
    def test_the_two_services_select_pods_that_do_not_run_and_nothing_for_the_page_renders(self):
        # With replicas at zero no pod carries either label, so neither Service has endpoints.
        # The page's Service, its policies and the ingress wait for G12.
        services = [d for d in all_docs() if d["kind"] == "Service"]
        self.assertEqual({(d["metadata"]["namespace"], d["spec"]["selector"]["app.kubernetes.io/name"], d["spec"]["ports"][0]["port"]) for d in services},
                         {(OWNER_NS, "approval-audit-owner", 9100), (APPROVAL_NS, "approval-service", 9200)})
        self.assertEqual(len(services), 2)
        self.assertEqual([d["metadata"]["name"] for d in all_docs() if d["kind"] in {"NetworkPolicy", "Ingress"}], ["approval-audit-owner-allow-from-service"])

    def test_the_owner_policy_admits_only_the_service_in_its_namespace(self):
        policy = one("network.yml.j2", "NetworkPolicy", "approval-audit-owner-allow-from-service")
        self.assertEqual(policy["metadata"]["namespace"], OWNER_NS)
        self.assertEqual(policy["spec"]["ingress"], [{
            "from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": APPROVAL_NS}},
                      "podSelector": {"matchLabels": {"app.kubernetes.io/name": "approval-service"}}}],
            "ports": [{"protocol": "TCP", "port": 9100}]}])

    def test_the_claims_of_the_service_render_and_the_record_volume_is_not_duplicated(self):
        claims = [(d["kind"], d["metadata"]["name"], d["metadata"]["namespace"]) for d in docs("volumes.yml.j2")]
        self.assertEqual(claims, [("PersistentVolumeClaim", "approval-state", APPROVAL_NS), ("PersistentVolumeClaim", "approval-counter", APPROVAL_NS)])
        self.assertNotIn(defaults(OPENBAO)["openbao_record_pvc_name"], {d["metadata"]["name"] for d in all_docs()})

    def test_the_owner_writes_the_record_and_the_revoker_only_reads_it(self):
        record = defaults(OPENBAO)["openbao_record_pvc_name"]
        pod = owner()["spec"]["template"]["spec"]
        self.assertEqual(pod["volumes"], [{"name": "record", "persistentVolumeClaim": {"claimName": record}}])
        self.assertNotIn("readOnly", pod["containers"][0]["volumeMounts"][0])
        self.assertEqual(pod["containers"][0]["volumeMounts"][0]["mountPath"], defaults(OPENBAO)["openbao_record_mount_path"])
        revoker = yaml.safe_load(render(OPENBAO, "revoker-deployment.yml.j2", world(OPENBAO)))["spec"]["template"]["spec"]
        self.assertTrue(revoker["volumes"][1]["persistentVolumeClaim"]["readOnly"])
        self.assertEqual(revoker["volumes"][1]["persistentVolumeClaim"]["claimName"], record)

    def test_the_catalogue_copy_is_the_original_byte_for_byte_but_for_its_namespace(self):
        # The copy is rendered with the variables of the role's own task, from the OpenBao template.
        task = next(t for t in role_tasks() if t["name"] == "Render the copy of the setup catalogue")
        self.assertIn("/templates/catalogue-configmap.yml.j2", task["kubernetes.core.k8s"]["definition"])
        names = next(t for t in role_tasks() if t["name"] == "Resolve the name of the catalogue ConfigMap")["ansible.builtin.set_fact"]
        variables = {**world(ROLE), **fill(Templar(loader=LOADER, variables=world(ROLE)), names)}
        for var, value in task["vars"].items():  # no task variable may refer back to itself, even through a default
            for ref in re.findall(r"approval_service_\w+", value):
                self.assertNotIn(var, str(defaults(ROLE).get(ref, "")), (var, ref))
        original = render(OPENBAO, "catalogue-configmap.yml.j2", world(OPENBAO))
        copy = render(OPENBAO, "catalogue-configmap.yml.j2", resolve({**variables, **task["vars"]}))
        self.assertIn(f'namespace: "{REQUESTS_NS}"', original)
        self.assertEqual(copy, original.replace(f'namespace: "{REQUESTS_NS}"', f'namespace: "{APPROVAL_NS}"'))
        self.assertGreater(len(yaml.safe_load(copy)["data"]), 1)


class Unwired(unittest.TestCase):
    def test_no_playbook_includes_the_role_and_the_capability_line_is_absent(self):
        files = list((ROOT / "playbooks").rglob("*.yml")) + list(ROOT.glob("*.yml"))
        self.assertTrue(files)
        self.assertEqual([f.name for f in files if "approval-service" in f.read_text()], [])
        self.assertNotIn("approval-page", (ROOT / "install-capabilities.txt").read_text())


# Selectors: a model of the cluster's workloads, and the NetworkPolicies checked against it.
NAME = "app.kubernetes.io/name"
OWN_POLICY = "approval-audit-owner-allow-from-service"


def pods():
    """The workloads that exist: the rendered Deployments, stand-ins for those that will, and two strays."""
    found = [(d["metadata"]["namespace"], dict(d["spec"]["template"]["metadata"]["labels"]))
             for d in (service(), owner(), yaml.safe_load(render(OPENBAO, "revoker-deployment.yml.j2", world(OPENBAO))))]
    openbao = defaults(NETPOL)
    return found + [(OWNER_NS, {NAME: openbao["network_policies_openbao_service_name"]}),
                    (OWNER_NS, {NAME: openbao["network_policies_openbao_allow_executor_pod_label"]}),
                    (APPROVAL_NS, {NAME: "bystander"}),  # someone else's workload in the approval namespace
                    ("elsewhere", {NAME: "approval-service"})]  # the service's label in another namespace


def policies():
    out = [d for d in docs("network.yml.j2") if d["kind"] == "NetworkPolicy"]
    templar = Templar(loader=LOADER, variables=resolve(defaults(NETPOL)))
    definitions = [t["kubernetes.core.k8s"]["definition"] for t in yaml.safe_load((NETPOL / "tasks/main.yml").read_text())]
    return out + [fill(templar, d) for d in definitions if d["kind"] == "NetworkPolicy"]


def matches(selector, labels):
    return all(labels.get(k) == v for k, v in (selector or {}).get("matchLabels", {}).items())


def named(cluster, ns_ok, pod_selector):
    return sorted((ns, p[NAME]) for ns, p in cluster if ns_ok(ns) and matches(pod_selector, p))


def selector_problems(cluster):
    found = []
    for policy in policies():
        name, home = policy["metadata"]["name"], policy["metadata"]["namespace"]
        hit = named(cluster, lambda ns: ns == home, policy["spec"]["podSelector"])
        peers = [named(cluster, (lambda ns, peer=peer: matches(peer["namespaceSelector"], {"kubernetes.io/metadata.name": ns}))
                       if "namespaceSelector" in peer else (lambda ns: ns == home), peer.get("podSelector"))
                 for rule in policy["spec"].get("ingress", []) for peer in rule.get("from", []) if "ipBlock" not in peer]
        if name == OWN_POLICY:
            if hit != [(OWNER_NS, "approval-audit-owner")] or peers != [[(APPROVAL_NS, "approval-service")]]:
                found.append(f"{name} selects {hit} and admits {peers}")
        elif [h for h in hit if h[1].startswith("approval-") and h[1] != "approval-executor"]:
            found.append(f"{name} selects {hit}")
    return found


class Selectors(unittest.TestCase):
    def test_every_policy_selects_only_the_pods_it_names(self):
        self.assertEqual(selector_problems(pods()), [])
        self.assertLessEqual({OWN_POLICY, "approval-executor-allow-cluster-internal"}, {p["metadata"]["name"] for p in policies()})

    def test_a_workload_added_later_with_one_of_the_labels_is_caught(self):
        for ns, name in ((OWNER_NS, "approval-audit-owner"), (APPROVAL_NS, "approval-service")):
            self.assertTrue(selector_problems(pods() + [(ns, {NAME: name, "extra": "yes"})]), name)


# Rights: a model of the cluster's RBAC. The allowlist is the cluster administrators (subjects bound
# to cluster-admin), the cluster's controllers and the kubelets.
WRITES = {"create", "update", "patch"}
REACHING = [  # (api group, resource, verbs) that reach a token of the accounts or a pod running as one
    ("", "serviceaccounts/token", {"create"}), ("", "secrets", {"create"}), ("", "serviceaccounts", {"impersonate"}),
    ("", "pods", WRITES), ("", "pods/ephemeralcontainers", WRITES), ("", "pods/exec", {"create", "get"}),
    ("", "pods/attach", {"create", "get"}), ("", "nodes/proxy", {"create", "get"}), ("", "replicationcontrollers", WRITES),
    *(("apps", r, WRITES) for r in ("deployments", "replicasets", "statefulsets", "daemonsets")),
    *(("batch", r, WRITES) for r in ("jobs", "cronjobs")),
]
CONTROLLERS = ["deployment-controller", "replicaset-controller", "job-controller", "statefulset-controller", "tokens-controller"]
CLUSTER_ROLES = {  # the cluster's own grants, as fixtures
    "cluster-admin": [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}],
    "system:controllers": [{"apiGroups": ["", "apps", "batch"], "verbs": sorted(WRITES), "resources": ["pods", "secrets", "deployments", "replicasets", "jobs", "statefulsets"]}],
    "system:node": [{"apiGroups": [""], "resources": ["serviceaccounts/token", "pods"], "verbs": sorted(WRITES)}],
}
CLUSTER_BINDINGS = [("cluster-admin", [{"kind": "Group", "name": "system:masters"}]), ("system:node", [{"kind": "Group", "name": "system:nodes"}]),
                    ("system:controllers", [{"kind": "ServiceAccount", "namespace": "kube-system", "name": n} for n in CONTROLLERS])]


def allowed(s):
    return (s["kind"] == "Group" and s["name"] in {"system:masters", "system:nodes"}) or \
        (s["kind"] == "ServiceAccount" and s.get("namespace") == "kube-system" and s["name"] in CONTROLLERS)


def covers(granted, wanted):
    return "*" in granted or bool(set(granted) & set(wanted))


def reaches(rules):
    return any(covers(r.get("apiGroups", []), [g]) and covers(r.get("resources", []), [res]) and covers(r.get("verbs", []), verbs)
               for r in rules for g, res, verbs in REACHING)


def rights_problems(extra=()):
    """Subjects off the allowlist that reach a token or a pod, cluster-wide or in either namespace.
    `extra` holds test accounts: (namespace, rules, subject name), each granted by a Role and a RoleBinding."""
    roles, bindings = dict(CLUSTER_ROLES), [(None, ref, subjects) for ref, subjects in CLUSTER_BINDINGS]
    for d in all_docs():
        if d["kind"] == "ClusterRole":
            roles[d["metadata"]["name"]] = d["rules"]
        elif d["kind"] == "ClusterRoleBinding":
            bindings.append((None, d["roleRef"]["name"], d["subjects"]))
    for ns, rules, subject in extra:
        roles[subject], bindings = rules, bindings + [(ns, subject, [{"kind": "ServiceAccount", "name": subject, "namespace": "test"}])]
    return sorted({(s["kind"], s["name"]) for ns, ref, subjects in bindings if ns in {None, APPROVAL_NS, OWNER_NS}
                   and ref != "cluster-admin" and reaches(roles[ref]) for s in subjects if not allowed(s)})


class Rights(unittest.TestCase):
    def test_every_subject_that_reaches_a_token_or_a_pod_is_on_the_allowlist(self):
        self.assertEqual(rights_problems(), [])

    def test_an_account_with_only_create_on_secrets_in_the_approval_namespace_is_caught(self):
        rules = [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]}]
        self.assertEqual(rights_problems([(APPROVAL_NS, rules, "secrets-only")]), [("ServiceAccount", "secrets-only")])

    def test_an_account_with_only_create_on_deployments_is_caught(self):
        rules = [{"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["create"]}]
        self.assertEqual(rights_problems([(OWNER_NS, rules, "deployments-only")]), [("ServiceAccount", "deployments-only")])
        self.assertEqual(rights_problems([("elsewhere", rules, "elsewhere-only")]), [])


if __name__ == "__main__":
    unittest.main()
