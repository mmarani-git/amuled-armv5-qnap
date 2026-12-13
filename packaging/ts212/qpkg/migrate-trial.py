#!/usr/bin/env python
"""Migrate the TS-212 trial without trusting paths under the writable volume."""

from __future__ import print_function

import errno
import os
import signal
import socket
import stat
import sys
import time

UID = 601
GID = 601
TRIAL_NAME = os.environ.get("AMULE_TRIAL_NAME", "")
lan = os.environ.get("AMULE_TRIAL_LAN", "")
if not TRIAL_NAME or TRIAL_NAME in (".", "..") or "/" in TRIAL_NAME:
    sys.exit("Set AMULE_TRIAL_NAME to the trial directory name under /share/MD0_DATA")
try:
    socket.inet_pton(socket.AF_INET, lan)
except (socket.error, ValueError):
    sys.exit("Set AMULE_TRIAL_LAN to the trial's IPv4 address")
OLD_BASE = "/share/MD0_DATA/" + TRIAL_NAME
NEW_DATA_NAME = ".amuled-ts212-data"
NEW_DATA = "/share/MD0_DATA/" + NEW_DATA_NAME
STATE_NAME = "aMuleTS212"
RUNTIME_NAME = "aMuleTS212-runtime"
LAN = lan.encode("ascii")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def fail(message):
    raise RuntimeError(message)


def child(parent, name):
    if name in (".", "..") or "/" in name:
        fail("Invalid file name")
    return "/proc/self/fd/%d/%s" % (parent, name)


def open_dir(parent, name):
    fd = os.open(child(parent, name), DIR_FLAGS)
    info = os.fstat(fd)
    if info.st_uid not in (0, 1000) or info.st_mode & 0o022:
        os.close(fd)
        fail("Unsafe source directory: " + name)
    return fd


def new_dir(parent, name):
    path = child(parent, name)
    os.mkdir(path, 0o700)
    return os.open(path, DIR_FLAGS)


def open_source(parent, name):
    fd = os.open(child(parent, name), READ_FLAGS)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or
            info.st_nlink != 1 or info.st_mode & 0o022):
        os.close(fd)
        fail("Unsafe source file: " + name)
    return fd, info


def unchanged(before, after):
    return (before.st_dev, before.st_ino, before.st_size, before.st_mtime,
            before.st_ctime, before.st_nlink) == (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime,
                after.st_ctime, after.st_nlink)


def read_small(parent, name):
    fd, before = open_source(parent, name)
    try:
        if before.st_size > 1024 * 1024:
            fail("Unexpectedly large file: " + name)
        data = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        if not unchanged(before, os.fstat(fd)):
            fail("Source changed during migration: " + name)
        return data
    finally:
        os.close(fd)


