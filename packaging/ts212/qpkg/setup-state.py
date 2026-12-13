#!/usr/bin/env python
"""Initialize or reuse the protected state of the experimental QPKG."""

from __future__ import print_function

import binascii
import grp
import os
import pwd
import stat
import subprocess
import sys

import storage

ACCOUNT = "amuled-svc"
STATE = "/mnt/HDA_ROOT/.config/aMuleTS212"
BASE = "/mnt/HDA_ROOT/.qpkg/aMuleTS212"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW


def fail(message):
    raise RuntimeError(message)


def child(fd, name):
    return "/proc/self/fd/%d/%s" % (fd, name)


def open_dir(path, uid):
    fd = os.open(path, DIR_FLAGS)
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        os.close(fd)
        fail("Unsafe directory: %s" % path)
    return fd


def create_file(path, contents, uid=0, gid=0):
    fd = os.open(path, CREATE_FLAGS, 0o600)
    try:
        os.fchown(fd, uid, gid)
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        if fd != -1:
            os.close(fd)


def read_file(path, uid):
    fd = os.open(path, READ_FLAGS)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or
                info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 1024 * 1024):
            fail("Unsafe file: %s" % path)
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            contents = stream.read(1024 * 1024 + 1)
            if len(contents) > 1024 * 1024:
                fail("File grew beyond the permitted size: %s" % path)
            return contents
    finally:
        if fd != -1:
            os.close(fd)


def ensure_account(retained):
    users = pwd.getpwall()
    groups = grp.getgrall()
    named_users = [user for user in users if user.pw_name == ACCOUNT]
    named_groups = [group for group in groups if group.gr_name == ACCOUNT]
    if not named_users and not named_groups:
        if retained:
            fail("Retained state exists but its service account is missing")
        used_uids = set(user.pw_uid for user in users)
        used_gids = set(group.gr_gid for group in groups)
        available = [value for value in range(600, 65534)
                     if value not in used_uids and value not in used_gids]
        if not available:
            fail("No unused service UID and GID are available")
        value = str(available[0])
        subprocess.check_call(["/bin/addgroup", "-g", value, ACCOUNT])
        subprocess.check_call(["/bin/adduser", "-u", value, "-G", ACCOUNT,
                               "-s", "/bin/false", "-H", "-D", ACCOUNT])
        subprocess.check_call(["/usr/bin/passwd", "-l", ACCOUNT])
        users = pwd.getpwall()
        groups = grp.getgrall()
        named_users = [user for user in users if user.pw_name == ACCOUNT]
        named_groups = [group for group in groups if group.gr_name == ACCOUNT]
    elif not retained:
        fail("Service account already exists without retained package state")
    if len(named_users) != 1 or len(named_groups) != 1:
        fail("Service account or group is ambiguous")
    account, group = named_users[0], named_groups[0]
    if (account.pw_uid == 0 or account.pw_uid >= 65534 or
            account.pw_gid == 0 or account.pw_gid >= 65534 or
            account.pw_gid != group.gr_gid or account.pw_shell != "/bin/false" or
            sum(user.pw_uid == account.pw_uid for user in users) != 1 or
            sum(item.gr_gid == group.gr_gid for item in groups) != 1):
        fail("Service identity has unsafe or conflicting properties")
    return account


def save_identity(state, account):
    value = ("%d %d\n" % (account.pw_uid, account.pw_gid)).encode("ascii")
    path = child(state, "identity")
    if os.path.lexists(path):
        if read_file(path, 0) != value:
            fail("Retained service identity does not match the account")
    else:
        create_file(path, value)
    subprocess.check_call([BASE + "/bin/run-as-amuled", "/bin/true"])


def set_ec_address(contents):
    section = None
    seen = set()
    result = []
    for line in contents.splitlines(True):
        stripped = line.strip()
        if stripped.startswith(b"[") and stripped.endswith(b"]"):
            section = stripped[1:-1]
        key, separator, unused = stripped.partition(b"=")
        if (section == b"ExternalConnect" and separator and
                key in (b"ECAddress", b"ECNetworkInterface")):
            if key in seen:
                fail("Duplicate EC listener setting")
            line = key + b"=\n"
            seen.add(key)
        result.append(line)
    if b"ECAddress" not in seen:
        fail("ECAddress setting not found")
    return b"".join(result)


