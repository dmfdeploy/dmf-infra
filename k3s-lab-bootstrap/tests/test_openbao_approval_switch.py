"""What switches the approval service on: playbook 655 and its import, the two pinned values, the mirror
entry in 630, the console's tag and value, the launcher's files and the wait for the service.

The plays and templates render with Ansible (the render helper of `test_dmf_promsd_image_pin.py` runs
`ansible-playbook` on localhost) or with its templar, and no task runs. Run the file with the Python of
Ansible. The name starts with `test_openbao_` so the CI shards collect it.
"""
import re
import unittest

import yaml
from ansible.template import Templar, trust_as_template

from test_dmf_promsd_image_pin import _play, _render
from test_openbao_approval_deployment import LOADER, ROLE, ROOT, defaults

PLAYBOOKS = ROOT / "playbooks"
P630, P650, P655 = (PLAYBOOKS / f"{n}.yml" for n in ("630-zot-seed-platform", "650-dmf-cms", "655-approval-service"))
SANDBOX, OTHER = ROOT / "bootstrap-sandbox-provision-post-seed.yml", ROOT / "bootstrap-provision-post-seed.yml"
CMS = ROOT / "roles/stack/operator/cms"
APPROVAL_VARS, RELEASE_VARS = ROOT / "vars/dmf-approval.yml", ROOT / "vars/dmf-cms-release.yml"
DIGEST = "sha256:234b3d22b3cbc0e1f05f1cbed3fff587429f1701a2864c284ba431e66ae6955f"
PAGE = {"dmf_approval_page_name": "approval.example.test"}
LOOKUP = re.compile(r"lookup\('pipe',[^)]*\)")
HAS_NAME = "dmf_approval_page_name | default('') | length > 0"
TLS_REFUSAL = "refusing to start: the page's certificate or key isn't usable"  # dmf-init 300ed80, approval/serve.py:24


def imports(path):
    return [p["import_playbook"] for p in yaml.safe_load(path.read_text()) if "import_playbook" in p]


def files_of(play):
    return [f.replace("{{ playbook_dir }}", str(P630.parent)) for f in play["vars_files"]]


def no_lookup(expression):
    """The expression with the lookup of origin/main:VERSION replaced by a fixed tag, so it renders without a checkout."""
    assert LOOKUP.search(expression) and "origin/main:VERSION" in expression
    return LOOKUP.sub("'9.9.9'", expression).replace(" | trim", "")


class Playbook655(unittest.TestCase):
    def test_the_play_deploys_the_role_with_one_replica_each_and_the_image_by_digest_only_with_a_page_name(self):
        (play,) = yaml.safe_load(P655.read_text())
        self.assertEqual((play["hosts"], play["become"], play["gather_facts"]), ("k3s_control[0]", True, False))
        self.assertEqual(play["vars_files"], ["{{ playbook_dir }}/../vars/service-hosts.yml", "{{ playbook_dir }}/../vars/dmf-approval.yml"])
        cluster, role = play["roles"]
        self.assertEqual((cluster["role"], role["role"]), ("base/cluster-ready", "stack/operator/approval-service"))
        self.assertEqual(cluster["when"], "dmf_approval_page_name | default('') | length > 0")
        self.assertEqual(role["when"], cluster["when"])
        self.assertEqual(role["vars"], {"approval_service_replicas": 1, "approval_service_audit_owner_replicas": 1,
                                        "approval_service_image": "{{ dmf_registry_host_effective ~ '/dmf-init-approval@' ~ dmf_approval_image_digest }}"})

    def test_the_image_reference_renders_with_the_registry_host_and_the_pinned_digest(self):
        (play,) = yaml.safe_load(P655.read_text())
        got = _render(files_of(play), {}, {"image": play["roles"][1]["vars"]["approval_service_image"],
                                           "host": "{{ dmf_registry_host_effective }}"})
        self.assertEqual(got["image"], f"{got['host']}/dmf-init-approval@{DIGEST}")
        self.assertTrue(got["host"])

    def test_the_sandbox_post_seed_imports_it_right_after_650_and_the_other_post_seed_does_not(self):
        names = imports(SANDBOX)
        self.assertEqual(names[names.index("playbooks/650-dmf-cms.yml") + 1], "playbooks/655-approval-service.yml")
        self.assertEqual(names.count("playbooks/655-approval-service.yml"), 1)
        self.assertIn("approval-service", next(p for p in yaml.safe_load(SANDBOX.read_text()) if p.get("import_playbook") == "playbooks/655-approval-service.yml")["tags"])
        self.assertNotIn("655", OTHER.read_text())
        self.assertIn("playbooks/650-dmf-cms.yml", imports(OTHER))


