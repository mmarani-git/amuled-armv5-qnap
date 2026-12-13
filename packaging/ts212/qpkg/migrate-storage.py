#!/usr/bin/env python
"""Migrate a stopped TS-212 installation, retaining all original sources."""
from __future__ import print_function

import argparse
import errno
import hashlib
import os
import pwd
import re
import stat
import subprocess
import sys

import storage

RUNTIME = "/mnt/HDA_ROOT/.config/aMuleTS212-runtime"
OLD_DATA = "/share/MD0_DATA/.amuled-ts212-data"
VOLUME = "/share/MD0_DATA"
DATA = "/share/DatiCondivisi/lightMule"
PACKAGE_DIR = "/mnt/HDA_ROOT/.qpkg"
FAILED = ("aMuleTS212.failed-20261212-2347",
          "lightMuleTS212.failed-20261212-2354")
PRE_BACKUP = ".amule-ts212-pre-030.Z9nMxB"
LOCAL_BACKUPS = (".local-backup-7b9b46b86663-20261212T195334Z",
                 ".local-backup-7b9b46b86663-20261212T195631Z")
ARCHIVES = ("final-config.tar", "pre-stop-config.tar")
CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
TRANSFORMS = {}
LIVE_DIRS = ("config", "home", "logs", "Temp", "Incoming")


def fail(message):
    raise RuntimeError(message)


def source_dir(path, owners):
    fd = os.open(path, storage.DIR_FLAGS)
    info = os.fstat(fd)
    if (info.st_uid not in owners or info.st_mode & 0o022 or
            not storage.same(info, os.lstat(path))):
        os.close(fd)
        fail("Unsafe or replaced source directory: " + path)
    return fd


def scoped_dir(path, owners):
    for root in (RUNTIME, OLD_DATA):
        if path == root or path.startswith(root + "/"):
            fd = source_dir(root, owners)
            try:
                remainder = path[len(root):].lstrip("/")
                if remainder:
                    for part in remainder.split("/"):
                        next_fd = source_dir(storage.child(fd, part), owners)
                        os.close(fd)
                        fd = next_fd
                return fd
            except Exception:
                os.close(fd)
                raise
    return source_dir(path, owners)


def source_file(parent, name, owners):
    path = storage.child(parent, name)
    fd = os.open(path, storage.READ_FLAGS)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid not in owners or
            info.st_nlink != 1 or info.st_mode & 0o022 or
            not storage.same(info, os.lstat(path))):
        os.close(fd)
        fail("Unsafe or replaced source file: " + name)
    return fd, info


def unchanged(a, b):
    return (a.st_dev, a.st_ino, a.st_size, a.st_mtime, a.st_ctime, a.st_nlink) == (
        b.st_dev, b.st_ino, b.st_size, b.st_mtime, b.st_ctime, b.st_nlink)