def reuse(state, account):
    runtime = storage.initialize_pointer(state)
    storage.validate()
    runtime_fd = storage.open_data_at(runtime)
    try:
        config = open_dir(child(runtime_fd, "config"), account.pw_uid)
        try:
            home = open_dir(child(runtime_fd, "home"), account.pw_uid)
            os.close(home)
            contents = read_file(child(config, "amule.conf"), account.pw_uid)
            updated = set_ec_address(contents)
            if updated != contents:
                temp = child(config, "amule.conf.qpkg-update")
                create_file(temp, updated, account.pw_uid, account.pw_gid)
                try:
                    os.rename(temp, child(config, "amule.conf"))
                except Exception:
                    os.unlink(temp)
                    raise
        finally:
            os.close(config)
    finally:
        os.close(runtime_fd)
    print("Retained configuration and data; EC listens on all IPv4 interfaces.")


def check_legacy_config(config, account):
    conf = os.open(child(config, "amule.conf"), READ_FLAGS)
    try:
        info = os.fstat(conf)
        path = child(config, "amule.conf")
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != account.pw_uid or
                info.st_gid != account.pw_gid or info.st_mode & 0o077 or
                info.st_nlink != 1 or not storage.same(info, os.lstat(path))):
            fail("Unsafe retained fallback configuration")
    finally:
        os.close(conf)


def ensure_legacy_directory(root, name, account, uid, gid):
    path = child(root, name)
    if not os.path.lexists(path):
        os.mkdir(path, 0o700)
        fd = os.open(path, DIR_FLAGS)
        try:
            os.fchown(fd, uid, gid)
            os.fchmod(fd, 0o700)
            os.fsync(root)
        finally:
            os.close(fd)
    fd = os.open(path, DIR_FLAGS)
    try:
        info = os.fstat(fd)
        if info.st_dev != os.fstat(root).st_dev:
            fail("Retained fallback directory is on another device: " + name)
        if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, gid, 0o700):
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) not in (
                    (0, 0, 0o700), (account.pw_uid, account.pw_gid, 0o700)):
                fail("Unsafe retained fallback directory: " + name)
            if os.listdir(path):
                fail("Unexpected content in incomplete fallback directory: " + name)
            os.fchown(fd, uid, gid)
            os.fchmod(fd, 0o700)
        storage.acl(path)
        if not storage.same(info, os.lstat(path)):
            fail("Retained fallback directory was replaced: " + name)
    finally:
        os.close(fd)


def upgrade_legacy_fallback(state, account):
    path = storage.FALLBACK
    pointer = child(state, storage.ROOT_FILE)
    if (os.path.lexists(pointer) and
            not storage.same_root(storage.pointer_path(state), path)):
        fail("Existing storage-root pointer selects a different root")
    retained = storage.marker_path(state, "data-path")
    if retained is not None and not storage.same_root(retained, path):
        fail("Retained data marker selects a different root")
    if (os.path.lexists(child(state, "storage-identity")) and
            not os.path.lexists(child(state, "storage-fallback-migration-incomplete"))):
        fail("Protected storage identity exists; refusing legacy fallback adoption")
    storage.mounted_volume(path)
    storage.reject_mounts(path)
    parent = storage.open_parent(path)
    try:
        root = os.open(path, DIR_FLAGS)
        try:
            info = os.fstat(root)
            if info.st_dev != os.fstat(parent).st_dev or not storage.same(
                    info, os.lstat(path)):
                fail("Unsafe or substituted legacy fallback root")
            marker = child(state, "storage-fallback-migration-incomplete")
            marker_exists = os.path.lexists(marker)
            if marker_exists:
                if read_file(marker, 0) != storage.data_identity(root):
                    fail("Legacy fallback changed during initialization")
            else:
                if os.path.lexists(child(state, "storage-identity")):
                    fail("Protected storage identity exists; refusing legacy fallback adoption")
                if (info.st_uid != account.pw_uid or info.st_gid != account.pw_gid or
                        stat.S_IMODE(info.st_mode) != 0o700):
                    fail("Fallback root does not match the retained legacy layout")
                if set(os.listdir("/proc/self/fd/%d" % root)) != set(("config", "home")):
                    fail("Fallback root does not match the retained legacy layout")
                storage.acl(path)
                create_file(marker, storage.data_identity(root))
            if os.path.lexists(child(state, "storage-identity")):
                if read_file(child(state, "storage-identity"), 0) != storage.data_identity(root):
                    fail("Protected storage identity does not match legacy fallback")

            names = set(os.listdir("/proc/self/fd/%d" % root))
            allowed = set(("config", "home", "logs", "Temp", "Incoming", "backups"))
            if not set(("config", "home")).issubset(names) or not names.issubset(allowed):
                fail("Unexpected entries in retained fallback root")
            for name in ("config", "home"):
                directory = storage.directory(child(root, name), account.pw_uid, 0o700,
                                              account.pw_gid)
                try:
                    if os.fstat(directory).st_dev != info.st_dev:
                        fail("Retained fallback directory is on another device: " + name)
                    if name == "config":
                        check_legacy_config(directory, account)
                finally:
                    os.close(directory)
            for name, uid, gid in (("logs", account.pw_uid, account.pw_gid),
                                   ("Temp", account.pw_uid, account.pw_gid),
                                   ("Incoming", account.pw_uid, account.pw_gid),
                                   ("backups", 0, 0)):
                ensure_legacy_directory(root, name, account, uid, gid)

            info = os.fstat(root)
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (
                    account.pw_uid, account.pw_gid, 0o700):
                os.fchown(root, 0, 0)
                os.fchmod(root, 0o711)
            elif (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, 0, 0o700):
                os.fchmod(root, 0o711)
            elif (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, 0, 0o711):
                fail("Legacy fallback root has unsafe ownership or permissions")
            storage.acl(path)
            if os.path.lexists(child(state, "storage-identity")):
                storage.check_data_identity(state, root)
            else:
                create_file(child(state, "storage-identity"), storage.data_identity(root))
            if retained is None:
                create_file(child(state, "data-path"), path.encode("utf-8") + b"\n")
            storage.write_pointer(state, path)
            os.unlink(marker)
            os.fsync(state)
        finally:
            os.close(root)
    finally:
        os.close(parent)
    storage.validate()