class PinnedValues(unittest.TestCase):
    def test_the_two_vars_files_hold_exactly_the_pinned_values(self):
        self.assertEqual(yaml.safe_load(APPROVAL_VARS.read_text()), {"dmf_approval_image_tag": "0.5.1", "dmf_approval_image_digest": DIGEST})
        self.assertEqual(yaml.safe_load(RELEASE_VARS.read_text()), {"dmf_cms_release_tag": "0.44.0"})
        self.assertRegex(DIGEST, r"^sha256:[0-9a-f]{64}$")

    def test_630_copies_the_whole_index_by_the_pinned_digest_into_the_registry_repository(self):
        play = _play(P630)
        entry = next(i for i in play["vars"]["zot_seed_images"] if i["name"] == "dmf-init-approval")
        self.assertEqual(entry, {"name": "dmf-init-approval", "tag": "{{ dmf_approval_image_tag }}",
                                 "source_digest": "{{ dmf_approval_image_digest }}", "all_platforms": True,
                                 "zot_repo": "{{ zot_registry_host }}/dmf-init-approval"})
        self.assertIn("{{ playbook_dir }}/../vars/dmf-approval.yml", play["vars_files"])

    def test_630_lists_the_entry_for_mirroring_only_with_a_page_name(self):
        play = _play(P630)
        expression = "{{ zot_seed_images_index | map(attribute='name') | list }}"
        for extra, present in ((PAGE, True), ({}, False), ({"dmf_approval_page_name": ""}, False)):
            got = _render(files_of(play), {**play["vars"], **extra}, {"names": expression})["names"]
            self.assertEqual("dmf-init-approval" in got, present, extra)
            self.assertIn("dmf-promsd", got)  # the other whole-index entries stay


class ConsoleTag(unittest.TestCase):
    def tags(self, expression, play_vars, vars_files):
        """The tag for each case: override set with and without a page name, a page name only, neither."""
        cases = {"override_page": {**PAGE, "cms_image_tag_override": "7.7.7"}, "override": {"cms_image_tag_override": "7.7.7"},
                 "page": PAGE, "neither": {}}
        return {name: _render(vars_files, {**play_vars, **extra}, {"tag": no_lookup(expression)})["tag"] for name, extra in cases.items()}

    def check(self, got):
        self.assertEqual(got, {"override_page": "7.7.7", "override": "7.7.7", "page": "0.44.0", "neither": "9.9.9"})

    def test_630_takes_the_override_then_the_release_with_a_page_name_then_the_lookup(self):
        play = _play(P630)
        self.assertIn("{{ playbook_dir }}/../vars/dmf-cms-release.yml", play["vars_files"])
        self.check(self.tags(play["vars"]["dmf_cms_image_tag"], {}, files_of(play)))

    def test_the_console_role_takes_the_override_then_the_release_with_a_page_name_then_the_lookup(self):
        expression = yaml.safe_load((CMS / "defaults/main.yml").read_text())["cms_image_tag"]
        self.check(self.tags(expression, {"cms_chart_source_path": "/chart"}, [str(RELEASE_VARS)]))

    def test_the_lookup_branch_is_the_only_place_that_reads_the_checkout(self):
        for expression in (_play(P630)["vars"]["dmf_cms_image_tag"], yaml.safe_load((CMS / "defaults/main.yml").read_text())["cms_image_tag"]):
            self.assertEqual(len(LOOKUP.findall(expression)), 1)
            self.assertRegex(expression, r"default\(dmf_cms_release_tag if \(" + re.escape(HAS_NAME) + r"\) else \(lookup")

    def test_650_loads_the_release_file_and_the_value_comes_from_the_role_default_alone(self):
        self.assertIn("{{ playbook_dir }}/../vars/dmf-cms-release.yml", _play(P650)["vars_files"])
        self.assertNotIn("cms_approval_enabled", P650.read_text())
        for prelude in ROOT.glob("bootstrap-sandbox-*.yml"):  # the manage lane runs 650 without the prelude
            self.assertNotIn("cms_approval_enabled", prelude.read_text(), prelude.name)
        value = defaults(CMS)["cms_approval_enabled"]
        self.assertEqual(value, "{{ " + HAS_NAME + " }}")
        for extra, expected in ((PAGE, True), ({}, False), ({"dmf_approval_page_name": ""}, False)):
            self.assertIs(Templar(loader=LOADER, variables=extra).template(trust_as_template(value)), expected, extra)


