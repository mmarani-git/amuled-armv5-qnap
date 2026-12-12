"""Exercise the local QPKG entry point without compiling or contacting a NAS."""

import fcntl
import hashlib
import os
from pathlib import Path
import pty
import select
import shutil
import subprocess
import tempfile
import termios
import time
import unittest


ROOT = Path(__file__).resolve().parents[2]


class LocalQpkgBuildTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        shutil.copy(ROOT / "build-qpkg.sh", self.source)
        self.deps = self.root / "prepared inputs"
        self.deps.mkdir()
        self.tools = self.root / "tools"
        self.tools.mkdir()
        files = {
            "nas-abi/libgcc_s.so.1": b"target-abi",
            "local-build-inputs/buildhost-image-id": b"image-id\n",
            "local-build-inputs/buildhost.oci.tar": b"image",
            "local-build-inputs/inputs.links": b"",
            "libstdcxx-threaded-v3/stage/usr/lib/libstdc++.so.6": b"stdlib",
            "libatomic-arm-build-v2/.libs/libatomic.so.1": b"atomic",
            "private-bundle-0.4.1/certs/ca-certificates.crt": b"cert",
        }
        for name, contents in files.items():
            path = self.deps / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
            if name.startswith(("libstdcxx-", "libatomic-")):
                path.chmod(0o755)
        manifest = self.deps / "local-build-inputs/inputs.sha256"
        manifest.write_text("".join(
            f"{hashlib.sha256(contents).hexdigest()}  {name}\n"
            for name, contents in files.items()
        ))
        self._executable(self.tools / "git", """\
case "$*" in
    *"rev-parse --short=12 HEAD"*) echo 123456789abc ;;
    *"rev-parse HEAD"*) echo 123456789abcdef ;;
    *"status"*) : ;;
    *"diff"*) : ;;
    *) exit 1 ;;
esac
""")
        self._executable(self.tools / "podman", """\
case "$*" in
    "image exists "*) exit 0 ;;
    "image inspect "*) echo image-id ;;
    *) exit 1 ;;
esac
""")
        self._executable(self.tools / "ssh", """\
[ "$SSH_ASKPASS_REQUIRE" = force ] || exit 1
[ "$(stat -c %a "$SSH_ASKPASS")" = 700 ] || exit 1
[ "$(stat -c %a "$(dirname "$SSH_ASKPASS")")" = 700 ] || exit 1
[ "$("$SSH_ASKPASS")" = "$TEST_PASSWORD" ] || exit 1
[ "${TEST_SSH_FAIL:-0}" = 0 ] || exit 1
printf '%s' "${TEST_ABI:-target-abi}"
""")
        self._executable(self.source / "packaging/ts212/build-amuled.sh", """\
[ "${TEST_BUILD_FAIL:-0}" = 0 ] || exit 1
mkdir -p "$2/src"
printf 'new-daemon' > "$2/src/amuled"
chmod 755 "$2/src/amuled"
""")
        self._executable(self.source / "packaging/ts212/qpkg/build.sh", """\
mkdir "$4"
cp "$3/bin/amuled" "$4/result.qpkg"
""")
        (self.source / "packaging/ts212/qpkg/qpkg.cfg").write_text('QPKG_VER="0.4.1"\n')
        self.env = dict(os.environ, PATH=f"{self.tools}:{os.environ['PATH']}",
                        TS212_DEPENDENCY_ROOT=str(self.deps), NAS_USERNAME="admin",
                        NAS_IP="192.0.2.1", NAS_PASSWORD="not-logged",
                        TEST_PASSWORD="not-logged")

    def _executable(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nset -eu\n" + body)
        path.chmod(0o755)

    def run_script(self, **updates):
        env = self.env.copy()
        env.update(updates)
        return subprocess.run(["bash", str(self.source / "build-qpkg.sh")],
                              env=env, text=True, capture_output=True, timeout=30)

    def test_build_uses_new_daemon_and_does_not_overwrite_prior_output(self):
        for _ in range(2):
            result = self.run_script()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(self.env["NAS_PASSWORD"], result.stdout + result.stderr)
        outputs = list(self.deps.glob("local-qpkg-*"))
        self.assertEqual(len(outputs), 2)
        for output in outputs:
            packages = list((output / "qpkg").glob("*.qpkg"))
            self.assertEqual(len(packages), 1)
            self.assertEqual(packages[0].read_bytes(), b"new-daemon")
            self.assertIn("local_123456789abc_clean", packages[0].name)
            self.assertIn("not a release", (output / "build-manifest.txt").read_text())

    def test_changed_input_or_nas_library_stops_before_build(self):
        result = self.run_script(TEST_ABI="wrong")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("differs", result.stderr)
        self.assertFalse(list(self.deps.glob("local-qpkg-*")))
        (self.deps / "nas-abi/libgcc_s.so.1").write_bytes(b"modified")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum", result.stderr.lower())
        self.assertFalse(list(self.deps.glob("local-qpkg-*")))

    def test_bundle_is_accessible_to_service_account(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        output, = self.deps.glob("local-qpkg-*")
        bundle = output / "private-bundle"
        for name in ("", "bin", "lib", "certs", "bin/amuled",
                     "lib/libstdc++.so.6", "lib/libatomic.so.1"):
            with self.subTest(path=name):
                self.assertEqual((bundle / name).stat().st_mode & 0o777, 0o755)
        self.assertEqual((bundle / "certs/ca-certificates.crt").stat().st_mode & 0o777,
                         0o644)
        self.assertEqual((output / "qpkg").stat().st_mode & 0o777, 0o755)

    def test_ssh_failure_does_not_build_or_expose_password(self):
        result = self.run_script(TEST_SSH_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(self.env["NAS_PASSWORD"], result.stdout + result.stderr)
        self.assertFalse(list(self.deps.glob("local-qpkg-*")))

    def test_build_failure_does_not_package(self):
        result = self.run_script(TEST_BUILD_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        outputs = list(self.deps.glob("local-qpkg-*"))
        self.assertEqual(len(outputs), 1)
        self.assertFalse((outputs[0] / "qpkg").exists())

    def test_missing_values_are_requested_on_a_terminal(self):
        env = self.env.copy()
        for name in ("NAS_USERNAME", "NAS_IP", "NAS_PASSWORD"):
            env.pop(name)
        master, slave = pty.openpty()

        def setup_terminal():
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

        process = subprocess.Popen(
            ["bash", str(self.source / "build-qpkg.sh")], env=env,
            stdin=slave, stdout=slave, stderr=slave, preexec_fn=setup_terminal,
        )
        os.close(slave)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.addCleanup(os.close, master)
        output = b""
        prompts = [(b"NAS username:", b"admin\n"),
                   (b"NAS address:", b"192.0.2.1\n"),
                   (b"NAS password:", b"not-logged\n")]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            readable, _, _ = select.select([master], [], [], 0.2)
            if readable:
                try:
                    chunk = os.read(master, 8192)
                except OSError:
                    break
                output += chunk
                if prompts and prompts[0][0] in output:
                    os.write(master, prompts.pop(0)[1])
            if process.poll() is not None and not readable:
                break
        self.assertEqual(process.wait(timeout=3), 0, output.decode(errors="replace"))
        self.assertFalse(prompts)
        self.assertNotIn(b"not-logged", output)


if __name__ == "__main__":
    unittest.main()
