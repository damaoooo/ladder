"""Run both deployment entrypoints with external effects stubbed out."""
import contextlib
import io
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]


class EntrypointTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "needs Linux bash")
    def test_installer_before_up_and_optional_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            cwd = Path(temp)
            # Only mocked binaries are reachable, including apt-get, docker and cp.
            for name in ("apt-get", "pip3", "python3", "docker", "systemctl", "cp", "rm"):
                stub = cwd / name
                stub.write_text(
                    '#!/bin/bash\n'
                    'echo "${0##*/} $*" >> calls\n'
                    'if [[ $1 == ./network_tuning.py ]]; then exit "$STATUS"; fi\n'
                )
                stub.chmod(0o755)
            script = (ROOT / "start.sh").read_text().replace("EUID != 0", "0 != 0")
            for result in ("0", "1"):
                (cwd / "calls").write_text("")
                run = subprocess.run(
                    ["/bin/bash", "-s", "--", "-d", "test.invalid", "-p", "fake"],
                    cwd=temp, input=script, text=True, capture_output=True, check=True,
                    env={"PATH": temp, "STATUS": result},
                )
                calls = (cwd / "calls").read_text().splitlines()
                tune = "python3 ./network_tuning.py --apply"
                self.assertEqual(calls.count(tune), 1)
                self.assertLess(calls.index(tune), calls.index("docker compose up -d"))
                self.assertEqual("Network tuning failed" in run.stdout, result == "1")

    def test_updater_before_restart_and_optional_failure(self):
        ladder = MagicMock()
        ladder.get_configs.return_value = ("{}", {})
        ladder.get_cloudflare_token.return_value = ("fake", "fake")
        for result in (0, 1):
            calls = []
            ladder.reset_mock()
            with patch.dict(sys.modules, {"ladder": ladder}), \
                    patch.object(sys, "argv", ["update.py", "-p", "fake", "-d", "test.invalid"]), \
                    patch.object(os, "geteuid", return_value=0, create=True), \
                    patch("os.path.exists", return_value=True), patch("os.remove"), \
                    patch("os.system", side_effect=lambda cmd: calls.append(cmd) or 0), \
                    patch("subprocess.call", side_effect=lambda cmd: calls.append(cmd) or result), \
                    contextlib.redirect_stdout(io.StringIO()):
                runpy.run_path(str(ROOT / "update.py"), run_name="__main__")
            tune = [sys.executable, "./network_tuning.py", "--apply"]
            self.assertEqual(calls.count(tune), 1)
            self.assertLess(calls.index(tune), calls.index("docker-compose down"))
            self.assertIn("docker-compose up -d", calls)
            self.assertEqual(ladder.print_red.called, result == 1)
