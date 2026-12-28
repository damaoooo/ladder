"""Host network tuning shared by the installer and updater (Linux, stdlib only)."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

MIB = 1024 * 1024
CC = "net.ipv4.tcp_congestion_control"
AVAILABLE = "net.ipv4.tcp_available_congestion_control"
QDISC = "net.core.default_qdisc"
MTU = "net.ipv4.tcp_mtu_probing"
SOCKET_LIMITS = ("net.core.rmem_max", "net.core.wmem_max")
TCP_LIMITS = ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem")
KEYS = (CC, QDISC, MTU) + SOCKET_LIMITS + TCP_LIMITS
HEADER = "# Managed by ladder/network_tuning.py\n"


def normalized(text):
    return " ".join(text.split())


def atomic_write(path, text):
    if text is None:
        if path.exists():
            path.unlink()
        return
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    try:
        os.chmod(tmp.name, 0o644 if path.suffix == ".conf" else 0o600)
        os.replace(tmp.name, path)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def contents(path):
    if path.is_symlink():
        raise RuntimeError("Refusing symlink: {}".format(path))
    return path.read_text() if path.exists() else None


class NetworkTuning:
    def __init__(self, directory=Path("/etc/sysctl.d")):
        self.config = directory / "99-zz-ladder-network.conf"
        self.backup = directory / ".ladder-network-backup.json"

    def read(self, key):
        path = Path("/proc/sys").joinpath(*key.split("."))
        try:
            return normalized(path.read_text())
        except FileNotFoundError:
            return None

    def write(self, key, value):
        subprocess.run(["sysctl", "-q", "-w", key + "=" + value], check=True)
        if self.read(key) != value:
            raise RuntimeError("Readback failed: " + key)

    def load(self, module):
        try:
            return subprocess.run(["modprobe", module], timeout=10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def targets(self, current, apply):
        result = {}
        for key, value in current.items():
            if value is None:
                print("[SKIP] unavailable:", key)
                continue
            if key == CC:
                if value not in ("cubic", "reno", "bbr"):
                    print("[KEEP] congestion control:", value)
                    continue
                if value != "bbr" and "bbr" not in (self.read(AVAILABLE) or "").split():
                    if not apply:
                        print("[PROBE] would try modprobe tcp_bbr")
                    else:
                        self.load("tcp_bbr")
                        if "bbr" not in (self.read(AVAILABLE) or "").split():
                            print("[SKIP] BBR unavailable")
                            continue
                result[key] = "bbr"
            elif key == QDISC:
                if value not in ("fq", "fq_codel", "pfifo_fast"):
                    print("[KEEP] default qdisc:", value)
                    continue
                if value != "fq" and not Path("/sys/module/sch_fq").exists():
                    if not apply:
                        print("[PROBE] would try modprobe sch_fq")
                    elif not self.load("sch_fq"):
                        print("[SKIP] could not confirm fq support")
                        continue
                result[key] = "fq"
            elif key == MTU:
                result[key] = str(max(1, int(value)))
            elif key in SOCKET_LIMITS:
                result[key] = str(max(16 * MIB, int(value)))
            elif key in TCP_LIMITS:
                minimum, default, maximum = value.split()
                result[key] = "{} {} {}".format(minimum, default, max(32 * MIB, int(maximum)))
        return result

    def legacy(self):
        # Earlier per-host tuning stays in place and remains independently reversible.
        values = {}
        for name in ("bbr", "buffers"):
            path = self.config.with_name("99-zz-ladder-" + name + ".conf")
            if path.is_file():
                for line in path.read_text().splitlines():
                    key, sep, value = line.partition("#")[0].partition("=")
                    if sep and key.strip() in KEYS:
                        values[key.strip()] = normalized(value)
        return values

    def transaction(self, changes, config, backup):
        previous = contents(self.config), contents(self.backup)
        touched = []
        files = []
        try:
            # Save recovery information before applying any live changes.
            if backup is not None:
                atomic_write(self.backup, backup)
                files.append((self.backup, previous[1]))
            for key, (old, new) in changes.items():
                touched.append((key, old))
                self.write(key, new)
            if previous[0] != config:
                atomic_write(self.config, config)
                files.append((self.config, previous[0]))
            if backup is None:
                atomic_write(self.backup, None)
        except BaseException:
            errors = []
            for key, old in reversed(touched):
                try:
                    if self.read(key) != old:
                        self.write(key, old)
                except Exception as exc:
                    errors.append(str(exc))
            for path, original in reversed(files):
                if errors and path == self.backup:
                    continue
                try:
                    atomic_write(path, original)
                except OSError as exc:
                    errors.append(str(exc))
            if errors:
                print("[ERROR] incomplete recovery:", errors, file=sys.stderr)
            raise

    def rollback(self):
        data = contents(self.backup)
        if not data:
            print("[OK] no change to roll back")
            return
        record = json.loads(data)
        if contents(self.config) != record["after"]:
            raise RuntimeError("Config changed since apply; inspect before rollback")
        reverse = {}
        for key, (old, new) in record["changes"].items():
            if key not in KEYS or self.read(key) not in (old, new):
                raise RuntimeError("Unexpected live value: " + key)
            if self.read(key) != old:
                reverse[key] = (new, old)
        self.transaction(reverse, record["before"], None)
        print("[OK] last change rolled back")

    def run(self, action):
        if action == "rollback":
            return self.rollback()
        current = {k: self.read(k) for k in KEYS}
        if action == "check":
            for key, value in current.items():
                print(key, "=", value if value is not None else "unavailable")
            print(AVAILABLE, "=", self.read(AVAILABLE))
            return
        before = contents(self.config)
        if before is not None and not before.startswith(HEADER):
            raise RuntimeError("Unmanaged file: {}".format(self.config))
        if (action == "apply" and self.backup.exists()
                and json.loads(contents(self.backup))["after"] != before):
            raise RuntimeError("Managed file changed outside ladder; inspect before applying")
        legacy = self.legacy()
        target = self.targets(current, action == "apply")
        lines = []
        changes = {}
        for key, new in target.items():
            old = current[key]
            if old != new:
                changes[key] = (old, new)
                print("[SET]", key, old, "->", new)
            if legacy.get(key) != new:
                lines.append("{} = {}\n".format(key, new))
        after = HEADER + "".join(lines) if lines else None
        if before == after and not changes:
            print("[OK] already configured")
            return
        if before != after:
            print("[FILE]", self.config)
            print(after or "(remove managed file)", end="\n")
        if action == "dry-run":
            return
        record = dict(before=before, after=after, changes=changes)
        self.transaction(changes, after, json.dumps(record, indent=2) + "\n")
        print("[OK] verified live settings and saved configuration")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    for action in ("check", "dry-run", "apply", "rollback"):
        modes.add_argument("--" + action, dest="action", action="store_const", const=action)
    action = parser.parse_args().action
    if not sys.platform.startswith("linux"):
        parser.error("Linux required")
    try:
        tuning = NetworkTuning()
        if action in ("apply", "rollback"):
            import fcntl
            if os.geteuid() != 0:
                parser.error("root required")
            with open("/run/ladder-network.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                tuning.run(action)
        else:
            tuning.run(action)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print("[ERROR]", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