def write_file(parent, name, data, uid, gid):
    fd = os.open(child(parent, name),
                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                fail("Short write: " + name)
            view = view[written:]
        os.fchown(fd, uid, gid)
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_file(source, dest, name):
    src, before = open_source(source, name)
    try:
        dst = os.open(child(dest, name),
                      os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            while True:
                buf = os.read(src, 65536)
                if not buf:
                    break
                view = memoryview(buf)
                while view:
                    written = os.write(dst, view)
                    if written <= 0:
                        fail("Short write: " + name)
                    view = view[written:]
            if not unchanged(before, os.fstat(src)):
                fail("Source changed during migration: " + name)
            os.fchown(dst, UID, GID)
            os.fsync(dst)
        finally:
            os.close(dst)
    finally:
        os.close(src)


def copy_tree(source, dest, skip=None):
    for name in os.listdir("/proc/self/fd/%d" % source):
        if skip and name in skip:
            continue
        info = os.lstat(child(source, name))
        if stat.S_ISDIR(info.st_mode):
            src = open_dir(source, name)
            try:
                dst = new_dir(dest, name)
                try:
                    copy_tree(src, dst)
                    os.fchown(dst, UID, GID)
                    os.fsync(dst)
                finally:
                    os.close(dst)
            finally:
                os.close(src)
        elif stat.S_ISREG(info.st_mode):
            copy_file(source, dest, name)
        else:
            fail("Unsupported source entry: " + name)


def check_tree(source, skip=None):
    size = 0
    for name in os.listdir("/proc/self/fd/%d" % source):
        if skip and name in skip:
            continue
        info = os.lstat(child(source, name))
        if stat.S_ISDIR(info.st_mode):
            fd = open_dir(source, name)
            try:
                size += check_tree(fd)
            finally:
                os.close(fd)
        elif stat.S_ISREG(info.st_mode):
            fd, info = open_source(source, name)
            try:
                size += info.st_size
            finally:
                os.close(fd)
        else:
            fail("Unsupported source entry: " + name)
    return size


def require_space(path, size, reserve):
    volume = os.statvfs(path)
    if volume.f_bavail * volume.f_frsize < size + reserve:
        fail("Insufficient free space on " + path)


def migrate_config(data):
    old = OLD_BASE.encode("ascii")
    new = NEW_DATA.encode("ascii")
    replacements = {
        (b"eMule", b"TempDir"): (old + b"/data/Temp", new + b"/Temp"),
        (b"eMule", b"IncomingDir"): (old + b"/data/Incoming", new + b"/Incoming"),
        (b"ExternalConnect", b"ECAddress"): (b"127.0.0.1", LAN),
    }
    required = {
        (b"eMule", b"Address"): LAN,
        (b"ExternalConnect", b"AcceptExternalConnections"): b"1",
        (b"ExternalConnect", b"ECPort"): b"48072",
        (b"ExternalConnect", b"UPnPECEnabled"): b"0",
        (b"ExternalConnect", b"ECNetworkInterface"): b"",
    }
    seen = set()
    section = None
    result = []
    for line in data.splitlines(True):
        item = line.strip()
        if item.startswith(b"[") and item.endswith(b"]"):
            section = item[1:-1]
        key, sep, value = item.partition(b"=")
        entry = (section, key)
        if entry == (b"eMule", b"OSDirectory") and sep:
            if entry in seen:
                fail("Duplicate online-signature directory in trial configuration")
            seen.add(entry)
            if value in (old + b"/config", old + b"/config/"):
                line = key + b"=/mnt/HDA_ROOT/.config/aMuleTS212-runtime/config/\n"
        if sep and (entry in replacements or entry in required or
                    entry == (b"ExternalConnect", b"ECPasswordVerifier")):
            if entry in seen:
                fail("Duplicate required setting in trial configuration")
            seen.add(entry)
            if entry in replacements:
                expected, updated = replacements[entry]
                if value != expected:
                    fail("Trial data or EC address differs from expected values")
                line = key + b"=" + updated + b"\n"
            elif entry in required and value != required[entry]:
                fail("Required trial network setting differs from expected value")
            elif entry == (b"ExternalConnect", b"ECPasswordVerifier") and not value:
                fail("The trial has no EC password verifier")
        result.append(line)
    needed = set(replacements) | set(required) | {
        (b"ExternalConnect", b"ECPasswordVerifier")
    }
    if not needed <= seen:
        fail("Required settings are missing from the trial configuration")
    return b"".join(result)


def stop_trial():
    executable = OLD_BASE + "/bin/amuled"
    pids = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            if os.readlink("/proc/%s/exe" % entry) != executable:
                continue
            with open("/proc/%s/status" % entry) as status:
                uid_line = [line for line in status if line.startswith("Uid:")]
            if not uid_line or uid_line[0].split()[1] != "0":
                fail("Trial executable is running under an unexpected identity")
            pids.append(int(entry))
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ESRCH):
                raise
    if len(pids) > 1:
        fail("Multiple trial daemon processes exist")
    if not pids:
        return
    pid = pids[0]
    os.kill(pid, signal.SIGINT)
    for unused in range(30):
        try:
            os.kill(pid, 0)
        except OSError as error:
            if error.errno == errno.ESRCH:
                return
            raise
        time.sleep(1)
    fail("The trial daemon did not stop; migration has not started")


def main():
    fail("Trial migration uses the obsolete storage layout; migrate manually "
         "to the legacy layout only with an older package, then use migrate-storage.py")
    if os.geteuid() != 0:
        fail("Migration must run as root")
    volume = os.open("/share/MD0_DATA", DIR_FLAGS)
    system = os.open("/mnt/HDA_ROOT/.config", DIR_FLAGS)
    try:
        trial = open_dir(volume, TRIAL_NAME)
        try:
            source_config = open_dir(trial, "config")
            source_data = open_dir(trial, "data")
            source_run = open_dir(trial, "run")
            try:
                for parent, name in ((system, STATE_NAME), (system, RUNTIME_NAME),
                                     (volume, NEW_DATA_NAME)):
                    if os.path.lexists(child(parent, name)):
                        fail("Migration destination already exists: " + name)
                migrate_config(read_small(source_config, "amule.conf"))
                if not read_small(source_run, "ec-password").strip():
                    fail("The trial EC password file is empty")
                config_size = check_tree(source_config, {"muleLock"})
                data_size = check_tree(source_data)
                require_space("/mnt/HDA_ROOT/.config", config_size, 16 * 1024 * 1024)
                require_space("/share/MD0_DATA", data_size, 64 * 1024 * 1024)
                stop_trial()
                config = migrate_config(read_small(source_config, "amule.conf"))
                password = read_small(source_run, "ec-password")
                state = new_dir(system, STATE_NAME)
                runtime = new_dir(system, RUNTIME_NAME)
                data = new_dir(volume, NEW_DATA_NAME)
                try:
                    write_file(state, "ec-password", password, 0, 0)
                    target_config = new_dir(runtime, "config")
                    try:
                        copy_tree(source_config, target_config, {"amule.conf", "muleLock"})
                        write_file(target_config, "amule.conf", config, UID, GID)
                        os.fchown(target_config, UID, GID)
                        os.fsync(target_config)
                    finally:
                        os.close(target_config)
                    home = new_dir(runtime, "home")
                    try:
                        os.fchown(home, UID, GID)
                    finally:
                        os.close(home)
                    copy_tree(source_data, data)
                    os.fchown(data, UID, GID)
                    os.fchown(runtime, UID, GID)
                    os.fsync(data)
                    os.fsync(runtime)
                    os.fsync(state)
                    current = os.stat(child(volume, NEW_DATA_NAME))
                    opened = os.fstat(data)
                    if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                        fail("Data directory was replaced during migration")
                finally:
                    os.close(data)
                    os.close(runtime)
                    os.close(state)
            finally:
                os.close(source_run)
                os.close(source_data)
                os.close(source_config)
        finally:
            os.close(trial)
    finally:
        os.close(system)
        os.close(volume)
    print("Trial configuration and data migrated; original trial retained.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, IOError, RuntimeError) as error:
        print("Migration failed: %s. The original trial files were retained; "
              "the trial may need to be restarted manually." % error, file=sys.stderr)
        sys.exit(1)
