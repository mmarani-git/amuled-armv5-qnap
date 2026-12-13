#!/usr/bin/env python
"""Checks shared by the QPKG setup, service and storage migration."""
from __future__ import print_function

import os
import pwd
import re
import stat
import subprocess
import sys

STATE = "/mnt/HDA_ROOT/.config/aMuleTS212"
FALLBACK = "/mnt/HDA_ROOT/.config/aMuleTS212-runtime"
ROOT_FILE = "storage-root"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW


def fail(message):
    raise RuntimeError(message)


def child(parent, name):
    if not name or name in (".", "..") or "/" in name:
        fail("Invalid path component")
    return "/proc/self/fd/%d/%s" % (parent, name)


def same(a, b):
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def acl(path):
    tool = next((p for p in ("/usr/bin/getfacl", "/bin/getfacl",
                              "/usr/local/bin/getfacl") if os.path.isfile(p)), None)
    if not tool:
        fail("Cannot validate private directory ACLs: getfacl is unavailable")
    path = path.replace("/proc/self/", "/proc/%d/" % os.getpid(), 1)
    seen = {}
    for line in subprocess.check_output([tool, path]).splitlines():
        line = line.strip()
        if not line or line.startswith(b"#"):
            continue
        entry, separator, permissions = line.partition(b"::")
        if (not separator or entry not in (b"user", b"group", b"other") or entry in seen or
                len(permissions) != 3 or permissions[0:1] not in (b"r", b"-") or
                permissions[1:2] not in (b"w", b"-") or permissions[2:3] not in (b"x", b"-")):
            fail("Extended or default ACL on private directory: " + path)
        seen[entry] = permissions
    if set(seen) != set((b"user", b"group", b"other")):
        fail("Incomplete ACL on private directory: " + path)
    mode = stat.S_IMODE(os.stat(path).st_mode)
    for entry, shift in ((b"user", 6), (b"group", 3), (b"other", 0)):
        bits = (mode >> shift) & 7
        expected = ((b"r" if bits & 4 else b"-") +
                    (b"w" if bits & 2 else b"-") +
                    (b"x" if bits & 1 else b"-"))
        if seen[entry] != expected:
            fail("ACL does not match directory permissions: " + path)


def directory(path, uid, mode, gid=None):
    fd = os.open(path, DIR_FLAGS)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or
                (gid is not None and info.st_gid != gid) or
                stat.S_IMODE(info.st_mode) != mode):
            fail("Unsafe directory: " + path)
        acl(path)
        after = os.lstat(path)
        if (not same(info, after) or info.st_uid != after.st_uid or
                info.st_gid != after.st_gid or info.st_mode != after.st_mode):
            fail("Directory replaced during validation: " + path)
        return fd
    except Exception:
        os.close(fd)
        raise


def decoded_mount_path(path):
    value = re.sub(r"\\([0-7]{3})",
                   lambda match: chr(int(match.group(1), 8)), path)
    return value if isinstance(value, type(u"")) else value.decode("utf-8")


def mounted_volume(path):
    if not os.path.isabs(path):
        fail("Selected storage path must be absolute")
    supplied = os.lstat(path.rstrip("/") or "/")
    if not stat.S_ISDIR(supplied.st_mode):
        fail("Selected storage root is not a real directory")
    path = os.path.realpath(path)
    if not same(supplied, os.stat(path)):
        fail("Selected storage root changed while resolving its alias")
    best = None
    with open("/proc/mounts", "r") as stream:
        for line in stream:
            fields = line.split()
            if len(fields) < 4:
                continue
            mount = os.path.realpath(decoded_mount_path(fields[1]))
            if path == mount or path.startswith(mount.rstrip("/") + "/"):
                if best is None or len(mount) > len(best[0]):
                    best = (mount, fields[3].split(","))
    if best is None or best[0] == "/" or "rw" not in best[1]:
        fail("Selected storage is not on a writable mounted filesystem: " + path)
    if os.stat(best[0]).st_dev != os.stat(path).st_dev:
        fail("Selected storage is not on its mounted filesystem: " + path)
    return path


def reject_mounts(path):
    path = os.path.realpath(path)
    with open("/proc/mounts", "r") as stream:
        for line in stream:
            fields = line.split()
            if len(fields) < 2:
                continue
            mount = os.path.realpath(decoded_mount_path(fields[1]))
            if mount.startswith(path.rstrip("/") + "/"):
                fail("Unexpected mount in scoped package tree: " + mount)