def initialize_startup_state(state, account, allow_service_files=False):
    incomplete = child(state, "storage-fallback-migration-incomplete")
    if os.path.lexists(incomplete):
        upgrade_legacy_fallback(state, account)
        return
    if os.path.lexists(child(state, storage.ROOT_FILE)):
        storage.validate()
        return
    retained = storage.marker_path(state, "data-path")
    if retained is not None and not storage.same_root(retained, storage.FALLBACK):
        fail("Storage-root pointer is missing; retained data is elsewhere")
    if os.path.isdir(storage.FALLBACK):
        if os.path.lexists(child(state, "storage-identity")):
            if retained is None:
                data = storage.open_data_at(storage.FALLBACK)
                try:
                    storage.check_data_identity(state, data)
                finally:
                    os.close(data)
                create_file(child(state, "data-path"),
                            storage.FALLBACK.encode("utf-8") + b"\n")
            storage.initialize_pointer(state)
            storage.validate()
            return
        upgrade_legacy_fallback(state, account)
        return
    if retained is not None or os.path.lexists(child(state, "storage-identity")):
        fail("Retained fallback storage is missing")
    if os.path.lexists(child(state, "ec-password")):
        fail("Retained credentials prevent fresh fallback initialization")
    names = os.listdir("/proc/self/fd/%d" % state)
    for name in names:
        if name == "identity":
            continue
        if (allow_service_files and
                ((name.startswith("service.") and name.endswith(".lock")) or
                 (name.startswith("amuled.") and name.endswith(".pid")))):
            continue
        fail("Retained control files prevent fresh fallback initialization")
    fresh(state, account, "")


