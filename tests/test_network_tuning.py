import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import network_tuning as net


class TuningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.t = net.NetworkTuning(self.root)
        self.live = {
            net.CC: "cubic", net.AVAILABLE: "reno cubic bbr",
            net.QDISC: "fq_codel", net.MTU: "0",
            "net.core.rmem_max": "212992", "net.core.wmem_max": "212992",
            "net.ipv4.tcp_rmem": "4096 262144 6291456",
            "net.ipv4.tcp_wmem": "4096 16384 4194304",
        }
        self.initial = self.live.copy()
        self.t.read = self.live.get
        self.t.write = Mock(side_effect=self.live.__setitem__)
        self.t.load = Mock(return_value=True)
        redirect = contextlib.redirect_stdout(io.StringIO())
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_read_only_modes(self):
        self.live[net.AVAILABLE] = "reno cubic"
        self.t.run("check")
        self.t.run("dry-run")
        self.t.load.assert_not_called()
        self.t.write.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_apply_repeat_and_rollback(self):
        self.t.run("apply")
        self.assertEqual(self.live[net.CC], "bbr")
        self.assertEqual(self.live[net.QDISC], "fq")
        self.assertEqual(self.live[net.MTU], "1")
        self.assertEqual(self.live["net.core.rmem_max"], "16777216")
        self.assertEqual(self.live["net.ipv4.tcp_rmem"], "4096 262144 33554432")
        self.t.write.reset_mock()
        with patch.object(net, "atomic_write") as store:
            self.t.run("apply")
            store.assert_not_called()
        self.t.write.assert_not_called()
        self.t.run("rollback")
        self.assertEqual(self.initial, self.live)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_custom_values(self):
        self.live.update({net.CC: "bbrplus", net.MTU: "2", net.QDISC: "cake",
                          "net.core.rmem_max": "67108864",
                          "net.ipv4.tcp_wmem": "8192 32768 67108864"})
        snapshot = self.live.copy()
        self.t.run("apply")
        for key in (net.CC, net.QDISC, net.MTU, "net.core.rmem_max", "net.ipv4.tcp_wmem"):
            self.assertEqual(self.live[key], snapshot[key])
        self.t.load.assert_not_called()

    def test_module_probe_and_unsupported_keys(self):
        self.live[net.AVAILABLE] = "reno cubic"
        self.live.pop(net.QDISC)
        self.t.load.return_value = False
        self.t.run("apply")
        self.assertEqual(self.live[net.CC], "cubic")
        self.assertNotIn(net.CC, self.t.config.read_text())
        self.assertEqual(self.live[net.MTU], "1")
        self.t.load.side_effect = lambda _: self.live.update({net.AVAILABLE: "reno cubic bbr"})
        self.t.run("apply")
        self.assertEqual(self.live[net.CC], "bbr")

    def test_legacy_files(self):
        path = self.root / "99-zz-ladder-buffers.conf"
        text = "# previous net.core.rmem_max=212992\nnet.core.rmem_max = 16777216\n"
        path.write_text(text)
        self.t.run("apply")
        self.assertNotIn("net.core.rmem_max", self.t.config.read_text())
        self.assertEqual(self.live["net.core.rmem_max"], "16777216")
        self.t.run("rollback")
        self.assertEqual(path.read_text(), text)

    def test_failed_sysctl_restores_partial_apply(self):
        def fail(key, value):
            if key == net.MTU and value == "1":
                raise OSError("read only")
            self.live[key] = value
        self.t.write.side_effect = fail
        with self.assertRaises(OSError):
            self.t.run("apply")
        self.assertEqual(self.initial, self.live)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_persistence_preserves_old_backup(self):
        self.t.run("apply")
        snapshot = self.t.backup.read_bytes()
        self.live[net.MTU] = "0"
        self.live["net.core.wmem_max"] = "67108864"
        real = net.atomic_write

        def fail(path, text):
            if path == self.t.config:
                raise OSError("disk full")
            real(path, text)
        with patch.object(net, "atomic_write", side_effect=fail), self.assertRaises(OSError):
            self.t.run("apply")
        self.assertEqual(self.live[net.MTU], "0")
        self.assertEqual(self.t.backup.read_bytes(), snapshot)

    def test_refuses_external_edits(self):
        self.t.run("apply")
        self.live[net.CC] = "custom"
        with self.assertRaises(RuntimeError):
            self.t.run("rollback")
        self.t.config.write_text("local override\n")
        for mode in ("apply", "rollback"):
            with self.assertRaises(RuntimeError):
                self.t.run(mode)
        self.assertEqual(self.t.config.read_text(), "local override\n")

    def test_sysctl_readback(self):
        t = net.NetworkTuning(self.root)
        t.read = Mock(return_value="cubic")
        with patch.object(net.subprocess, "run") as cmd, self.assertRaises(RuntimeError):
            t.write(net.CC, "bbr")
        cmd.assert_called_once_with(["sysctl", "-q", "-w", net.CC + "=bbr"], check=True)
