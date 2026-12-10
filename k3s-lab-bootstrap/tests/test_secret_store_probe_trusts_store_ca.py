"""The sealed-store probe verifies the store's certificate against the store's own CA.

The store has its own CA, independent of the TLS mode of the site. A probe that
trusts the site's local CA, or the system roots, fails the handshake on every
lane and reports a healthy store as unreachable.

The test renders the exporter's Helm values with the role defaults, finds the
module that the `secret-store-health` target names, and checks three things:
the module's `ca_file` is a file that the exporter mounts, the mount comes from
the ConfigMap that the role publishes, and the role fills that ConfigMap from the
store CA's own Secret and not from the site's CA.
"""
import ast
import pathlib
import unittest

import jinja2
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
BLACKBOX = ROOT / "roles/base/blackbox-exporter"
PROMETHEUS_DEFAULTS = ROOT / "roles/base/prometheus/defaults/main.yml"
CERT_MANAGER = ROOT / "roles/base/cert-manager"


def _render_values():
    context = yaml.safe_load((BLACKBOX / "defaults/main.yml").read_text())
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["to_nice_yaml"] = lambda v, indent=2: yaml.safe_dump(
        v, indent=indent, default_flow_style=False)
    env.filters["to_yaml"] = lambda v: yaml.safe_dump(v)
    env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes")
    env.filters["indent"] = lambda s, n, first=False: "\n".join(
        (" " * n if (i or first) else "") + line
        for i, line in enumerate(str(s).splitlines()))

    def render(value):
        if isinstance(value, str):
            return env.from_string(value).render(**context)
        if isinstance(value, dict):
            return {k: render(v) for k, v in value.items()}
        if isinstance(value, list):
            return [render(v) for v in value]
        return value

    context = render(context)
    text = env.from_string((BLACKBOX / "templates/values.yml.j2").read_text()).render(**context)
    return context, yaml.safe_load(text)


class SecretStoreProbeTrustsStoreCa(unittest.TestCase):
    def setUp(self):
        self.defaults, self.values = _render_values()
        targets = yaml.safe_load(PROMETHEUS_DEFAULTS.read_text())["prometheus_static_probe_targets"]
        self.target = next(t for t in targets if t["name"] == "secret-store-health")
        self.module = self.values["config"]["modules"][self.target["module"]]

    def test_module_names_a_ca_file(self):
        ca_file = self.module["http"].get("tls_config", {}).get("ca_file")
        self.assertTrue(ca_file, "the module the store probe uses names no ca_file")
        self.assertFalse(self.module["http"].get("tls_config", {}).get("insecure_skip_verify"))

    def test_ca_file_is_the_mounted_store_ca(self):
        ca_file = self.module["http"]["tls_config"]["ca_file"]
        mounts = self.values["extraConfigmapMounts"]
        self.assertEqual([m["mountPath"] for m in mounts], [str(pathlib.PurePosixPath(ca_file).parent)])
        self.assertEqual(mounts[0]["configMap"], self.defaults["blackbox_store_ca_configmap"])
        # A subPath mount never follows a change of the ConfigMap.
        self.assertNotIn("subPath", mounts[0])

    def test_probe_targets_follow_the_replica_count(self):
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        raw = yaml.safe_load(PROMETHEUS_DEFAULTS.read_text())["prometheus_secret_store_probe_targets"]
        path = ":8200/v1/sys/health?standbyok=true"
        def targets(**extra):
            return ast.literal_eval(env.from_string(raw).render(**extra))
        self.assertEqual(targets(), ["https://openbao.openbao.svc.cluster.local" + path])
        self.assertEqual(targets(openbao_replicas=3), [
            f"https://openbao-{i}.openbao-internal.openbao.svc.cluster.local" + path for i in range(3)])

    def test_mount_does_not_depend_on_the_site_tls_mode(self):
        # No lane switch: the same mount renders whatever the TLS mode is.
        text = (BLACKBOX / "templates/values.yml.j2").read_text()
        self.assertNotIn("dmf_tls_mode", text)
        self.assertNotIn("local_ca", text + (BLACKBOX / "defaults/main.yml").read_text())

    def test_configmap_comes_from_the_store_ca_not_the_site_ca(self):
        tasks = yaml.safe_load((BLACKBOX / "tasks/main.yml").read_text())
        include = next(t for t in tasks if "ansible.builtin.include_role" in t)
        self.assertEqual(include["ansible.builtin.include_role"]["tasks_from"], "openbao-ca-bundle.yml")
        publish = next(t for t in tasks if "kubernetes.core.k8s" in t
                       and t["kubernetes.core.k8s"]["definition"]["kind"] == "ConfigMap")
        definition = publish["kubernetes.core.k8s"]["definition"]
        self.assertIn("blackbox_store_ca_configmap", definition["metadata"]["name"])
        self.assertIn("cert_manager_openbao_ca_bundle_pem", definition["data"]["ca.crt"])
        self.assertLess(tasks.index(include), tasks.index(publish))
        # The helper reads the CA's own Secret, which holds the store's CA.
        helper = (CERT_MANAGER / "tasks/openbao-ca-bundle.yml").read_text()
        self.assertIn("cert_manager_openbao_ca_secret_name", helper)
        cm_defaults = yaml.safe_load((CERT_MANAGER / "defaults/main.yml").read_text())
        self.assertEqual(cm_defaults["cert_manager_openbao_ca_secret_name"], "openbao-ca-tls")


if __name__ == "__main__":
    unittest.main()
