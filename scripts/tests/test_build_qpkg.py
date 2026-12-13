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
        (self.source / "packaging/ts212/qpkg/qpkg.cfg").write_text(
            'QPKG_VER="0.4.1"\nQPKG_TIMEOUT="630,330"\n')
        (self.source / "packaging/ts212/qpkg/amuled-ts212.sh").write_bytes(
            (ROOT / "packaging/ts212/qpkg/amuled-ts212.sh").read_bytes())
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
            manifest = (output / "build-manifest.txt").read_text()
            self.assertIn("/mnt/HDA_ROOT/.config/aMuleTS212/storage-root", manifest)
            self.assertIn("/mnt/HDA_ROOT/.config/aMuleTS212-runtime", manifest)
            self.assertIn("service 300s; QPKG start/stop 630s/330s", manifest)
            self.assertNotIn("/share/DatiCondivisi/lightMule", manifest)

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

    def test_qpkg_stages_storage_helpers_and_shutdown_metadata(self):
        source = (ROOT / "packaging/ts212/qpkg/build.sh").read_text()
        for staged in ("qpkg.cfg", "amuled-ts212.sh", "setup-state.py",
                       "storage.py", "migrate-storage.py"):
            self.assertIn(staged, source)
        self.assertIn('QPKG_TIMEOUT="630,330"', (ROOT / "packaging/ts212/qpkg/qpkg.cfg").read_text())
        self.assertNotIn("storage-root", source)

    def test_build_entry_packages_revised_helpers_without_a_host_pointer(self):
        project = self.root / "project"
        qpkg = project / "packaging/ts212/qpkg"
        qpkg.mkdir(parents=True)
        for name in ("build.sh", "qpkg.cfg", "package_routines", "amuled-ts212.sh",
                     "setup-state.py", "storage.py", "migrate-storage.py", "check-ec.py",
                     "run-as-amuled.c"):
            shutil.copy(ROOT / "packaging/ts212/qpkg" / name, qpkg / name)
        (qpkg / "patch-qdk.py").write_text("")
        for name in ("LICENSE.md", "org.amule.aMule.png", "docs/THIRDPARTY.md",
                     "src/webapi/static/js/vendor/htm.LICENSE"):
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")

        qdk = self.root / "qdk/host/usr/share/QDK"
        (qdk / "bin").mkdir(parents=True)
        (qdk / "scripts").mkdir()
        (qdk / "scripts/qinstall.sh").write_text("")
        qbuild = qdk / "bin/qbuild"
        qbuild.write_text("""#!/bin/sh
set -eu
project=
output=
while [ "$#" -gt 0 ]; do
    case "$1" in
        --root) project=$2; shift 2 ;;
        --build-dir) output=$2; shift 2 ;;
        *) shift ;;
    esac
done
for file in amuled-ts212.sh setup-state.py storage.py migrate-storage.py; do
    cmp "$project/shared/$file" "$EXPECTED_QPKG/$file"
done
cmp "$project/qpkg.cfg" "$EXPECTED_QPKG/qpkg.cfg"
grep -q 'QPKG_TIMEOUT="630,330"' "$project/qpkg.cfg"
[ ! -e "$project/shared/storage-root" ]
mkdir -p "$output"
cp "$project/shared/storage.py" "$output/staged-storage.py"
: > "$output/staged.qpkg"
""")
        qbuild.chmod(0o755)
        encrypt = qdk.parents[1] / "bin/qpkg_encrypt"
        encrypt.parent.mkdir(parents=True)
        encrypt.write_text("#!/bin/sh\nexit 0\n")
        encrypt.chmod(0o755)
        sysroot = self.root / "sysroot/usr/include"
        sysroot.mkdir(parents=True)
        (sysroot / "stdio.h").write_text("")
        bundle = self.root / "bundle"
        for name in ("bin/amuled", "lib/libstdc++.so.6", "lib/libatomic.so.1",
                     "certs/ca-certificates.crt"):
            path = bundle / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
        sums = ["{}  {}\n".format(
            hashlib.sha256((bundle / name).read_bytes()).hexdigest(), name)
            for name in ("bin/amuled", "lib/libstdc++.so.6", "lib/libatomic.so.1",
                         "certs/ca-certificates.crt")]
        (bundle / "SHA256SUMS").write_text("".join(sums))
        tools = self.root / "staging-tools"
        tools.mkdir()
        self._executable(tools / "podman", "exit 0\n")
        output = self.root / "output"
        env = dict(os.environ, PATH=str(tools) + ":" + os.environ["PATH"],
                   EXPECTED_QPKG=str(ROOT / "packaging/ts212/qpkg"))
        result = subprocess.run(
            ["sh", str(qpkg / "build.sh"), str(qdk), str(self.root / "sysroot"),
             str(bundle), str(output)], env=env, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((output / "staged-storage.py").read_bytes(),
                         (ROOT / "packaging/ts212/qpkg/storage.py").read_bytes())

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