class LauncherFiles(unittest.TestCase):
    def test_the_signal_file_is_the_line_the_launcher_reads_with_one_final_line_feed(self):
        self.assertEqual((ROOT / "launcher-signal.txt").read_bytes(), b"dmf_launcher_signal=can-enroll\n")

    def test_the_capability_line_the_playbook_and_the_signal_file_arrive_together(self):
        lines = [x.strip() for x in (ROOT / "install-capabilities.txt").read_text().splitlines()]
        self.assertIn("approval-page", lines)
        self.assertIn("openbao-seed-in-install", lines)
        self.assertTrue((ROOT / "launcher-signal.txt").is_file())
        self.assertIn("playbooks/655-approval-service.yml", imports(SANDBOX))
        self.assertEqual([f.name for f in PLAYBOOKS.rglob("*.yml") if "stack/operator/approval-service" in f.read_text()], ["655-approval-service.yml"])


def ready_tasks():
    tasks = yaml.safe_load((ROLE / "tasks/ready.yml").read_text())
    (block,) = tasks
    return block["block"], {t["name"]: t for t in block["rescue"]}


def pod(*statuses, restarts=0):
    return {"metadata": {"name": "approval-service-0"},
            "status": {"containerStatuses": [{"restartCount": restarts, **s} for s in statuses]}}


RUNNING = {"state": {"running": {}}, "lastState": {}}
PULL = {"state": {"waiting": {"reason": "ErrImagePull"}}}
BACKOFF = {"state": {"waiting": {"reason": "ImagePullBackOff"}}}
OOM = {"lastState": {"terminated": {"reason": "OOMKilled"}}}
CRASH = {"state": {"waiting": {"reason": "CrashLoopBackOff"}}, "lastState": {"terminated": {"reason": "Error"}}}
TEXTS = {
    "pull": "The approval service's image could not be pulled. Check that the cluster's registry holds dmf-init-approval: kubectl -n dmf-approval describe pod -l app.kubernetes.io/name=approval-service",
    "memory": "The approval service ran out of memory and stopped. Its limit is approval_service_memory_limit. See: kubectl -n dmf-approval describe pod -l app.kubernetes.io/name=approval-service",
    "certificate": "The approval service refused the page's certificate or key. Check the Secret dmf-approval-page-tls and its Certificate: kubectl -n dmf-approval get certificate dmf-approval-page",
    "other": "The approval service did not get ready. Read its log: kubectl -n dmf-approval logs deploy/approval-service, with --previous after a restart",
}


