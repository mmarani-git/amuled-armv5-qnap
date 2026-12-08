"""Exercise the TS-212 build wrapper without compiling or accessing the NAS."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "packaging/ts212/build-amuled.sh"
FILES = (
    "qnap-sdk-extract/opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc/usr/include/stdio.h",
    "libstdcxx-threaded-v3/stage/usr/lib/libstdc++.so.6",
    "wx-arm-build-v4/stage/target/wx/lib/wx/config/arm-linux-gnueabi-base-unicode-static-3.2",
    "cryptopp-target/lib/libcrypto++.a",
    "zlib-arm-build/libz.a",
    "zlib-source/zlib-1.4/zlib.h",
    "nas-abi/libgcc_s.so.1",
    "libatomic-arm-build-v2/.libs/libatomic.so.1",
    "curl-source/curl-8.23.0/include/curl/curl.h",
    "curl-arm-build-v2/lib/libcurl.a",
    "boost-target-headers/cmake/BoostConfig.cmake",
    "maxminddb-arm-build/stage/target/maxminddb/lib/libmaxminddb.a",
)


class Ts212BuildTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.deps = self.root / "target dependencies"
        self.output = self.root / "build output"
        self.log = self.root / "podman-args"
        for name in FILES:
            path = self.deps / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        for name in ("openssl-arm-build-v2/stage/target", "pcre2-arm-build"):
            (self.deps / name).mkdir(parents=True)
        wx_config = self.deps / "wx-arm-build-v4/stage/target/wx/bin/wx-config"
        wx_config.parent.mkdir()
        wx_config.symlink_to("/target/wx/lib/wx/config/arm-linux-gnueabi-base-unicode-static-3.2")
        tools = self.root / "bin"
        tools.mkdir()
        podman = tools / "podman"
        podman.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$TEST_PODMAN_ARGS"\n')
        podman.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}",
                        TEST_PODMAN_ARGS=str(self.log))

    def run_build(self, deps=None):
        return subprocess.run(
            ["sh", str(SCRIPT), str(deps or self.deps), str(self.output)],
            text=True, capture_output=True, env=self.env,
        )

    def test_missing_dependency_fails_before_creating_output(self):
        (self.deps / FILES[0]).unlink()
        result = self.run_build()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing target dependency", result.stderr)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.log.exists())

    def test_nonempty_output_is_not_modified(self):
        self.output.mkdir()
        existing = self.output / "existing"
        existing.write_text("keep")
        result = self.run_build()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("new or empty build directory", result.stderr)
        self.assertEqual(existing.read_text(), "keep")
        self.assertFalse(self.log.exists())

    def test_incremental_build_and_different_inputs(self):
        result = self.run_build()
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.log.read_text().splitlines()
        self.assertIn(f"{self.deps}/maxminddb-arm-build/stage/target/maxminddb:/maxminddb:ro", args)
        self.assertIn(f"{self.output}:/build:rw", args)
        self.assertIn("--network=none", args)
        self.assertEqual(self.run_build().returncode, 0)
        (self.output / ".ts212-build-inputs").write_text("different inputs\n")
        self.assertNotEqual(self.run_build().returncode, 0)


if __name__ == "__main__":
    unittest.main()
