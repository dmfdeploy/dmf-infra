"""What the preparation of the approval service's deployment adds, checked on rendered objects and on tasks.

The role's signal check, its checks of the page's certificate and command settings, the Secret read and
its hash, the service's flags, the mounts and groups of both pods, the console's switch and its image
assertion, all with Ansible's own templar and no cluster. Run the file with the Python of Ansible. The name
starts with `test_openbao_` so the CI shards collect it.
"""
import hashlib
import json
import re
import unittest
from pathlib import Path

import yaml
from ansible.template import Templar, trust_as_template

from test_cms_values_trust_info import BASE_VARIABLES, TEMPLATE as CMS_VALUES
from test_openbao_approval_deployment import (LOADER, ROLE, ROOT, ROLES, OWNER_NS, REQUIRED, defaults, owner,
                                              role_tasks, service, world, condition)

CMS = ROLES / "cms"
SIGNAL = "Refuse an install that the launcher did not signal"
SETTINGS = "Refuse an empty page TLS or command setting"
READ = "Read the page certificate's Secret"
KEYS = "Refuse a page certificate Secret that is missing or lacks a file"
HASH = "Hash the page certificate"
FIRST_OBJECT = "Create the approval namespace"
STOP_TEXT = ("The launcher didn't send the signal that it can enroll an approval passkey, or the signal couldn't be "
             "read. The install stopped before it deployed the approval page. Update the launcher, then install again.")
SHIPPED = {k: defaults(ROLE)[k] for k in ("approval_service_page_port", "approval_service_internal_port",
                                          "approval_service_audit_owner_port", "approval_service_page_connection_limit")}
CERT, KEY = "cert-text-one", "key-text-one"


def secret(**data):
    """The result of a read of the Secret, with the given data as its data."""
    return {"resources": [{"data": data}]}


def both(crt=CERT, key=KEY):
    return secret(**{"tls.crt": crt, "tls.key": key})


def tasks_of(path):
    """Every task of a tasks file, with the tasks inside blocks listed in place."""
    def flat(items):
        for task in items:
            if "block" in task:
                yield from flat(task["block"])
            else:
                yield task
    return list(flat(yaml.safe_load(path.read_text())))


def task_named(name):
    return next(t for t in role_tasks() if t["name"] == name)


def flags(deployment, container=0):
    """The container's flags as a list of (flag, value) pairs, and fail when the list is not pairs."""
    args = deployment["spec"]["template"]["spec"]["containers"][container]["args"]
    assert len(args) % 2 == 0, args
    return list(zip(args[0::2], args[1::2]))


def flag_map(deployment):
    pairs = flags(deployment)
    assert len({f for f, _ in pairs}) == len(pairs), pairs  # each flag appears once
    return dict(pairs)


def annotation(**extra):
    return service(**extra)["spec"]["template"]["metadata"]["annotations"]["checksum/page-tls"]


def checksum(read):
    """The value the role's hash task sets for the given Secret read."""
    value = task_named(HASH)["ansible.builtin.set_fact"]["approval_service_page_tls_checksum"]
    return Templar(loader=LOADER, variables=world(ROLE, approval_service_page_tls=read)).template(trust_as_template(value))


class LauncherSignal(unittest.TestCase):
    def test_only_the_exact_string_can_enroll_passes_and_the_listed_values_stop_the_role(self):
        self.assertTrue(condition(SIGNAL, dmf_launcher_signal="can-enroll"))
        self.assertFalse(condition(SIGNAL))  # missing
        for bad in ("", "other", "can-enroll\n", "Can-Enroll", 7, ["can-enroll"], {"a": "can-enroll"}):
            self.assertFalse(condition(SIGNAL, dmf_launcher_signal=bad), repr(bad))

    def test_the_stop_text_is_the_working_text_and_the_signal_check_is_the_first_task(self):
        first = role_tasks()[0]
        self.assertEqual(first["name"], SIGNAL)
        self.assertEqual(" ".join(first["ansible.builtin.assert"]["fail_msg"].split()), STOP_TEXT)

    def test_the_signal_check_and_every_new_check_come_before_the_first_task_that_writes_an_object(self):
        names = [t["name"] for t in role_tasks()]
        writers = [i for i, t in enumerate(role_tasks()) if "kubernetes.core.k8s" in t]
        self.assertEqual(names[writers[0]], FIRST_OBJECT)
        for new in (SIGNAL, SETTINGS, READ, KEYS, HASH):
            self.assertLess(names.index(new), writers[0], new)
        self.assertLess(names.index(HASH), names.index("Create the audit owner and the service"))
        self.assertEqual(names[names.index(READ):names.index(HASH) + 1], [READ, KEYS, HASH])


