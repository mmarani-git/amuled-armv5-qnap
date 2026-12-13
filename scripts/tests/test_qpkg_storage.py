"""Focused tests for the TS-212 storage migration, without a NAS."""

import hashlib
import importlib.util
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
QPKG = ROOT / "packaging/ts212/qpkg"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


storage = load("storage", QPKG / "storage.py")
real_validate, real_acl = storage.validate, storage.acl
real_mounted_volume = storage.mounted_volume
migration = load("migrate_storage", QPKG / "migrate-storage.py")
real_require_stopped = migration.require_stopped
setup = load("setup_state", QPKG / "setup-state.py")


class StorageMigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.uid, self.gid = os.getuid(), os.getgid()
        self.account = SimpleNamespace(pw_uid=self.uid, pw_gid=self.gid)
        self.volume = self.root / "volume"
        self.runtime = self.root / "runtime"
        self.old = self.volume / ".amuled-ts212-data"
        self.packages = self.root / "packages"
        self.share = self.volume / "DatiCondivisi"
        self.state = self.root / "state"
        self.archives = self.root / "archives"
        for path in (self.runtime / "config", self.runtime / "home", self.old / "Temp",
                     self.old / "Incoming", self.old / migration.LOCAL_BACKUPS[0],
                     self.old / migration.LOCAL_BACKUPS[1],
                     self.volume / migration.PRE_BACKUP, self.share, self.state, self.archives):
            path.mkdir(mode=0o700, parents=True)
        self.unrelated = self.share / "unrelated-valuable-data"
        self.unrelated.mkdir(mode=0o751)
        self.sentinel = self.unrelated / "sentinel"
        self.sentinel.write_bytes(b"untouched valuable data\x00")
        self.sentinel.chmod(0o640)
        self.unrelated_state = (self.unrelated.stat().st_mode, self.unrelated.stat().st_ino,
                                self.sentinel.stat().st_mode, self.sentinel.stat().st_ino,
                                self.sentinel.read_bytes())
        self.addCleanup(self.assert_unrelated)
        (self.state / "identity").write_text(f"{self.uid} {self.gid}\n")
        (self.state / "identity").chmod(0o600)
        (self.state / "data-path").write_bytes(b"/share/Download\n")
        (self.state / "data-path").chmod(0o600)
        (self.state / "ec-password").write_bytes(b"secret\n")
        (self.state / "ec-password").chmod(0o600)
        (self.state / "config-snapshot.tar").write_bytes(b"control snapshot")
        (self.state / "config-snapshot.tar").chmod(0o600)
        for package in migration.FAILED:
            path = self.packages / package
            path.mkdir(mode=0o700, parents=True)
            (path / "evidence").write_bytes(package.encode())
        for name in migration.LOCAL_BACKUPS:
            (self.old / name / "old").write_bytes(name.encode())
        (self.volume / migration.PRE_BACKUP / "pre").write_bytes(b"pre")
        self.met = b"known met contents\x00"
        (self.runtime / "config/known.met").write_bytes(self.met)
        (self.runtime / "config/known2_64.met").write_bytes(b"other met")
        (self.runtime / "config/known.met.pre-kadfix-1700").write_bytes(b"snapshot")
        conf = (b"[eMule]\nTempDir=/share/Download/tmp\n"
                b"IncomingDir=/share/Download/Incoming\nOSDirectory=" +
                str(self.runtime / "config").encode() +
                b"/\n[ExternalConnect]\nECAddress=127.0.0.1\n")
        (self.runtime / "config/amule.conf").write_bytes(conf)
        (self.runtime / "config/shareddir.dat").write_bytes(
            (str(self.old / "Incoming") + "/sub\n/share/Download/Incoming\n").encode())
        hashes = []
        for name, content in zip(migration.ARCHIVES, (b"final archive", b"pre-stop archive")):
            (self.archives / name).write_bytes(content)
            hashes.append(hashlib.sha256(content).hexdigest())
        self.args = SimpleNamespace(config_source=None,
                                    archive_dir=str(self.share / "lightMule" /
                                                    "backups/nas-uninstall-20261213-0003"),
                                    final_sha256=hashes[0], pre_stop_sha256=hashes[1],
                                    verify_only=False, prepare=False)
        self.patches = []
        for obj, attr, value in ((migration, "RUNTIME", str(self.runtime)),
                                 (migration, "OLD_DATA", str(self.old)),
                                 (migration, "VOLUME", str(self.volume)),
                                 (migration, "DATA", str(self.share / "lightMule")),
                                 (migration, "PACKAGE_DIR", str(self.packages)),
                                 (storage, "STATE", str(self.state)),
                                 (storage, "acl", lambda path: None),
                                 (storage, "mounted_volume", lambda path: os.path.realpath(path)),
                                 (storage, "open_parent", lambda path: os.dup(self.share_fd)),
                                 (storage, "open_data_at",
                                  lambda path: os.open(str(path), storage.DIR_FLAGS)),
                                 (storage, "validate", lambda: None),
                                 (migration, "require_stopped", lambda: None)):
            self.patches.append(mock.patch.object(obj, attr, value))
        directory, read_private = storage.directory, storage.read_private
        source_dir, source_file = migration.source_dir, migration.source_file
        make_dir, copy_file = migration.make_dir, migration.copy_file
        fchown = os.fchown
        map_id = lambda value, actual: actual if value == 0 else value
        self.patches.extend([
            mock.patch.object(os, "fchown",
                              lambda fd, uid, gid: fchown(fd, map_id(uid, self.uid),
                                                         map_id(gid, self.gid))),
            mock.patch.object(storage, "directory",
                              lambda path, uid, mode, gid=None:
                              directory(path, map_id(uid, self.uid), mode,
                                        map_id(gid, self.gid) if gid is not None else None)),
            mock.patch.object(storage, "read_private",
                              lambda path, uid: read_private(path, map_id(uid, self.uid))),
            mock.patch.object(migration, "source_dir",
                              lambda path, owners: source_dir(
                                  path, tuple(map_id(uid, self.uid) for uid in owners))),
            mock.patch.object(migration, "source_file",
                              lambda parent, name, owners: source_file(
                                  parent, name, tuple(map_id(uid, self.uid) for uid in owners))),
            mock.patch.object(migration, "make_dir",
                              lambda parent, name, uid, gid, verify=False:
                              make_dir(parent, name, map_id(uid, self.uid),
                                       map_id(gid, self.gid), verify)),
            mock.patch.object(migration, "copy_file",
                              lambda source, dest, name, owners, uid, gid, *args, **kw:
                              copy_file(source, dest, name, owners, map_id(uid, self.uid),
                                        map_id(gid, self.gid), *args, **kw)),
        ])
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.state_fd = os.open(self.state, storage.DIR_FLAGS)
        self.share_fd = os.open(self.share, storage.DIR_FLAGS)
        self.addCleanup(os.close, self.state_fd)
        self.addCleanup(os.close, self.share_fd)

    def assert_unrelated(self):
        self.assertEqual((self.unrelated.stat().st_mode, self.unrelated.stat().st_ino,
                          self.sentinel.stat().st_mode, self.sentinel.stat().st_ino,
                          self.sentinel.read_bytes()), self.unrelated_state)

    def migrate(self):
        migration.migrate(self.args, self.account, (0, self.uid), self.state_fd,
                          self.share_fd, "test.lock")

    def prepare(self):
        self.args.prepare = True
        try:
            self.migrate()
        finally:
            self.args.prepare = False
        dest = self.share / "lightMule/backups/nas-uninstall-20261213-0003"
        for name in migration.ARCHIVES:
            (dest / name).write_bytes((self.archives / name).read_bytes())
            (dest / name).chmod(0o600)

    def test_retains_and_verifies_distinct_backups_and_external_paths(self):
        self.prepare()
        self.migrate()
        data = self.share / "lightMule"
        config = data / "config"
        self.assertEqual((config / "known.met").read_bytes(), self.met)
        contents = (config / "amule.conf").read_bytes()
        self.assertIn(b"TempDir=/share/Download/tmp\n", contents)
        self.assertIn(b"IncomingDir=/share/Download/Incoming\n", contents)
        data_bytes = str(data).encode()
        self.assertIn(b"OSDirectory=" + data_bytes + b"/config/\n", contents)
        self.assertIn(data_bytes + b"/Incoming/sub",
                      (config / "shareddir.dat").read_bytes())
        backups = data / "backups"
        expected = migration.FAILED + tuple(name[1:] for name in migration.LOCAL_BACKUPS)
        expected += (migration.PRE_BACKUP[1:],)
        for name in expected:
            self.assertTrue((backups / name).is_dir())
        self.assertEqual((backups / "legacy-config-snapshots/config/known.met.pre-kadfix-1700")
                         .read_bytes(), b"snapshot")
        self.assertEqual((backups / "legacy-config-snapshots/control-state/config-snapshot.tar")
                         .read_bytes(), b"control snapshot")
        for name in migration.ARCHIVES:
            self.assertEqual((backups / "nas-uninstall-20261213-0003" / name).read_bytes(),
                             (self.archives / name).read_bytes())
        self.assertEqual((self.runtime / "config/known.met").read_bytes(), self.met)
        self.assertEqual((backups / "migration-originals/data-path").read_bytes(),
                         b"/share/Download\n")
        self.assertTrue((self.state / "storage-migration-complete").exists())
        self.assertEqual((self.state / "storage-root").read_bytes(),
                         (str(data).encode() + b"\n"))
        self.args.verify_only = True
        self.migrate()
        (backups / migration.FAILED[0] / "evidence").write_bytes(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "differs"):
            self.migrate()

    def test_interrupted_copy_is_resumable(self):
        self.prepare()
        real = migration.copy_file
        failed = [False]

        def interrupted(source, dest, name, *args, **kwargs):
            if name == "known2_64.met" and not failed[0]:
                failed[0] = True
                raise OSError("simulated transfer failure")
            return real(source, dest, name, *args, **kwargs)

        with mock.patch.object(migration, "copy_file", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "simulated"):
                self.migrate()
        self.assertTrue((self.state / "storage-migration-incomplete").exists())
        self.assertTrue((self.runtime / "config/known2_64.met").exists())
        self.migrate()
        self.assertFalse((self.state / "storage-migration-incomplete").exists())

    def test_interrupted_partial_file_is_resumable(self):
        self.prepare()
        real_copy, real_write = migration.copy_file, os.write
        interrupted = [False]

        def copy_with_failure(source, dest, name, *args, **kwargs):
            if name == "known2_64.met" and not interrupted[0]:
                interrupted[0] = True

                def partial_write(fd, data):
                    real_write(fd, data[:1])
                    raise OSError("interrupted write")

                with mock.patch.object(os, "write", side_effect=partial_write):
                    return real_copy(source, dest, name, *args, **kwargs)
            return real_copy(source, dest, name, *args, **kwargs)

        with mock.patch.object(migration, "copy_file", side_effect=copy_with_failure):
            with self.assertRaisesRegex(OSError, "interrupted write"):
                self.migrate()
        self.migrate()
        self.assertEqual((self.share / "lightMule/config/known2_64.met").read_bytes(),
                         b"other met")

    def test_conflicts_symlinks_and_wrong_archive_fail_closed(self):
        (self.old / "config").mkdir()
        with self.assertRaisesRegex(RuntimeError, "Both configurations"):
            self.prepare()
        (self.old / "config").rmdir()
        self.prepare()
        copied_archive = self.share / "lightMule/backups/nas-uninstall-20261213-0003/final-config.tar"
        copied_archive.write_bytes(b"corrupted")
        with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
            self.migrate()
        copied_archive.write_bytes(b"final archive")
        (self.runtime / "config/link").symlink_to("/etc/passwd")
        with self.assertRaisesRegex(RuntimeError, "Unsupported source entry"):
            self.migrate()
        self.assertFalse((self.state / "storage-migration-complete").exists())

    def test_existing_unmanaged_target_is_not_modified(self):
        target = self.share / "lightMule"
        target.mkdir()
        (target / "unmanaged").write_bytes(b"do not replace")
        with self.assertRaisesRegex(RuntimeError, "no matching migration marker"):
            self.prepare()
        self.assertEqual((target / "unmanaged").read_bytes(), b"do not replace")

    def test_substituted_target_inode_is_rejected(self):
        self.prepare()
        target = self.share / "lightMule"
        target.rename(self.share / "original-lightMule")
        target.mkdir(mode=0o711)
        with self.assertRaisesRegex(RuntimeError, "identity does not match"):
            self.migrate()
        self.assertFalse(any(target.iterdir()))
        self.assertTrue((self.share / "original-lightMule/backups").is_dir())

    def test_unmanaged_entry_in_prepared_target_is_not_modified(self):
        self.prepare()
        unmanaged = self.share / "lightMule/unmanaged"
        unmanaged.write_bytes(b"untouched")
        with self.assertRaisesRegex(RuntimeError, "Unexpected entries"):
            self.migrate()
        self.assertEqual(unmanaged.read_bytes(), b"untouched")

    def test_missing_known_backup_blocks_migration(self):
        self.prepare()
        missing = self.old / migration.LOCAL_BACKUPS[0]
        (missing / "old").unlink()
        missing.rmdir()
        with self.assertRaisesRegex(RuntimeError, "Required historical backup is missing"):
            self.migrate()
        self.assertFalse((self.state / "storage-migration-complete").exists())

    def test_duplicate_path_settings_are_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "Duplicate"):
            migration.translate_config(b"[eMule]\nTempDir=/one\nTempDir=/two\n")
        utf16 = b"\xff\xfe" + (str(self.old / "Temp") + "\n").encode("utf-16le")
        result = migration.translate_list(utf16)[2:].decode("utf-16le")
        self.assertEqual(result, str(self.share / "lightMule" / "Temp") + "\n")
        bom = b"\xef\xbb\xbf" + str(self.old / "Temp").encode() + b"\n"
        self.assertEqual(migration.translate_list(bom),
                         b"\xef\xbb\xbf" +
                         str(self.share / "lightMule" / "Temp").encode() + b"\n")
        with self.assertRaisesRegex(RuntimeError, "Unrecognized legacy path"):
            migration.translate_config(b"[other]\nPath=" + str(self.old).encode() + b"/other\n")
        with self.assertRaisesRegex(RuntimeError, "Unrecognized legacy path"):
            migration.translate_list(b'"' + str(self.old).encode() + b'/Temp"\n')

    def test_startup_rejects_symlink_and_incomplete_migration(self):
        self.prepare()
        self.migrate()
        with mock.patch.object(storage.pwd, "getpwnam", return_value=self.account), \
                mock.patch.object(storage.os, "geteuid", return_value=0):
            real_validate()
            data = self.share / "lightMule"
            (data / "config").rename(data / "saved-config")
            (data / "config").symlink_to(data / "saved-config")
            with self.assertRaises((OSError, RuntimeError)):
                real_validate()
            (data / "config").unlink()
            (data / "saved-config").rename(data / "config")
            (self.state / "storage-migration-incomplete").write_bytes(b"incomplete")
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                real_validate()

    def test_unavailable_mount_and_extended_acl_fail_closed(self):
        with mock.patch.object(storage, "open", mock.mock_open(read_data=""), create=True):
            with self.assertRaisesRegex(RuntimeError, "writable mounted"):
                real_mounted_volume(str(self.root))
        with mock.patch.object(storage.os.path, "isfile", return_value=True), \
                mock.patch.object(storage.subprocess, "check_output",
                                  return_value=b"user::rwx\nuser:other:rwx\n"
                                               b"group::---\nother::---\n"):
            with self.assertRaisesRegex(RuntimeError, "Extended"):
                real_acl(str(self.state))
        with mock.patch.object(storage.os.path, "isfile", return_value=True), \
                mock.patch.object(storage.subprocess, "check_output", return_value=b""):
            with self.assertRaisesRegex(RuntimeError, "Incomplete"):
                real_acl(str(self.state))
        with mock.patch.object(storage.os.path, "isfile", return_value=True), \
                mock.patch.object(storage.subprocess, "check_output",
                                  return_value=b"user::rwx\ngroup::---\nother::---\n"):
            real_acl(str(self.state))
        with mock.patch.object(storage, "open", mock.mock_open(
                read_data="/dev/md0 /scoped/tree/sub ext4 rw 0 0\n"), create=True):
            with self.assertRaisesRegex(RuntimeError, "Unexpected mount"):
                storage.reject_mounts("/scoped/tree")

    def test_storage_root_pointer_alias_fallback_and_conflicts(self):
        data = self.root / "alternate" / "lightMule"
        data.mkdir(mode=0o700, parents=True)
        (self.state / "data-path").unlink()
        alias_parent = self.root / "share-alias"
        alias_parent.symlink_to(data.parent, target_is_directory=True)
        alias = alias_parent / data.name
        (self.state / "storage-root").write_text(str(alias) + "\n")
        (self.state / "storage-root").chmod(0o600)
        self.assertEqual(storage.resolve_root(self.state_fd), str(alias))
        (self.state / "storage-identity").write_text("1 2\n")
        (self.state / "storage-identity").chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "identity does not match"):
            storage.resolve_root(self.state_fd)
        (self.state / "storage-identity").unlink()

        (self.state / "storage-root").unlink()
        fallback = self.root / "system-fallback"
        (self.state / "data-path").write_text(str(fallback) + "\n")
        (self.state / "data-path").chmod(0o600)
        fallback.mkdir()
        root_fd = os.open(fallback, storage.DIR_FLAGS)
        try:
            identity = storage.data_identity(root_fd)
        finally:
            os.close(root_fd)
        (self.state / "storage-identity").write_bytes(identity)
        (self.state / "storage-identity").chmod(0o600)
        with mock.patch.object(storage, "FALLBACK", str(fallback)):
            self.assertEqual(storage.initialize_pointer(self.state_fd), str(fallback))
        self.assertEqual((self.state / "storage-root").read_bytes(),
                         str(fallback).encode() + b"\n")

        (self.state / "storage-root").unlink()
        (self.state / "data-path").write_text("/share/retained-elsewhere\n")
        with mock.patch.object(storage, "FALLBACK", str(fallback)):
            with self.assertRaisesRegex(RuntimeError, "conflicts with retained data path"):
                storage.initialize_pointer(self.state_fd)
        self.assertFalse((self.state / "storage-root").exists())

    def test_storage_root_rejects_malformed_unsafe_and_unmounted_pointers(self):
        (self.state / "data-path").unlink()
        for contents in (b"", b"relative\n", b"/one\n/two\n", b"/has\x01control\n"):
            (self.state / "storage-root").write_bytes(contents)
            (self.state / "storage-root").chmod(0o600)
            with self.subTest(contents=contents), self.assertRaises((RuntimeError, UnicodeError)):
                storage.resolve_root(self.state_fd)
        (self.state / "storage-root").write_text("/safe/path\n")
        (self.state / "storage-root").chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "Unsafe control file"):
            storage.resolve_root(self.state_fd)
        (self.state / "storage-root").unlink()
        (self.state / "pointer-target").write_text("/safe/path\n")
        (self.state / "storage-root").symlink_to(self.state / "pointer-target")
        with self.assertRaises(OSError):
            storage.resolve_root(self.state_fd)
        (self.state / "storage-root").unlink()
        (self.state / "storage-root").write_text("/unmounted/nonexistent/root\n")
        (self.state / "storage-root").chmod(0o600)
        with mock.patch.object(storage, "mounted_volume", side_effect=real_mounted_volume):
            with self.assertRaises((RuntimeError, OSError)):
                storage.resolve_root(self.state_fd)

    def test_startup_initializes_fresh_fallback_only_without_retained_markers(self):
        for name in ("ec-password", "data-path", "config-snapshot.tar"):
            (self.state / name).unlink()
        fallback = self.root / "startup-fresh"
        process = mock.Mock(returncode=0)
        with mock.patch.object(storage, "FALLBACK", str(fallback)), \
                mock.patch.object(setup.subprocess, "Popen", return_value=process):
            setup.initialize_startup_state(self.state_fd, self.account, allow_service_files=True)
        self.assertTrue((fallback / "config/amule.conf").is_file())
        self.assertFalse((fallback / "config/known.met").exists())
        self.assertEqual((self.state / "storage-root").read_bytes(),
                         str(fallback).encode() + b"\n")
        self.assertTrue((self.state / "ec-password").is_file())

    def test_startup_does_not_freshen_control_with_retained_credentials(self):
        (self.state / "data-path").unlink()
        (self.state / "config-snapshot.tar").unlink()
        credential = (self.state / "ec-password").read_bytes()
        fallback = self.root / "must-not-be-created"
        with mock.patch.object(storage, "FALLBACK", str(fallback)):
            with self.assertRaisesRegex(RuntimeError, "Retained credentials"):
                setup.initialize_startup_state(
                    self.state_fd, self.account, allow_service_files=True)
        self.assertFalse(fallback.exists())
        self.assertEqual((self.state / "ec-password").read_bytes(), credential)
        self.assertFalse((self.state / "storage-root").exists())

    def test_startup_reuses_retained_fallback_without_editing_config(self):
        fallback = self.root / "retained-fallback"
        for name in ("config", "home", "logs", "Temp", "Incoming", "backups"):
            (fallback / name).mkdir(mode=0o700, parents=True, exist_ok=True)
        fallback.chmod(0o711)
        config = fallback / "config/amule.conf"
        config.write_bytes(b"[ExternalConnect]\nECAddress=127.0.0.1\n")
        met = fallback / "config/known.met"
        met.write_bytes(b"retained hashes\x00")
        before = (config.read_bytes(), hashlib.sha256(config.read_bytes()).hexdigest(),
                  met.read_bytes(), hashlib.sha256(met.read_bytes()).hexdigest(),
                  (self.state / "ec-password").read_bytes())
        (self.state / "data-path").write_text(str(fallback) + "\n")
        (self.state / "data-path").chmod(0o600)
        root_fd = os.open(fallback, storage.DIR_FLAGS)
        try:
            identity = storage.data_identity(root_fd)
        finally:
            os.close(root_fd)
        (self.state / "storage-identity").write_bytes(identity)
        (self.state / "storage-identity").chmod(0o600)
        with mock.patch.object(storage, "FALLBACK", str(fallback)):
            setup.initialize_startup_state(self.state_fd, self.account, allow_service_files=True)
        self.assertEqual((self.state / "storage-root").read_bytes(),
                         str(fallback).encode() + b"\n")
        self.assertEqual((config.read_bytes(), hashlib.sha256(config.read_bytes()).hexdigest(),
                          met.read_bytes(), hashlib.sha256(met.read_bytes()).hexdigest(),
                          (self.state / "ec-password").read_bytes()), before)

    def test_startup_migrates_exact_legacy_fallback_without_touching_config(self):
        fallback = self.root / "legacy-fallback"
        fallback.mkdir(mode=0o700)
        (fallback / "config").mkdir(mode=0o700)
        (fallback / "home").mkdir(mode=0o700)
        config = fallback / "config/amule.conf"
        config.write_bytes(b"[eMule]\nTempDir=/share/Download/tmp\n"
                           b"IncomingDir=/share/Download/Incoming\n"
                           b"[ExternalConnect]\nECAddress=127.0.0.1\n")
        config.chmod(0o600)
        met = fallback / "config/known.met"
        met.write_bytes(b"legacy hashes\x00")
        before = (config.read_bytes(), hashlib.sha256(config.read_bytes()).hexdigest(),
                  met.read_bytes(), hashlib.sha256(met.read_bytes()).hexdigest(),
                  (self.state / "ec-password").read_bytes())
        (self.state / "data-path").unlink()
        (self.state / "storage-identity").unlink(missing_ok=True)
        with mock.patch.object(storage, "FALLBACK", str(fallback)):
            setup.initialize_startup_state(self.state_fd, self.account, allow_service_files=True)
        self.assertEqual((config.read_bytes(), hashlib.sha256(config.read_bytes()).hexdigest(),
                          met.read_bytes(), hashlib.sha256(met.read_bytes()).hexdigest(),
                          (self.state / "ec-password").read_bytes()), before)
        self.assertIn(b"ECAddress=127.0.0.1\n", config.read_bytes())
        self.assertEqual(stat.S_IMODE(fallback.stat().st_mode), 0o711)
        self.assertTrue((fallback / "logs").is_dir())
        self.assertTrue((fallback / "backups").is_dir())
        self.assertEqual((self.state / "storage-root").read_bytes(),
                         str(fallback).encode() + b"\n")
        self.assertTrue((self.state / "storage-identity").is_file())

    def test_startup_refuses_legacy_fallback_when_retained_marker_selects_raid(self):
        fallback = self.root / "unmatched-legacy-fallback"
        fallback.mkdir(mode=0o700)
        (fallback / "config").mkdir(mode=0o700)
        (fallback / "home").mkdir(mode=0o700)
        config = fallback / "config/amule.conf"
        config.write_bytes(b"retained config")
        before = config.read_bytes()
        (self.state / "data-path").write_text("/share/DatiCondivisi/lightMule\n")
        (self.state / "data-path").chmod(0o600)
        with mock.patch.object(storage, "FALLBACK", str(fallback)):
            with self.assertRaisesRegex(RuntimeError, "elsewhere"):
                setup.initialize_startup_state(
                    self.state_fd, self.account, allow_service_files=True)
        self.assertFalse((self.state / "storage-root").exists())
        self.assertEqual(stat.S_IMODE(fallback.stat().st_mode), 0o700)
        self.assertEqual(config.read_bytes(), before)

    def test_pointer_adoption_preserves_retained_files_and_hashes(self):
        data = self.root / "adopted" / "lightMule"
        data.mkdir(mode=0o711, parents=True)
        (data / "config").mkdir()
        config = data / "config/amule.conf"
        config.write_bytes(b"TempDir=/share/Download/tmp\nIncomingDir=/share/Download/Incoming\n")
        met = data / "config/known.met"
        met.write_bytes(b"valuable hashes\x00")
        before = (config.read_bytes(), hashlib.sha256(config.read_bytes()).hexdigest(),
                  met.read_bytes(), hashlib.sha256(met.read_bytes()).hexdigest())
        (self.state / "data-path").write_text(str(data) + "\n")
        (self.state / "data-path").chmod(0o600)
        root_fd = os.open(data, storage.DIR_FLAGS)
        try:
            identity = storage.data_identity(root_fd)
        finally:
            os.close(root_fd)
        (self.state / "storage-identity").write_bytes(identity)
        (self.state / "storage-identity").chmod(0o600)
        with mock.patch.object(storage.os, "geteuid", return_value=0):
            storage.adopt_root(str(data))
        self.assertEqual((self.state / "storage-root").read_bytes(), str(data).encode() + b"\n")
        self.assertEqual((config.read_bytes(), hashlib.sha256(config.read_bytes()).hexdigest(),
                          met.read_bytes(), hashlib.sha256(met.read_bytes()).hexdigest()), before)

    def test_running_daemon_blocks_migration(self):
        with mock.patch.object(migration.os, "listdir", return_value=["101"]), \
                mock.patch.object(migration.os, "readlink", return_value="/some/bin/amuled"):
            with self.assertRaisesRegex(RuntimeError, "Stop the daemon"):
                real_require_stopped()

    def test_service_remove_preserves_state_and_backups(self):
        self.prepare()
        self.migrate()
        script = (QPKG / "amuled-ts212.sh").read_text().replace(
            "state=/mnt/HDA_ROOT/.config/aMuleTS212", "state=" + shlex.quote(str(self.state)))
        service = self.root / "service.sh"
        service.write_text(script)
        backup = self.share / "lightMule/backups/nas-uninstall-20261213-0003/final-config.tar"
        before = (self.state / "data-path").read_bytes(), backup.read_bytes()
        result = subprocess.run(["sh", str(service), "remove"], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(((self.state / "data-path").read_bytes(), backup.read_bytes()), before)

    def test_service_stop_waits_past_30_seconds_and_retains_timed_out_pid(self):
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        fake_path = self.root / "fake-bin"
        fake_path.mkdir()
        base = self.root / "qpkg"
        (base / "bin").mkdir(parents=True)
        (base / "bin/amuled").write_text("")
        log = self.root / "kill.log"
        runner = (b"#!/bin/sh\n"
                  b"case \"$1\" in\n"
                  b"  /usr/bin/readlink) printf '%s\\n' \"" +
                  str(base / "bin/amuled").encode() + b"\" ;;\n"
                  b"  /bin/kill) printf '%s %s\\n' \"$2\" \"$3\" >> \"" +
                  str(log).encode() + b"\" ;;\n"
                  b"  *) exit 1 ;;\nesac\n")
        (base / "bin/run-as-amuled").write_bytes(runner)
        (base / "bin/run-as-amuled").chmod(0o755)
        counter = self.root / "sleep-count"
        sleeper = (b"#!/bin/sh\ncount=0\n"
                   b"[ ! -f \"" + str(counter).encode() +
                   b"\" ] || count=$(cat \"" + str(counter).encode() + b"\")\n"
                   b"count=$((count + 1))\nprintf '%s\\n' \"$count\" > \"" +
                   str(counter).encode() + b"\"\n"
                   b"if [ \"${STOP_AFTER:-0}\" -gt 0 ] && "
                   b"[ \"$count\" -eq \"$STOP_AFTER\" ]; then "
                   b"/bin/kill -TERM \"$TEST_PID\"; fi\n")
        (fake_path / "sleep").write_bytes(sleeper)
        (fake_path / "sleep").chmod(0o755)
        script = (QPKG / "amuled-ts212.sh").read_text()
        script = script.replace(
            "state=/mnt/HDA_ROOT/.config/aMuleTS212", "state=" + shlex.quote(str(self.state))
        ).replace("base=/mnt/HDA_ROOT/.qpkg/aMuleTS212",
                  "base=" + shlex.quote(str(base))).replace(
                      "PATH=/sbin:/bin:/usr/sbin:/usr/bin",
                      "PATH=" + shlex.quote(str(fake_path)) + ":/sbin:/bin:/usr/sbin:/usr/bin")
        service = self.root / "service-stop.sh"
        service.write_text(script)

        def stop_after(stop_after):
            process = subprocess.Popen(["/bin/sleep", "120"])
            reaper = threading.Thread(target=lambda: reap(process))
            reaper.daemon = True
            reaper.start()
            pidfile = self.state / ("amuled.%s.pid" % boot)
            pidfile.write_text(str(process.pid) + "\n")
            env = dict(os.environ, PATH=str(fake_path) + ":/sbin:/bin:/usr/sbin:/usr/bin",
                       STOP_AFTER=str(stop_after), TEST_PID=str(process.pid))
            try:
                result = subprocess.run(["sh", str(service), "stop"], env=env,
                                        text=True, capture_output=True, timeout=10)
                if stop_after:
                    process.wait(timeout=3)
                return process, pidfile, result
            except Exception:
                process.terminate()
                process.wait()
                raise

        def reap(process):
            while process.poll() is None:
                time.sleep(0.001)

        def cleanup_process(process):
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=3)

        process, pidfile, result = stop_after(31)
        self.addCleanup(cleanup_process, process)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(int(counter.read_text()), 31)
        self.assertFalse(pidfile.exists())
        self.assertIn("-INT", log.read_text())
        self.assertNotIn("-KILL", log.read_text())

        counter.unlink()
        process, pidfile, result = stop_after(0)
        self.addCleanup(cleanup_process, process)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(int(counter.read_text()), 300)
        self.assertTrue(pidfile.exists())
        self.assertIn("PID file retained", result.stderr)
        self.assertNotIn("-KILL", log.read_text())

    def test_service_does_not_launch_when_storage_validation_fails(self):
        self.prepare()
        self.migrate()
        data = self.share / "lightMule"
        (self.state / "data-path").write_text(str(data) + "\n")
        getcfg = self.root / "getcfg"
        getcfg.write_text("#!/bin/sh\necho TRUE\n")
        getcfg.chmod(0o755)
        validation = self.root / "validation"
        validation.write_text("#!/bin/sh\necho checked > " +
                              shlex.quote(str(self.root / "checked")) + "\nexit 1\n")
        validation.chmod(0o755)
        script = (QPKG / "amuled-ts212.sh").read_text()
        check = '/usr/local/bin/python "$base/storage.py" root'
        startup = '/usr/local/bin/python "$base/setup-state.py" startup'
        self.assertIn(check, script)
        self.assertIn(startup, script)
        script = script.replace(
            "state=/mnt/HDA_ROOT/.config/aMuleTS212", "state=" + shlex.quote(str(self.state))
        ).replace(startup, ":"
        ).replace("/sbin/getcfg", shlex.quote(str(getcfg))
        ).replace(check, shlex.quote(str(validation)))
        service = self.root / "service.sh"
        service.write_text(script)
        result = subprocess.run(["sh", str(service), "start"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.root / "checked").exists())
        self.assertFalse(list(self.state.glob("amuled.*.pid")))

    def test_retained_setup_keeps_credentials_and_download_paths(self):
        self.prepare()
        self.migrate()
        setup.reuse(self.state_fd, self.account)
        conf = (self.share / "lightMule/config/amule.conf").read_bytes()
        self.assertIn(b"ECAddress=\n", conf)
        self.assertIn(b"TempDir=/share/Download/tmp\n", conf)
        self.assertEqual((self.state / "ec-password").read_bytes(), b"secret\n")

    def test_fresh_setup_uses_new_layout(self):
        (self.state / "ec-password").unlink()
        (self.state / "data-path").unlink()
        fresh_root = self.root / "fresh-storage"
        process = mock.Mock(returncode=0)
        create = setup.create_file
        with mock.patch.object(storage, "FALLBACK", str(fresh_root)), \
                mock.patch.object(setup.subprocess, "Popen", return_value=process), \
                mock.patch.object(setup, "create_file", side_effect=lambda path, contents,
                                  uid=0, gid=0: create(
                                      path, contents, self.uid if uid == 0 else uid,
                                      self.gid if gid == 0 else gid)):
            setup.fresh(self.state_fd, self.account, "")
        data = fresh_root
        self.assertEqual((self.state / "data-path").read_bytes(),
                         str(fresh_root).encode() + b"\n")
        self.assertEqual((self.state / "storage-root").read_bytes(),
                         str(fresh_root).encode() + b"\n")
        self.assertIn(b"TempDir=" + str(fresh_root).encode() + b"/Temp\n",
                      (data / "config/amule.conf").read_bytes())
        self.assertTrue((data / "backups").is_dir())
        self.assertEqual((data / "backups").stat().st_mode & 0o777, 0o700)

    def test_existing_legacy_state_never_gets_fresh_credentials(self):
        with mock.patch.object(setup, "STATE", str(self.root / "missing-state")), \
                mock.patch.object(storage, "FALLBACK", str(self.runtime)), \
                mock.patch.object(setup.os, "geteuid", return_value=0), \
                mock.patch.object(setup, "ensure_account") as account:
            with self.assertRaisesRegex(RuntimeError, "Package storage exists"):
                setup.main("")
            account.assert_not_called()


if __name__ == "__main__":
    unittest.main()