class Readiness(unittest.TestCase):
    def cause(self, pods, log=None):
        _, rescue = ready_tasks()
        variables = {**defaults(ROLE), "approval_service_pods": {"resources": pods}}
        if log is not None:
            variables["approval_service_log"] = {"log": log}
        expression = rescue["Name the cause"]["ansible.builtin.set_fact"]["approval_service_cause"]
        return Templar(loader=LOADER, variables=variables).template(trust_as_template(expression)).strip()

    def test_the_wait_is_30_tries_10_seconds_apart_and_runs_only_with_a_replica(self):
        wait, _ = ready_tasks()
        self.assertEqual((wait[0]["retries"], wait[0]["delay"]), ("{{ approval_service_ready_retries }}", "{{ approval_service_ready_delay }}"))
        raw = defaults(ROLE)
        self.assertEqual((raw["approval_service_ready_retries"], raw["approval_service_ready_delay"]), (30, 10))
        include = yaml.safe_load((ROLE / "tasks/main.yml").read_text())[-1]
        self.assertEqual((include["ansible.builtin.include_tasks"], include["when"]), ("ready.yml", "approval_service_replicas | int > 0"))

    def test_the_wait_ends_when_the_applied_generation_is_updated_and_one_replica_is_ready(self):
        wait, _ = ready_tasks()
        until = wait[0]["until"]
        done = {"metadata": {"generation": 3}, "spec": {"replicas": 1}, "status": {"observedGeneration": 3, "updatedReplicas": 1, "readyReplicas": 1}}

        def deployment(**status):
            return {**done, "status": {**done["status"], **status}}

        cases = (([], False), ([{"metadata": {"generation": 3}, "spec": {"replicas": 1}, "status": {}}], False),
                 ([deployment(readyReplicas=0)], False),
                 ([deployment(observedGeneration=2)], False),  # the old pod is still ready, the new generation is not seen
                 ([deployment(updatedReplicas=0)], False),  # seen, but no replica of the new template yet
                 ([deployment()], True))
        for resources, expected in cases:
            got = Templar(loader=LOADER, variables={"approval_service_deployment": {"resources": resources}}).template(trust_as_template("{{ " + until + " }}"))
            self.assertIs(got, expected, resources)

    def test_each_cause_is_named_from_the_pod_records_and_the_log(self):
        self.assertEqual(self.cause([pod(RUNNING)]), "other")  # a record as the cluster writes it, with an empty last state
        self.assertEqual(self.cause([{"metadata": {"name": "p"}, "status": {}}]), "other")  # no container status yet
        self.assertEqual(self.cause([pod(PULL)]), "pull")
        self.assertEqual(self.cause([pod(BACKOFF)]), "pull")
        self.assertEqual(self.cause([pod(OOM)]), "memory")
        self.assertEqual(self.cause([pod(CRASH)], log=TLS_REFUSAL + "\n"), "certificate")
        self.assertEqual(self.cause([pod(CRASH)], log="Traceback: something else"), "other")
        self.assertEqual(self.cause([pod(CRASH)], log=""), "other")
        self.assertEqual(self.cause([pod(CRASH)]), "other")  # no log read
        self.assertEqual(self.cause([]), "other")  # no pod

    def test_the_first_cause_that_holds_wins(self):
        self.assertEqual(self.cause([pod({**PULL, **OOM})], log=TLS_REFUSAL), "pull")
        self.assertEqual(self.cause([pod({**CRASH, **OOM})], log=TLS_REFUSAL), "memory")
        self.assertEqual(self.cause([pod(CRASH, PULL)]), "pull")  # any container of any pod

    def test_each_stop_text_is_fixed_and_reads_nothing_but_the_cause(self):
        _, rescue = ready_tasks()
        msg = rescue["Stop with the cause"]["ansible.builtin.fail"]["msg"]
        self.assertEqual(set(re.findall(r"approval_service_\w+", msg.split("}[")[1])), {"approval_service_cause"})
        for cause, text in TEXTS.items():
            got = Templar(loader=LOADER, variables={"approval_service_cause": cause}).template(trust_as_template(msg))
            self.assertEqual(got, text)
        for name in ("pods", "log", "deployment"):
            self.assertNotIn(f"approval_service_{name}", msg)

    def test_the_log_read_hides_its_result_survives_a_failed_read_and_takes_the_previous_log_after_a_restart(self):
        _, rescue = ready_tasks()
        read = rescue["Read the service's log"]
        self.assertIs(read["no_log"], True)
        self.assertIs(read["failed_when"], False)
        self.assertEqual(read["when"], "approval_service_pods.resources | length > 0")
        for restarts, previous in ((0, False), (2, True)):
            variables = {"approval_service_pods": {"resources": [pod({}, restarts=restarts)]}}
            got = Templar(loader=LOADER, variables=variables).template(trust_as_template(read["kubernetes.core.k8s_log"]["previous"]))
            self.assertIs(got, previous, restarts)

    def test_the_match_text_is_the_text_the_service_prints_for_a_certificate_it_cannot_use(self):
        # The same text as PAGE_TLS_REFUSAL in dmf-init 300ed80, approval/serve.py:24.
        self.assertEqual(defaults(ROLE)["approval_service_tls_refusal"], TLS_REFUSAL)


if __name__ == "__main__":
    unittest.main()