def digest(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    result = hashlib.sha256()
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            return result.hexdigest()
        result.update(chunk)


def write_all(fd, data):
    while data:
        count = os.write(fd, data)
        if count <= 0:
            fail("Short write")
        data = data[count:]


def make_dir(parent, name, uid, gid, verify=False):
    path = storage.child(parent, name)
    if not os.path.lexists(path):
        if verify:
            fail("Missing retained directory: " + name)
        os.mkdir(path, 0o700)
        fd = os.open(path, storage.DIR_FLAGS)
        try:
            info = os.fstat(fd)
            if (info.st_uid != os.geteuid() or info.st_dev != os.fstat(parent).st_dev or
                    not storage.same(info, os.lstat(path))):
                fail("Created backup directory was substituted: " + name)
            os.fchmod(fd, 0o700)
            os.fchown(fd, uid, gid)
            os.fsync(parent)
        finally:
            os.close(fd)
    fd = storage.directory(path, uid, 0o700, gid)
    if os.fstat(fd).st_dev != os.fstat(parent).st_dev:
        os.close(fd)
        fail("Backup directory is on a different device: " + name)
    return fd


def copy_file(source, dest, name, owners, uid, gid, verify=False, transform=None):
    src, before = source_file(source, name, owners)
    try:
        converted = None
        if transform:
            if before.st_size > 16 * 1024 * 1024:
                fail("Configuration file unexpectedly large: " + name)
            chunks = []
            while True:
                chunk = os.read(src, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            converted = transform(b"".join(chunks))
            expected = hashlib.sha256(converted).hexdigest()
        else:
            expected = digest(src)
        path = storage.child(dest, name)
        if os.path.lexists(path):
            dst, info = source_file(dest, name, (uid,))
            try:
                if info.st_mode & 0o077 or info.st_gid != gid or digest(dst) != expected:
                    fail("Retained file differs: " + name)
            finally:
                os.close(dst)
        else:
            if verify:
                fail("Missing retained file: " + name)
            partial = ".lightmule-part-" + name
            part = storage.child(dest, partial)
            if os.path.lexists(part):
                old, info = source_file(dest, partial, (0, uid))
                try:
                    if info.st_mode & 0o077:
                        fail("Unsafe partial copy: " + name)
                finally:
                    os.close(old)
                os.unlink(part)
            dst = os.open(part, CREATE, 0o600)
            try:
                os.fchmod(dst, 0o700 if before.st_mode & 0o111 else 0o600)
                os.fchown(dst, uid, gid)
                if converted is not None:
                    write_all(dst, converted)
                else:
                    os.lseek(src, 0, os.SEEK_SET)
                    while True:
                        chunk = os.read(src, 1024 * 1024)
                        if not chunk:
                            break
                        write_all(dst, chunk)
                os.fsync(dst)
            finally:
                os.close(dst)
            dst, unused = source_file(dest, partial, (uid,))
            try:
                if digest(dst) != expected:
                    fail("Copied file verification failed: " + name)
            finally:
                os.close(dst)
            os.rename(part, path)
            os.fsync(dest)
        if not unchanged(before, os.fstat(src)):
            fail("Source changed during copy: " + name)
        if not storage.same(before, os.lstat(storage.child(source, name))):
            fail("Source was replaced during copy: " + name)
    finally:
        os.close(src)


def copy_tree(source, dest, owners, uid, gid, verify=False, transforms=None, skip=()):
    before = os.fstat(source)
    names = [name for name in os.listdir("/proc/self/fd/%d" % source)
             if name not in skip]
    for name in names:
        if name.startswith(".lightmule-part-"):
            fail("Reserved migration filename in source")
        info = os.lstat(storage.child(source, name))
        if info.st_dev != before.st_dev:
            fail("Source contains a different filesystem: " + name)
        if stat.S_ISDIR(info.st_mode):
            src = source_dir(storage.child(source, name), owners)
            try:
                dst = make_dir(dest, name, uid, gid, verify)
                try:
                    copy_tree(src, dst, owners, uid, gid, verify)
                finally:
                    os.close(dst)
            finally:
                os.close(src)
        elif stat.S_ISREG(info.st_mode):
            copy_file(source, dest, name, owners, uid, gid, verify,
                      (transforms or {}).get(name))
        else:
            fail("Unsupported source entry: " + name)
    extras = set(os.listdir("/proc/self/fd/%d" % dest)) - set(names)
    if extras:
        fail("Unexpected entries in retained copy: " + ", ".join(sorted(extras)))
    after_names = [name for name in os.listdir("/proc/self/fd/%d" % source)
                   if name not in skip]
    if set(names) != set(after_names) or not unchanged(before, os.fstat(source)):
        fail("Source directory changed during copy")


def tree_size(fd, owners, skip=()):
    size = 0
    device = os.fstat(fd).st_dev
    for name in os.listdir("/proc/self/fd/%d" % fd):
        if name in skip:
            continue
        info = os.lstat(storage.child(fd, name))
        if info.st_dev != device:
            fail("Source contains a different filesystem: " + name)
        if stat.S_ISDIR(info.st_mode):
            sub = source_dir(storage.child(fd, name), owners)
            try:
                size += tree_size(sub, owners)
            finally:
                os.close(sub)
        elif stat.S_ISREG(info.st_mode):
            sub, info = source_file(fd, name, owners)
            os.close(sub)
            size += info.st_size
        else:
            fail("Unsupported source entry: " + name)
    return size


def translate_path(value):
    roots = (
        (RUNTIME + "/config/Temp", DATA + "/Temp"),
        (RUNTIME + "/config/Incoming", DATA + "/Incoming"),
        (RUNTIME + "/config", DATA + "/config"),
        (RUNTIME + "/home", DATA + "/home"),
        (OLD_DATA + "/config", DATA + "/config"),
        (OLD_DATA + "/Temp", DATA + "/Temp"),
        (OLD_DATA + "/Incoming", DATA + "/Incoming"),
    )
    for old, new in roots:
        old, new = old.encode("ascii"), new.encode("ascii")
        if value == old or value.startswith(old + b"/"):
            return new + value[len(old):]
    return value


def has_legacy_path(value):
    return any(path.encode("ascii") in value for path in (RUNTIME, OLD_DATA))


def translate_config(data):
    result, seen, section = [], set(), None
    for line in data.splitlines(True):
        stripped = line.strip()
        if stripped.startswith(b"[") and stripped.endswith(b"]"):
            section = stripped[1:-1]
        key, sep, value = stripped.partition(b"=")
        relevant = ((section == b"eMule" and key in
                     (b"TempDir", b"IncomingDir", b"OSDirectory")) or
                    (section and section.startswith(b"Cat#") and key == b"Incoming"))
        if sep and relevant:
            item = (section, key)
            if item in seen:
                fail("Duplicate path setting in amule.conf")
            seen.add(item)
            replacement = translate_path(value)
            if replacement == value and has_legacy_path(value):
                fail("Unrecognized legacy path in amule.conf")
            if replacement != value:
                raw = line.rstrip(b"\r\n")
                if raw != key + b"=" + value:
                    fail("Ambiguous path setting in amule.conf")
                line = key + b"=" + replacement + line[len(raw):]
        elif sep and has_legacy_path(value):
            fail("Unrecognized legacy path setting in amule.conf")
        result.append(line)
    return b"".join(result)


def translate_list(data):
    utf16 = data.startswith(b"\xff\xfe")
    utf8bom = data.startswith(b"\xef\xbb\xbf")
    if utf16:
        data = data[2:].decode("utf-16le").encode("utf-8")
    elif utf8bom:
        data = data[3:]
    result = []
    for line in data.splitlines(True):
        value = line.rstrip(b"\r\n")
        stripped = value.strip()
        if stripped.startswith(b"#"):
            result.append(line)
            continue
        updated = translate_path(stripped)
        if updated == stripped and has_legacy_path(stripped):
            fail("Unrecognized legacy path in shared directory list")
        if updated != stripped:
            if value != stripped:
                fail("Ambiguous shared directory path")
            line = updated + line[len(value):]
        result.append(line)
    result = b"".join(result)
    if utf16:
        return b"\xff\xfe" + result.decode("utf-8").encode("utf-16le")
    return b"\xef\xbb\xbf" + result if utf8bom else result


TRANSFORMS = dict((name, translate_list) for name in
                  ("shareddir.dat", "shareddir-explicit.dat", "shareddir-recursive.dat"))
TRANSFORMS["amule.conf"] = translate_config


def require_stopped():
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            executable = os.readlink("/proc/%s/exe" % name)
        except OSError as error:
            if error.errno in (errno.ENOENT, errno.ESRCH):
                continue
            raise
        if os.path.basename(executable).replace(" (deleted)", "") == "amuled":
            fail("Stop the daemon gracefully and verify shutdown before migration")


def marker(parent, name, contents):
    path = storage.child(parent, name)
    if os.path.lexists(path):
        if storage.read_private(path, 0) != contents:
            fail("Migration parameters conflict with retained marker")
        return
    fd = os.open(path, CREATE, 0o600)
    try:
        write_all(fd, contents)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.fsync(parent)


def main(args):
    if os.geteuid() != 0:
        fail("Migration must run as root")
    account = pwd.getpwnam("amuled-svc")
    owners = (0, account.pw_uid)
    state = storage.directory(storage.STATE, 0, 0o700, 0)
    share = storage.open_parent(DATA)
    lock = None
    locked = False
    try:
        identity = ("%d %d\n" % (account.pw_uid, account.pw_gid)).encode("ascii")
        if storage.read_private(storage.child(state, "identity"), 0) != identity:
            fail("Service account does not match the retained identity")
        boot = open("/proc/sys/kernel/random/boot_id").read().strip()
        if not re.match(r"^[0-9a-f-]+$", boot):
            fail("Cannot determine boot ID")
        lock = "service.%s.lock" % boot
        os.mkdir(storage.child(state, lock), 0o700)
        locked = True
        require_stopped()
        migrate(args, account, owners, state, share, lock)
    finally:
        if locked:
            try:
                os.rmdir(storage.child(state, lock))
            except OSError:
                pass
        os.close(share)
        os.close(state)


def migrate(args, account, owners, state, share, lock):
    for value in (args.final_sha256, args.pre_stop_sha256):
        if not re.match(r"^[0-9a-f]{64}$", value):
            fail("Archive SHA-256 values must be lowercase hex")
    root_pointer = storage.child(state, storage.ROOT_FILE)
    if os.path.lexists(root_pointer):
        if not storage.same_root(storage.pointer_path(state), DATA):
            fail("Existing storage-root pointer selects a different root")
        storage.check_markers(state, DATA)
    legacy = os.path.lexists(RUNTIME + "/config")
    alternative = os.path.lexists(OLD_DATA + "/config")
    if legacy and alternative and not args.config_source:
        fail("Both configurations exist; select --config-source explicitly")
    choice = args.config_source or ("legacy" if legacy else "alternative")
    config_path = RUNTIME + "/config" if choice == "legacy" else OLD_DATA + "/config"
    if not os.path.lexists(config_path):
        fail("Selected configuration is missing")
    contents = ("source=%s\nfinal=%s\npre-stop=%s\n" %
                (choice, args.final_sha256, args.pre_stop_sha256)).encode("ascii")
    incomplete = storage.child(state, "storage-migration-incomplete")
    complete = storage.child(state, "storage-migration-complete")
    if args.archive_dir != DATA + "/backups/nas-uninstall-20261213-0003":
        fail("The archive directory must be the private destination under lightMule")
    if args.prepare:
        prepare(state, share, contents, config_path, owners)
        return
    if args.verify_only and (os.path.lexists(incomplete) or not os.path.lexists(complete)):
        fail("There is no completed migration to verify")
    if os.path.lexists(complete):
        if os.path.lexists(incomplete) or storage.read_private(complete, 0) != contents:
            fail("Completed migration conflicts with requested parameters")
        verify = True
    else:
        verify = args.verify_only
    if not verify and not os.path.lexists(incomplete):
        fail("No migration is prepared; use --prepare first")
    if not verify:
        marker(state, "storage-migration-incomplete", contents)
    data = storage.open_data_at(DATA)
    try:
        storage.check_data_identity(state, data)
        backup_dir = storage.directory(storage.child(data, "backups"), 0, 0o700, 0)
        try:
            archives = source_dir(storage.child(backup_dir, "nas-uninstall-20261213-0003"), (0,))
        finally:
            os.close(backup_dir)
    finally:
        os.close(data)
    sources = []
    config = None
    try:
        for name, expected in zip(ARCHIVES, (args.final_sha256, args.pre_stop_sha256)):
            fd, before = source_file(archives, name, (0,))
            try:
                if digest(fd) != expected or not unchanged(before, os.fstat(fd)):
                    fail("Input archive checksum mismatch: " + name)
            finally:
                os.close(fd)
        config = scoped_dir(config_path, owners)
        conf, unused = source_file(config, "amule.conf", owners)
        os.close(conf)
        specs = []
        for name, path in (("runtime", RUNTIME), ("data", OLD_DATA)):
            if os.path.lexists(path):
                specs.append(("migration-originals", name, path))
        volume_names = os.listdir(VOLUME)
        if PRE_BACKUP not in volume_names:
            fail("Required historical backup is missing: " + PRE_BACKUP)
        for name in sorted(volume_names):
            if name.startswith(".amule-ts212-pre-"):
                specs.append(("", name[1:], VOLUME + "/" + name))
        if not os.path.lexists(OLD_DATA):
            fail("Required legacy data and local backup directory is missing")
        old_data = scoped_dir(OLD_DATA, owners)
        try:
            names = os.listdir("/proc/self/fd/%d" % old_data)
            for name in LOCAL_BACKUPS:
                if name not in names:
                    fail("Required historical backup is missing: " + name)
            for name in sorted(names):
                if name.startswith(".local-backup-"):
                    specs.append(("", name[1:], OLD_DATA + "/" + name))
        finally:
            os.close(old_data)
        for name in FAILED:
            path = PACKAGE_DIR + "/" + name
            if not os.path.lexists(path):
                fail("Required failed-package backup is missing: " + name)
            specs.append(("", name, path))
        seen = set()
        total = 0
        storage.reject_mounts(storage.STATE)
        for group, name, path in specs:
            if (group, name) in seen:
                fail("Conflicting backup names: " + name)
            seen.add((group, name))
            storage.reject_mounts(path)
            fd = scoped_dir(path, owners)
            sources.append((group, name, path, fd))
            total += tree_size(fd, owners)
        skip_state = ["storage-migration-incomplete", "storage-migration-complete",
                      "storage-migration-copy-started", "storage-identity",
                      "data-path", "storage-root", ".storage-root.new",
                      ".data-path.migration"]
        skip_state.extend(name for name in os.listdir("/proc/self/fd/%d" % state)
                          if (name.startswith("service.") and name.endswith(".lock")) or
                          (name.startswith("amuled.") and name.endswith(".pid")))
        total += tree_size(state, (0,), skip_state)
        for name in ARCHIVES:
            total += os.stat(storage.child(archives, name)).st_size
        copy_started = storage.child(state, "storage-migration-copy-started")
        if not verify and not os.path.lexists(copy_started):
            space = os.fstatvfs(share)
            if space.f_bavail * space.f_frsize < total * 3 + 64 * 1024 * 1024:
                fail("Insufficient space for verified staging and retained copies")
            marker(state, "storage-migration-copy-started", contents)
        elif not verify:
            marker(state, "storage-migration-copy-started", contents)
        data = storage.open_data_at(DATA)
        try:
            storage.check_data_identity(state, data)
            run_copy(args, account, owners, state, data, config, archives,
                     sources, skip_state, contents, verify)
            target = storage.child(share, os.path.basename(DATA))
            if not storage.same(os.fstat(data), os.lstat(target)):
                fail("Package storage was replaced during migration")
        finally:
            os.close(data)
    finally:
        if config is not None:
            os.close(config)
        for unused_group, unused_name, unused_path, fd in sources:
            os.close(fd)
        os.close(archives)
    if not verify:
        require_stopped()
        pointer = storage.child(state, "data-path")
        if os.path.lexists(pointer):
            storage.read_private(pointer, 0)
        temp = storage.child(state, ".data-path.migration")
        if os.path.lexists(temp):
            storage.read_private(temp, 0)
            os.unlink(temp)
        fd = os.open(temp, CREATE, 0o600)
        try:
            write_all(fd, DATA.encode("ascii") + b"\n")
            os.fsync(fd)
        finally:
            os.close(fd)
        os.rename(temp, pointer)
        os.fsync(state)
        storage.write_pointer(state, DATA)
        os.rename(incomplete, complete)
        os.fsync(state)
        storage.validate()
        print("Storage migration completed; all source trees were retained.")
    else:
        storage.validate()
        print("Retained backups and archive checksums verified; sources were not removed.")


def prepare(state, share, contents, config_path, owners):
    complete = storage.child(state, "storage-migration-complete")
    incomplete = storage.child(state, "storage-migration-incomplete")
    identity = storage.child(state, "storage-identity")
    target = storage.child(share, os.path.basename(DATA))
    if os.path.lexists(complete):
        fail("Storage migration is already complete")
    source = scoped_dir(config_path, owners)
    try:
        fd, unused = source_file(source, "amule.conf", owners)
        os.close(fd)
    finally:
        os.close(source)
    if not os.path.lexists(incomplete):
        if os.path.lexists(target):
            fail("Existing storage has no matching migration marker")
        if os.path.lexists(identity):
            fail("Existing storage identity has no migration marker")
        marker(state, "storage-migration-incomplete", contents)
    else:
        marker(state, "storage-migration-incomplete", contents)
    if not os.path.lexists(target):
        if os.path.lexists(identity):
            fail("Previously prepared package storage is missing")
        os.mkdir(target, 0o711)
        fd = os.open(target, storage.DIR_FLAGS)
        try:
            info = os.fstat(fd)
            if (info.st_uid != os.geteuid() or info.st_dev != os.fstat(share).st_dev or
                    not storage.same(info, os.lstat(target))):
                fail("Created package storage was substituted")
            os.fchmod(fd, 0o711)
            os.fchown(fd, 0, 0)
            os.fsync(share)
            marker(state, "storage-identity", storage.data_identity(fd))
        finally:
            os.close(fd)
    elif not os.path.lexists(identity):
        fail("Existing storage has no protected inode identity")
    data = storage.open_data_at(DATA)
    try:
        storage.check_data_identity(state, data)
        check_entries(data, set(LIVE_DIRS) | set(("backups", ".migration-stage")))
        backups = make_dir(data, "backups", 0, 0)
        try:
            archive = make_dir(backups, "nas-uninstall-20261213-0003", 0, 0)
            try:
                for name in os.listdir("/proc/self/fd/%d" % archive):
                    if name not in ARCHIVES:
                        fail("Unexpected entry in archive destination")
                    fd, unused = source_file(archive, name, (0,))
                    os.close(fd)
            finally:
                os.close(archive)
        finally:
            os.close(backups)
        if not storage.same(os.fstat(data), os.lstat(target)):
            fail("Package storage was replaced during preparation")
    finally:
        os.close(data)
    print("Prepared private archive destination; copy both archives there without overwriting.")


def check_entries(parent, allowed):
    extras = set(os.listdir("/proc/self/fd/%d" % parent)) - allowed
    if extras:
        fail("Unexpected entries in managed storage: " + ", ".join(sorted(extras)))


def is_snapshot(name):
    lower = name.lower()
    return ("snapshot" in lower or lower.startswith(("amule.conf.", "amule.conf-")) or
            (lower.startswith("known") and (".met." in lower or lower.endswith(".bak"))))


def run_copy(args, account, owners, state, data, config, archives, sources,
             skip_state, contents, verify):
    check_entries(data, set(LIVE_DIRS) | set(("backups", ".migration-stage")))
    if verify and os.path.lexists(storage.child(data, ".migration-stage")):
        fail("Unexpected staging directory after completed migration")
    backups = make_dir(data, "backups", 0, 0, verify)
    try:
        names = set(("migration-originals", "legacy-monitoring",
                     "legacy-config-snapshots", "nas-uninstall-20261213-0003"))
        names.update(name for group, name, unused_path, unused_fd in sources if not group)
        check_entries(backups, names)
        originals = make_dir(backups, "migration-originals", 0, 0, verify)
        try:
            names = set(("manifest", "data-path", "data-path.absent", "data-path.sha256",
                         ".lightmule-part-data-path"))
            names.update(name for group, name, unused_path, unused_fd in sources if group)
            check_entries(originals, names)
            manifest = b"".join(("%s/%s\t%s\n" % (group, name, path)).encode("utf-8")
                                for group, name, path, unused in sources)
            manifest += b"archives/nas-uninstall-20261213-0003\n" + contents
            if verify:
                if storage.read_private(storage.child(originals, "manifest"), 0) != manifest:
                    fail("Backup inventory differs from the migration manifest")
            else:
                marker(originals, "manifest", manifest)
            save_pointer(state, originals, verify)
            for group, name, unused_path, source in sources:
                parent = originals if group else backups
                dest = make_dir(parent, name, 0, 0, verify)
                try:
                    copy_tree(source, dest, owners, 0, 0, verify)
                finally:
                    os.close(dest)
        finally:
            os.close(originals)
        monitoring = make_dir(backups, "legacy-monitoring", 0, 0, verify)
        try:
            control = make_dir(monitoring, "control-state", 0, 0, verify)
            try:
                copy_tree(state, control, (0,), 0, 0, verify, skip=skip_state)
            finally:
                os.close(control)
        finally:
            os.close(monitoring)
        snapshots = make_dir(backups, "legacy-config-snapshots", 0, 0, verify)
        try:
            check_entries(snapshots, set(("config", "control-state")))
            for name, source, source_owners in (("config", config, owners),
                                                ("control-state", state, (0,))):
                dest = make_dir(snapshots, name, 0, 0, verify)
                try:
                    names = os.listdir("/proc/self/fd/%d" % source)
                    skip = [item for item in names if not is_snapshot(item)]
                    copy_tree(source, dest, source_owners, 0, 0, verify, skip=skip)
                finally:
                    os.close(dest)
        finally:
            os.close(snapshots)
        archive_dest = make_dir(backups, "nas-uninstall-20261213-0003", 0, 0, verify)
        try:
            for name in ARCHIVES:
                copy_file(archives, archive_dest, name, (0,), 0, 0, verify)
            if set(os.listdir("/proc/self/fd/%d" % archive_dest)) != set(ARCHIVES):
                fail("Unexpected files in the local-archive backup set")
        finally:
            os.close(archive_dest)
    finally:
        os.close(backups)
    if verify:
        return
    stage = make_dir(data, ".migration-stage", 0, 0)
    try:
        for name in LIVE_DIRS:
            target = storage.child(data, name)
            if os.path.lexists(target):
                dest = storage.directory(target, account.pw_uid, 0o700, account.pw_gid)
                already_published = True
            else:
                dest = make_dir(stage, name, account.pw_uid, account.pw_gid)
                already_published = False
            try:
                source_path = None
                if name == "config":
                    copy_tree(config, dest, owners, account.pw_uid, account.pw_gid,
                              already_published, TRANSFORMS, ("muleLock",))
                else:
                    if name == "home":
                        source_path = RUNTIME + "/home"
                    elif name in ("Temp", "Incoming"):
                        candidates = [p for p in (OLD_DATA + "/" + name,
                                      RUNTIME + "/config/" + name) if os.path.lexists(p)]
                        if len(candidates) > 1:
                            fail("Conflicting package-owned " + name + " directories")
                        if candidates:
                            source_path = candidates[0]
                    if source_path and os.path.lexists(source_path):
                        source = scoped_dir(source_path, owners)
                        try:
                            copy_tree(source, dest, owners, account.pw_uid,
                                      account.pw_gid, already_published)
                        finally:
                            os.close(source)
                    elif name == "logs" and os.path.lexists(OLD_DATA + "/amuled.log"):
                        source = scoped_dir(OLD_DATA, owners)
                        try:
                            copy_file(source, dest, "amuled.log", owners,
                                      account.pw_uid, account.pw_gid, already_published)
                            check_entries(dest, set(("amuled.log",)))
                        finally:
                            os.close(source)
                    elif os.listdir("/proc/self/fd/%d" % dest):
                        fail("Unexpected entries in staged " + name)
            finally:
                os.close(dest)
            if not already_published:
                if os.path.lexists(target):
                    fail("Live destination appeared during migration: " + name)
                os.rename(storage.child(stage, name), target)
                os.fsync(data)
        if os.listdir("/proc/self/fd/%d" % stage):
            fail("Unexpected migration staging entries")
    finally:
        os.close(stage)
    os.rmdir(storage.child(data, ".migration-stage"))


def save_pointer(state, originals, verify):
    source = storage.child(state, "data-path")
    saved = storage.child(originals, "data-path")
    absent = storage.child(originals, "data-path.absent")
    checksum = storage.child(originals, "data-path.sha256")
    partial = storage.child(originals, ".lightmule-part-data-path")
    if os.path.lexists(saved) and os.path.lexists(absent):
        fail("Conflicting original data-pointer backups")
    if os.path.lexists(partial) and (verify or os.path.lexists(saved) or
                                     os.path.lexists(absent) or not os.path.lexists(source)):
        fail("Unexpected partial data-pointer backup")
    if not os.path.lexists(saved) and not os.path.lexists(absent):
        if verify:
            fail("Missing original data-pointer backup")
        if os.path.lexists(source):
            copy_file(state, originals, "data-path", (0,), 0, 0)
        else:
            marker(originals, "data-path.absent", b"absent\n")
    if os.path.lexists(saved):
        fd, before = source_file(originals, "data-path", (0,))
        try:
            value = (digest(fd) + "\n").encode("ascii")
            if not unchanged(before, os.fstat(fd)):
                fail("Original data-pointer backup changed")
        finally:
            os.close(fd)
        if verify:
            if storage.read_private(checksum, 0) != value:
                fail("Original data-pointer checksum mismatch")
        else:
            marker(originals, "data-path.sha256", value)
        old = storage.read_private(saved, 0)
    else:
        if storage.read_private(absent, 0) != b"absent\n" or os.path.lexists(checksum):
            fail("Invalid original data-pointer record")
        old = None
    if not verify and os.path.lexists(source):
        current = storage.read_private(source, 0)
        if current not in (old, DATA.encode("ascii") + b"\n"):
            fail("Retained data pointer changed during migration")


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--config-source", choices=("legacy", "alternative"))
        parser.add_argument("--archive-dir", required=True)
        parser.add_argument("--final-sha256", required=True)
        parser.add_argument("--pre-stop-sha256", required=True)
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--verify-only", action="store_true")
        mode.add_argument("--prepare", action="store_true")
        main(parser.parse_args())
    except (OSError, IOError, KeyError, RuntimeError, UnicodeError,
            subprocess.CalledProcessError) as error:
        print("Storage migration failed: %s" % error, file=sys.stderr)
        sys.exit(1)