class PageSettings(unittest.TestCase):
    STRINGS = ("approval_service_page_tls_secret", "approval_service_page_tls_mount_path", "approval_service_page_cert_file",
               "approval_service_page_key_file", "approval_service_console_account")
    LISTS = ("approval_service_command", "approval_service_owner_command")

    def test_the_shipped_settings_pass_and_each_empty_or_wrong_setting_stops_the_role(self):
        self.assertTrue(condition(SETTINGS))
        for name in self.STRINGS:
            for bad in ("", "  ", 5, None, ["tls.crt"]):
                self.assertFalse(condition(SETTINGS, **{name: bad}), (name, bad))
        for name in self.LISTS:
            for bad in ([], "dmf-audit-owner", None, 5):
                self.assertFalse(condition(SETTINGS, **{name: bad}), (name, bad))

    def test_the_defaults_are_the_ports_8443_8080_8081_and_the_limit_20(self):
        self.assertEqual(SHIPPED, {"approval_service_page_port": 8443, "approval_service_internal_port": 8080,
                                   "approval_service_audit_owner_port": 8081, "approval_service_page_connection_limit": 20})

    def test_an_inventory_override_of_each_port_reaches_the_container_ports_and_the_flags(self):
        moved = {"approval_service_page_port": 9443, "approval_service_internal_port": 9080, "approval_service_audit_owner_port": 9081}
        deployment, owned = service(**moved), owner(**moved)
        ports = {p["name"]: p["containerPort"] for p in deployment["spec"]["template"]["spec"]["containers"][0]["ports"]}
        self.assertEqual(ports, {"page": 9443, "internal": 9080})
        self.assertEqual(owned["spec"]["template"]["spec"]["containers"][0]["ports"], [{"name": "owner", "containerPort": 9081}])
        got = flag_map(deployment)
        self.assertEqual((got["--public-port"], got["--internal-port"]), ("9443", "9080"))
        self.assertEqual(got["--owner-url"].rsplit(":", 1)[1], "9081")
        self.assertEqual(flags(owned), [("--directory", world(ROLE)["approval_service_record_mount_path"]), ("--port", "9081")])

    def test_the_shipped_ports_render_the_flags_and_container_ports(self):
        deployment = service(**SHIPPED)
        self.assertEqual({p["name"]: p["containerPort"] for p in deployment["spec"]["template"]["spec"]["containers"][0]["ports"]},
                         {"page": 8443, "internal": 8080})
        self.assertEqual(flag_map(deployment)["--public-port"], "8443")
        self.assertEqual(flag_map(deployment)["--internal-port"], "8080")