def fresh(state, account, public):
    for name in ("storage-root", "data-path", "storage-identity", "ec-password",
                 "storage-migration-incomplete", "storage-migration-complete",
                 "storage-fallback-migration-incomplete"):
        if os.path.lexists(child(state, name)):
            fail("Retained state prevents fresh fallback initialization")
    runtime = storage.initialize_pointer(state)
    if runtime != storage.FALLBACK:
        fail("Fresh configuration is only permitted in the system fallback")
    if os.path.lexists(runtime):
        fail("Package storage exists without retained control state")
    parent_path, root_name = os.path.split(runtime.rstrip("/"))
    parent = os.open(parent_path, DIR_FLAGS)
    try:
        storage.mounted_volume(parent_path)
        space = os.fstatvfs(parent)
        if space.f_bavail * space.f_frsize < 64 * 1024 * 1024:
            fail("Insufficient free space for fresh package storage")
        os.mkdir(child(parent, root_name), 0o711)
        data_fd = os.open(child(parent, root_name), DIR_FLAGS)
        try:
            info = os.fstat(data_fd)
            if (info.st_uid != os.geteuid() or info.st_dev != os.fstat(parent).st_dev or
                    not storage.same(info, os.lstat(child(parent, root_name)))):
                fail("Unsafe or substituted package storage")
            os.fchmod(data_fd, 0o711)
            os.fchown(data_fd, 0, 0)
            storage.acl(child(parent, root_name))
            create_file(child(state, "storage-identity"), storage.data_identity(data_fd))
            for name in ("config", "home", "logs", "Temp", "Incoming", "backups"):
                os.mkdir(child(data_fd, name), 0o700)
                directory = os.open(child(data_fd, name), DIR_FLAGS)
                try:
                    os.fchmod(directory, 0o700)
                    if name == "backups":
                        os.fchown(directory, 0, 0)
                    else:
                        os.fchown(directory, account.pw_uid, account.pw_gid)
                finally:
                    os.close(directory)
            actual = os.lstat(child(parent, root_name))
            opened = os.fstat(data_fd)
            if (actual.st_dev, actual.st_ino) != (opened.st_dev, opened.st_ino):
                fail("Data directory was replaced during installation")
        finally:
            os.close(data_fd)
    finally:
        os.close(parent)
    storage.write_pointer(state, runtime)
    data = runtime
    data_bytes = data if isinstance(data, bytes) else data.encode("utf-8")
    create_file(child(state, "data-path"), data_bytes + b"\n")
    config = b"""[eMule]
Port=4662
UDPPort=4672
UDPEnable=1
Autoconnect=1
ConnectToED2K=1
ConnectToKad=1
UPnPEnabled=0
TempDir={data}/Temp
IncomingDir={data}/Incoming

[ExternalConnect]
AcceptExternalConnections=0
ECAddress=
ECPort=48072
UPnPECEnabled=0
ECNetworkInterface=
""".replace(b"{data}", data_bytes)
    data_fd = storage.open_data_at(runtime)
    try:
        config_dir = open_dir(child(data_fd, "config"), account.pw_uid)
    finally:
        os.close(data_fd)
    try:
        create_file(child(config_dir, "amule.conf"), config,
                    account.pw_uid, account.pw_gid)
    finally:
        os.close(config_dir)
    storage.validate()
    password = binascii.hexlify(os.urandom(32))
    create_file(child(state, "ec-password"), password + b"\n")
    env = os.environ.copy()
    env["HOME"] = runtime + "/home"
    env["LD_LIBRARY_PATH"] = BASE + "/lib"
    env["AMULE_CURL_CA_BUNDLE"] = BASE + "/certs/ca-certificates.crt"
    process = subprocess.Popen(
        [BASE + "/bin/run-as-amuled", BASE + "/bin/amuled",
         "--config-dir=" + runtime + "/config", "--set-ec-pass-stdin"],
        stdin=subprocess.PIPE, env=env)
    process.communicate(password + b"\n")
    if process.returncode:
        fail("Cannot initialize the EC password")
    print("Created fresh daemon configuration and an EC password.")


def main(public):
    if os.geteuid() != 0:
        fail("State setup must run as root")
    retained = os.path.lexists(STATE)
    if not retained:
        if os.path.lexists(storage.FALLBACK):
            fail("Package storage exists without retained control state")
    account = ensure_account(retained)
    if not retained:
        os.mkdir(STATE, 0o700)
    state = open_dir(STATE, 0)
    try:
        save_identity(state, account)
        if retained:
            initialize_startup_state(state, account)
            reuse(state, account)
        else:
            fresh(state, account, public)
    finally:
        os.close(state)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 2 and sys.argv[1] == "startup":
            if os.geteuid() != 0:
                fail("Startup storage initialization must run as root")
            state = open_dir(STATE, 0)
            try:
                account = pwd.getpwnam(ACCOUNT)
                expected = ("%d %d\n" % (account.pw_uid, account.pw_gid)).encode("ascii")
                if read_file(child(state, "identity"), 0) != expected:
                    fail("Service identity does not match retained state")
                initialize_startup_state(state, account, allow_service_files=True)
            finally:
                os.close(state)
            sys.exit(0)
        if len(sys.argv) != 2:
            fail("Usage: setup-state.py PUBLIC_SHARE|startup")
        main(sys.argv[1])
    except (OSError, IOError, KeyError, RuntimeError, UnicodeError,
            subprocess.CalledProcessError) as error:
        print("QPKG state setup failed: %s" % error, file=sys.stderr)
        sys.exit(1)
