"""The ESO/OpenBao health check fails when no host is in k3s_control.

Ansible skips a play whose hosts pattern matches nothing and the run still
succeeds, so AWX showed a green job for a check that never ran
(dmfdeploy/dmfdeploy#1033). Each case runs the real playbook with a small
inventory.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOK = Path(
    os.environ.get(
        "HEALTH_CHECK_PLAYBOOK",
        ROOT / "playbooks/runbooks/eso-openbao-health-check.yml",
    )
)
GUARD_MESSAGE = "No host matched the k3s_control group"
FIRST_CHECK_TASK = "Check OpenBao pod readiness"


class HealthCheckHostGuardTest(unittest.TestCase):
    def run_playbook(self, inventory_text):
        with tempfile.TemporaryDirectory() as tmp:
            inventory = Path(tmp) / "inventory.ini"
            inventory.write_text(inventory_text)
            env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="False")
            # Keep Ansible's temporary files in the test folder.
            env["ANSIBLE_LOCAL_TEMP"] = tmp
            return subprocess.run(
                ["ansible-playbook", "-i", str(inventory), str(PLAYBOOK)],
                capture_output=True,
                text=True,
                env=env,
                cwd=tmp,
                check=False,
            )

    def test_no_control_host_fails_the_run(self):
        result = self.run_playbook("[k3s_control]\n\n[other]\nlocalhost ansible_connection=local\n")
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn(GUARD_MESSAGE, output)
        self.assertNotIn(FIRST_CHECK_TASK, output)

    def test_control_host_reaches_the_first_check(self):
        # The host is unreachable on purpose: the run reaches the first check
        # task but no module runs, so the test never touches a real cluster.
        result = self.run_playbook(
            "[k3s_control]\n"
            "control-test ansible_host=127.0.0.1 ansible_port=9 ansible_connection=ssh "
            "ansible_ssh_common_args='-o BatchMode=yes -o ConnectTimeout=2'\n"
        )
        output = result.stdout + result.stderr
        self.assertNotIn(GUARD_MESSAGE, output)
        self.assertIn("TASK [Assert the k3s_control group has a host]", output)
        self.assertIn(f"TASK [{FIRST_CHECK_TASK}]", output)
        self.assertIn("UNREACHABLE", output)


if __name__ == "__main__":
    unittest.main()