class Commands(unittest.TestCase):
    def test_the_service_command_defaults_to_the_service_and_an_override_replaces_it(self):
        def command(**extra):
            return service(**extra)["spec"]["template"]["spec"]["containers"][0]["command"]
        self.assertEqual(command(approval_service_command=defaults(ROLE)["approval_service_command"]), ["dmf-approval-service"])
        self.assertEqual(command(approval_service_command=["other-entry", "--x"]), ["other-entry", "--x"])

    def test_the_owner_command_defaults_to_the_owner_with_the_record_directory_and_the_owner_port(self):
        owned = owner(**SHIPPED, approval_service_owner_command=defaults(ROLE)["approval_service_owner_command"])
        container = owned["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["command"], ["dmf-audit-owner"])
        self.assertEqual(container["args"], ["--directory", world(ROLE)["approval_service_record_mount_path"], "--port", "8081"])
        self.assertEqual(owner(approval_service_owner_command=["other-owner"])["spec"]["template"]["spec"]["containers"][0]["command"], ["other-owner"])


class ServiceFlags(unittest.TestCase):
    def test_every_required_flag_appears_once_with_its_exact_value(self):
        self.assertEqual(flag_map(service(**SHIPPED)), {
            "--state-dir": "/state", "--counter-dir": "/counter", "--catalogue-dir": "/catalogue",
            "--rp-id": "approval.example.test", "--origin": "https://approval.example.test",
            "--console-username": "system:serviceaccount:dmf-cms:default",
            "--public-port": "8443", "--internal-port": "8080",
            "--owner-url": f"http://approval-audit-owner.{OWNER_NS}.svc.cluster.local:8081",
            "--owner-token-file": "/var/run/secrets/approval-audit-owner/token",
            "--page-cert-file": "/page-tls/tls.crt", "--page-key-file": "/page-tls/tls.key",
            "--unseal-key-file": "/unseal-key/private-key", "--store-ca-file": "/store-ca/ca.crt",
            "--store-url": f"https://openbao.{OWNER_NS}.svc.cluster.local:8200"})

    def test_the_owner_url_names_the_owners_service_namespace_and_port_and_follows_overrides(self):
        got = flag_map(service(approval_service_audit_owner_name="owner-x", openbao_namespace="ns-x", approval_service_audit_owner_port=9101))
        self.assertEqual(got["--owner-url"], "http://owner-x.ns-x.svc.cluster.local:9101")

    def test_the_console_account_defaults_to_default_and_an_override_or_a_moved_namespace_follows(self):
        self.assertEqual(defaults(ROLE)["approval_service_console_account"], "default")
        self.assertEqual(flag_map(service())["--console-username"], "system:serviceaccount:dmf-cms:default")
        self.assertEqual(flag_map(service(approval_service_console_account="console-x"))["--console-username"],
                         "system:serviceaccount:dmf-cms:console-x")
        self.assertEqual(flag_map(service(cms_namespace="ns-y"))["--console-username"], "system:serviceaccount:ns-y:default")

    def test_a_mount_path_or_file_name_override_renders_the_two_certificate_flags_exactly(self):
        got = flag_map(service(approval_service_page_tls_mount_path="/tls-x", approval_service_page_cert_file="a.crt",
                               approval_service_page_key_file="b.key"))
        self.assertEqual((got["--page-cert-file"], got["--page-key-file"]), ("/tls-x/a.crt", "/tls-x/b.key"))
        mount = next(m for m in service(approval_service_page_tls_mount_path="/tls-x")["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]
                     if m["name"] == "page-tls")
        self.assertEqual(mount, {"name": "page-tls", "mountPath": "/tls-x", "readOnly": True})


class Mounts(unittest.TestCase):
    def test_the_secret_volume_is_read_only_with_mode_0440_and_both_pods_set_the_group_and_its_change_policy(self):
        volume = next(v for v in service()["spec"]["template"]["spec"]["volumes"] if v["name"] == "page-tls")
        self.assertEqual(volume, {"name": "page-tls", "secret": {"secretName": "dmf-approval-page-tls", "defaultMode": 0o440}})
        mount = next(m for m in service()["spec"]["template"]["spec"]["containers"][0]["volumeMounts"] if m["name"] == "page-tls")
        self.assertEqual(mount, {"name": "page-tls", "mountPath": "/page-tls", "readOnly": True})
        for deployment in (service(), owner()):
            context = deployment["spec"]["template"]["spec"]["securityContext"]
            self.assertEqual((context["fsGroup"], context["fsGroupChangePolicy"]), (65534, "OnRootMismatch"))

    def test_one_variable_names_the_secret_in_the_read_and_in_the_volume(self):
        read = task_named(READ)["kubernetes.core.k8s_info"]
        self.assertEqual(read["name"], "{{ approval_service_page_tls_secret }}")
        self.assertEqual((read["kind"], read["namespace"]), ("Secret", "{{ approval_service_namespace }}"))
        moved = world(ROLE, approval_service_page_tls_secret="secret-x")
        self.assertEqual(Templar(loader=LOADER, variables=moved).template(trust_as_template(read["name"])), "secret-x")
        volume = next(v for v in service(approval_service_page_tls_secret="secret-x")["spec"]["template"]["spec"]["volumes"] if v["name"] == "page-tls")
        self.assertEqual(volume["secret"]["secretName"], "secret-x")


class PageSecret(unittest.TestCase):
    def test_an_absent_secret_or_one_missing_a_file_stops_the_role_and_one_with_both_files_passes(self):
        self.assertFalse(condition(KEYS, approval_service_page_tls={"resources": []}))
        self.assertFalse(condition(KEYS, approval_service_page_tls=secret(**{"tls.crt": CERT})))
        self.assertFalse(condition(KEYS, approval_service_page_tls=secret(**{"tls.key": KEY})))
        self.assertTrue(condition(KEYS, approval_service_page_tls=both()))

    def test_the_hash_is_the_sha256_of_the_certificate_as_the_secret_holds_it(self):
        self.assertEqual(checksum(both()), hashlib.sha256(CERT.encode()).hexdigest())

    def test_a_different_certificate_gives_a_different_annotation_and_a_different_key_or_a_repeat_gives_the_same(self):
        first = annotation(approval_service_page_tls_checksum=checksum(both()))
        self.assertEqual(first, annotation(approval_service_page_tls_checksum=checksum(both())))
        self.assertEqual(first, annotation(approval_service_page_tls_checksum=checksum(both(key="key-text-two"))))
        self.assertNotEqual(first, annotation(approval_service_page_tls_checksum=checksum(both(crt="cert-text-two"))))
        self.assertEqual(first, hashlib.sha256(CERT.encode()).hexdigest())


class Secrecy(unittest.TestCase):
    def test_the_read_hides_its_result_and_no_new_check_reads_the_secrets_data_into_its_text(self):
        self.assertIs(task_named(READ)["no_log"], True)
        for name in (SIGNAL, SETTINGS, KEYS):
            self.assertNotIn("{{", task_named(name)["ansible.builtin.assert"]["fail_msg"], name)
        self.assertNotIn("approval_service_page_tls.", json.dumps([task_named(n) for n in (SIGNAL, SETTINGS, READ)]))

    def test_the_hash_task_stores_only_the_hash(self):
        self.assertEqual(list(task_named(HASH)["ansible.builtin.set_fact"]), ["approval_service_page_tls_checksum"])
        self.assertTrue(task_named(HASH)["ansible.builtin.set_fact"]["approval_service_page_tls_checksum"].endswith("| hash('sha256') }}"))


def console_text(**extra):
    out = Templar(loader=LOADER, variables={**BASE_VARIABLES, **extra}).template(trust_as_template(CMS_VALUES.read_text()))
    return out if isinstance(out, str) else yaml.safe_dump(out)


def console_text_without_approval_block():
    text = CMS_VALUES.read_text()
    block = re.search(r"\{% if cms_approval_enabled.*?\{% endif %\}\n", text, re.S)
    assert block and "approval:" in block.group(0)
    return Templar(loader=LOADER, variables=BASE_VARIABLES).template(trust_as_template(text.replace(block.group(0), "")))


class ConsoleSwitch(unittest.TestCase):
    URL = "http://approval-service-internal.dmf-approval.svc.cluster.local:8080"

    def test_with_the_value_unset_or_false_the_values_file_is_the_file_without_the_block(self):
        today = console_text_without_approval_block()
        self.assertNotIn("approval:", today)
        self.assertEqual(console_text(), today)
        self.assertEqual(console_text(cms_approval_enabled=False), today)
        self.assertEqual(console_text(cms_approval_enabled="false"), today)

    def test_with_the_value_true_the_values_hold_the_switch_and_the_service_url(self):
        values = yaml.safe_load(console_text(cms_approval_enabled=True, cms_approval_service_url=self.URL))
        self.assertEqual(values["approval"], {"enabled": True, "serviceUrl": self.URL})
        self.assertNotIn("approval", yaml.safe_load(console_text(cms_approval_enabled=False)))

    def test_the_values_template_sets_neither_a_service_account_nor_setup_requests(self):
        for word in ("serviceAccountName", "setupRequests"):
            self.assertNotIn(word, CMS_VALUES.read_text(), "the service's --console-username must follow a change here")

    def test_the_value_follows_the_approval_switch(self):
        self.assertEqual(defaults(CMS)["cms_approval_enabled"], "{{ dmf_approval_on | default(false) }}")

    def test_the_service_url_equals_the_approval_roles_names_and_follows_an_override_of_each(self):
        url = defaults(CMS)["cms_approval_service_url"]
        role = defaults(ROLE)
        names = {"approval_service_internal_service_name": role["approval_service_internal_service_name"],
                 "approval_service_namespace": role["approval_service_namespace"],
                 "approval_service_internal_port": role["approval_service_internal_port"]}

        def rendered(variables):
            return Templar(loader=LOADER, variables=variables).template(trust_as_template(url))
        self.assertEqual(rendered(names), self.URL)
        self.assertEqual(rendered({}), self.URL)  # the console's own fallbacks equal the role's defaults
        self.assertEqual(rendered({**names, "approval_service_internal_service_name": "svc-x"}), self.URL.replace("approval-service-internal", "svc-x"))
        self.assertEqual(rendered({**names, "approval_service_namespace": "ns-x"}), self.URL.replace("dmf-approval", "ns-x"))
        self.assertEqual(rendered({**names, "approval_service_internal_port": 9080}), self.URL.replace("8080", "9080"))


class ConsoleTagAssertion(unittest.TestCase):
    NAME = "Assert the deployed console runs the effective image"

    def setUp(self):
        self.tasks = tasks_of(CMS / "tasks/main.yml")
        self.task = next(t for t in self.tasks if t["name"] == self.NAME)

    def holds(self, deployments, tag="1.2.3"):
        variables = {"_cms_deployment": {"resources": deployments}, "cms_image_repository": "registry.example.test/dmf-cms", "cms_image_tag": tag}
        templar = Templar(loader=LOADER, variables=variables)
        return all(templar.template(trust_as_template("{{ " + c + " }}")) for c in self.task["ansible.builtin.assert"]["that"])

    @staticmethod
    def deployment(image):
        return {"spec": {"template": {"spec": {"containers": [{"image": image}, {"image": "other"}]}}}}

    def test_it_runs_only_when_the_value_is_true_and_after_the_helm_task_and_the_wait(self):
        self.assertEqual(self.task["when"], "cms_approval_enabled | default(false) | bool")
        names = [t["name"] for t in self.tasks]
        self.assertGreater(names.index(self.NAME), names.index("Wait for DMF Console deployment to be ready"))
        self.assertGreater(names.index(self.NAME), names.index("Deploy DMF Console via Helm"))
        for value, expected in ((None, False), (False, False), (True, True)):
            variables = {} if value is None else {"cms_approval_enabled": value}
            got = Templar(loader=LOADER, variables=variables).template(trust_as_template("{{ " + self.task["when"] + " }}"))
            self.assertIs(got, expected, value)

    def test_it_passes_for_one_deployment_with_the_effective_image_and_fails_otherwise(self):
        good = self.deployment("registry.example.test/dmf-cms:1.2.3")
        self.assertTrue(self.holds([good]))
        self.assertFalse(self.holds([self.deployment("registry.example.test/dmf-cms:1.2.4")]))
        self.assertFalse(self.holds([self.deployment("other.example.test/dmf-cms:1.2.3")]))
        self.assertFalse(self.holds([]))
        self.assertFalse(self.holds([good, good]))
        self.assertNotIn("{{", self.task["ansible.builtin.assert"]["fail_msg"])

    def test_the_effective_repository_is_defined_in_the_role_defaults(self):
        self.assertIn("cms_image_repository", defaults(CMS))


class Inert(unittest.TestCase):
    def test_the_page_certificate_default_is_the_lifetime_of_the_install_ca(self):
        cert = yaml.safe_load((ROOT / "roles/base/cert-manager/defaults/main.yml").read_text())
        self.assertEqual(cert["cert_manager_approval_page_duration"], "17520h")
        self.assertEqual(cert["cert_manager_approval_page_secret"], defaults(ROLE)["approval_service_page_tls_secret"])


if __name__ == "__main__":
    unittest.main()