def open_data_at(path):
    path = mounted_volume(path)
    parent_path, name = os.path.split(path.rstrip("/"))
    if not name:
        fail("Storage root cannot be a filesystem root")
    parent = os.open(parent_path, DIR_FLAGS)
    try:
        fd = directory(child(parent, name), 0, 0o711, 0)
        if os.fstat(fd).st_dev != os.fstat(parent).st_dev:
            os.close(fd)
            fail("Package storage is on a different device")
        reject_mounts(path)
        return fd
    finally:
        os.close(parent)


def open_parent(path):
    parent = os.path.realpath(os.path.dirname(path.rstrip("/")))
    mounted_volume(parent)
    return os.open(parent, DIR_FLAGS)


def data_identity(fd):
    info = os.fstat(fd)
    return ("%d %d\n" % (info.st_dev, info.st_ino)).encode("ascii")


def check_data_identity(state, data):
    if read_private(child(state, "storage-identity"), 0) != data_identity(data):
        fail("Package storage identity does not match protected state")


def read_private(path, uid):
    fd = os.open(path, READ_FLAGS)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or
                info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 1024 * 1024):
            fail("Unsafe control file: " + path)
        chunks = []
        size = 0
        while True:
            chunk = os.read(fd, 1024 * 1024 + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > 1024 * 1024:
                fail("Control file too large: " + path)
        after = os.fstat(fd)
        if (not same(info, after) or info.st_size != after.st_size or
                info.st_mtime != after.st_mtime or info.st_ctime != after.st_ctime or
                not same(info, os.lstat(path))):
            fail("Control file changed while reading: " + path)
        return b"".join(chunks)
    finally:
        os.close(fd)


def marker_path(state, name):
    path = child(state, name)
    if not os.path.lexists(path):
        return None
    raw = read_private(path, 0)
    if not raw.endswith(b"\n") or raw.count(b"\n") != 1 or b"\x00" in raw:
        fail("Invalid retained storage path: " + name)
    value = raw[:-1].decode("utf-8")
    if not os.path.isabs(value):
        fail("Invalid retained storage path: " + name)
    return value


def pointer_path(state):
    raw = read_private(child(state, ROOT_FILE), 0)
    if (not raw.endswith(b"\n") or raw.count(b"\n") != 1 or
            len(raw) > 4097 or not raw[:-1]):
        fail("Invalid storage-root pointer")
    value = raw[:-1].decode("utf-8")
    if (not os.path.isabs(value) or
            any(ord(char) < 32 or ord(char) == 127 for char in value)):
        fail("Storage-root pointer must contain one absolute path")
    return value


def same_root(left, right):
    return os.path.realpath(left) == os.path.realpath(right)


def check_markers(state, path, require_identity=False):
    retained = marker_path(state, "data-path")
    if retained is not None and not same_root(retained, path):
        fail("Storage-root conflicts with retained data path")
    identity = child(state, "storage-identity")
    if os.path.lexists(identity):
        data = open_data_at(path)
        try:
            check_data_identity(state, data)
        finally:
            os.close(data)
    elif require_identity:
        fail("Missing protected storage identity")


def resolve_root(state=None):
    close_state = state is None
    if close_state:
        state = os.open(STATE, DIR_FLAGS)
    try:
        if os.path.lexists(child(state, ROOT_FILE)):
            path = pointer_path(state)
        else:
            path = FALLBACK
            retained = marker_path(state, "data-path")
            if retained is not None and not same_root(retained, path):
                fail("Storage-root pointer is missing; retained data is elsewhere")
            if (os.path.lexists(child(state, "storage-identity")) and
                    not os.path.isdir(path)):
                fail("Storage-root pointer is missing; retained storage is elsewhere")
        check_markers(state, path)
        mounted_volume(path)
        return path
    finally:
        if close_state:
            os.close(state)


def write_pointer(state, path):
    if not isinstance(path, type(u"")):
        path = path.decode("utf-8")
    encoded = path.encode("utf-8")
    if (not os.path.isabs(path) or len(encoded) > 4096 or
            any(ord(char) < 32 or ord(char) == 127 for char in path)):
        fail("Invalid storage root")
    mounted_volume(path)
    check_markers(state, path)
    pointer = child(state, ROOT_FILE)
    if os.path.lexists(pointer):
        if not same_root(pointer_path(state), path):
            fail("Existing storage-root pointer selects a different root")
        return
    temporary = child(state, ".storage-root.new")
    if os.path.lexists(temporary):
        fail("Incomplete storage-root update exists")
    fd = os.open(temporary, CREATE_FLAGS, 0o600)
    try:
        os.fchown(fd, 0, 0)
        contents = encoded + b"\n"
        offset = 0
        while offset < len(contents):
            offset += os.write(fd, contents[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(temporary, pointer)
        os.unlink(temporary)
        os.fsync(state)
    except Exception:
        if os.path.lexists(temporary):
            os.unlink(temporary)
        raise


def initialize_pointer(state):
    if os.path.lexists(child(state, ROOT_FILE)):
        path = pointer_path(state)
        check_markers(state, path)
        mounted_volume(path)
        return path
    path = FALLBACK
    check_markers(state, path)
    if not os.path.isdir(path):
        if (os.path.lexists(child(state, "data-path")) or
                os.path.lexists(child(state, "storage-identity"))):
            fail("Retained fallback storage is missing")
        return path
    if (marker_path(state, "data-path") is None or
            not os.path.lexists(child(state, "storage-identity"))):
        fail("Fallback storage exists without protected identity; initialize it explicitly")
    write_pointer(state, path)
    return path


def adopt_root(path):
    if os.geteuid() != 0:
        fail("Storage pointer adoption must run as root")
    state = directory(STATE, 0, 0o700, 0)
    try:
        mounted_volume(path)
        if marker_path(state, "data-path") is None:
            fail("Missing retained data path")
        check_markers(state, path, require_identity=True)
        write_pointer(state, path)
    finally:
        os.close(state)


def validate():
    if os.geteuid() != 0:
        fail("Storage validation must run as root")
    account = pwd.getpwnam("amuled-svc")
    state = directory(STATE, 0, 0o700, 0)
    try:
        if (os.path.lexists(child(state, "storage-migration-incomplete")) or
                os.path.lexists(child(state, "storage-fallback-migration-incomplete"))):
            fail("Storage migration is incomplete")
        if read_private(child(state, "identity"), 0) != (
                "%d %d\n" % (account.pw_uid, account.pw_gid)).encode("ascii"):
            fail("Service identity does not match retained state")
        path = resolve_root(state)
        if marker_path(state, "data-path") is None:
            fail("Missing retained data path")
        if not os.path.lexists(child(state, "storage-identity")):
            fail("Missing protected storage identity")
        data = open_data_at(path)
        try:
            for name in ("config", "home", "logs", "Temp", "Incoming"):
                fd = directory(child(data, name), account.pw_uid, 0o700, account.pw_gid)
                try:
                    if os.fstat(fd).st_dev != os.fstat(data).st_dev:
                        fail("Package directory is on a different device: " + name)
                    if name == "config":
                        conf = os.open(child(fd, "amule.conf"), READ_FLAGS)
                        try:
                            info = os.fstat(conf)
                            if (not stat.S_ISREG(info.st_mode) or info.st_uid != account.pw_uid or
                                    info.st_gid != account.pw_gid or info.st_mode & 0o077 or
                                    info.st_nlink != 1 or
                                    not same(info, os.lstat(child(fd, "amule.conf")))):
                                fail("Unsafe daemon configuration")
                        finally:
                            os.close(conf)
                finally:
                    os.close(fd)
            fd = directory(child(data, "backups"), 0, 0o700, 0)
            try:
                if os.fstat(fd).st_dev != os.fstat(data).st_dev:
                    fail("Backups are on a different device")
            finally:
                os.close(fd)
            if not same(os.fstat(data), os.stat(path)):
                fail("Package storage was substituted during validation")
        finally:
            os.close(data)
    finally:
        os.close(state)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["check"]:
            validate()
        elif sys.argv[1:] == ["root"]:
            validate()
            path = resolve_root()
            if sys.version_info[0] < 3:
                sys.stdout.write(path.encode("utf-8") + "\n")
            else:
                sys.stdout.write(path + "\n")
        elif len(sys.argv) == 3 and sys.argv[1] == "adopt":
            adopt_root(sys.argv[2])
        else:
            fail("Usage: storage.py {check|root|adopt ABSOLUTE_ROOT}")
    except (OSError, IOError, KeyError, RuntimeError, UnicodeError,
            subprocess.CalledProcessError) as error:
        message = u"Storage validation failed: %s" % error
        if sys.version_info[0] < 3:
            sys.stderr.write(message.encode("utf-8") + "\n")
        else:
            sys.stderr.write(message + "\n")
        sys.exit(1)
