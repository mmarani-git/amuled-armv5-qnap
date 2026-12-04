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

ACCOUNT = "amuled-svc"
STATE = "/mnt/HDA_ROOT/.config/aMuleTS212"
RUNTIME = "/mnt/HDA_ROOT/.config/aMuleTS212-runtime"
BASE = "/mnt/HDA_ROOT/.qpkg/aMuleTS212"
DATA_NAME = ".amuled-ts212-data"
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


def existing_data_path(contents):
    section = None
    paths = []
    for line in contents.splitlines():
        line = line.strip()
        if line.startswith(b"[") and line.endswith(b"]"):
            section = line[1:-1]
        key, separator, value = line.partition(b"=")
        if section == b"eMule" and separator and key == b"TempDir":
            paths.append(value.rstrip(b"/"))
    if len(paths) != 1 or not paths[0].startswith(b"/"):
        fail("Cannot determine the existing data directory")
    return os.path.dirname(paths[0])


def reuse(state, account):
    runtime = open_dir(RUNTIME, account.pw_uid)
    try:
        config = open_dir(child(runtime, "config"), account.pw_uid)
        try:
            home = open_dir(child(runtime, "home"), account.pw_uid)
            os.close(home)
            contents = read_file(child(config, "amule.conf"), account.pw_uid)
            updated = set_ec_address(contents)
            data_file = child(state, "data-path")
            if os.path.lexists(data_file):
                data = read_file(data_file, 0).strip()
            else:
                data = existing_data_path(contents)
            if not data.startswith(b"/") or b"\n" in data or b"\r" in data:
                fail("Invalid retained data directory")
            data_dir = open_dir(data, account.pw_uid)
            os.close(data_dir)
            if not os.path.lexists(data_file):
                create_file(data_file, data + b"\n")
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
        os.close(runtime)
    print("Retained configuration and data; EC listens on all IPv4 interfaces.")


def data_volume(public):
    public = os.path.realpath(public)
    volume = os.path.dirname(public)
    if (not os.path.isdir(public) or "\n" in volume or "\r" in volume or
            not volume.startswith("/share/") or
            volume == "/share"):
        fail("Cannot determine a data volume from the Public share")
    return volume


def fresh(state, account, public):
    volume = data_volume(public)
    volume_fd = os.open(volume, DIR_FLAGS)
    try:
        os.mkdir(child(volume_fd, DATA_NAME), 0o700)
        data_fd = os.open(child(volume_fd, DATA_NAME), DIR_FLAGS)
        try:
            for name in ("Temp", "Incoming"):
                os.mkdir(child(data_fd, name), 0o700)
                directory = os.open(child(data_fd, name), DIR_FLAGS)
                try:
                    os.fchown(directory, account.pw_uid, account.pw_gid)
                finally:
                    os.close(directory)
            os.fchown(data_fd, account.pw_uid, account.pw_gid)
            actual = os.stat(child(volume_fd, DATA_NAME))
            opened = os.fstat(data_fd)
            if (actual.st_dev, actual.st_ino) != (opened.st_dev, opened.st_ino):
                fail("Data directory was replaced during installation")
        finally:
            os.close(data_fd)
    finally:
        os.close(volume_fd)
    data = volume + "/" + DATA_NAME
    os.mkdir(RUNTIME, 0o700)
    runtime = os.open(RUNTIME, DIR_FLAGS)
    try:
        for name in ("config", "home"):
            os.mkdir(child(runtime, name), 0o700)
            directory = os.open(child(runtime, name), DIR_FLAGS)
            try:
                os.fchown(directory, account.pw_uid, account.pw_gid)
            finally:
                os.close(directory)
        os.fchown(runtime, account.pw_uid, account.pw_gid)
    finally:
        os.close(runtime)
    data_bytes = data if isinstance(data, bytes) else data.encode("utf-8")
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
    config_dir = open_dir(RUNTIME + "/config", account.pw_uid)
    try:
        create_file(child(config_dir, "amule.conf"), config,
                    account.pw_uid, account.pw_gid)
    finally:
        os.close(config_dir)
    create_file(child(state, "data-path"), data_bytes + b"\n")
    password = binascii.hexlify(os.urandom(32))
    create_file(child(state, "ec-password"), password + b"\n")
    env = os.environ.copy()
    env["HOME"] = RUNTIME + "/home"
    env["LD_LIBRARY_PATH"] = BASE + "/lib"
    env["AMULE_CURL_CA_BUNDLE"] = BASE + "/certs/ca-certificates.crt"
    process = subprocess.Popen(
        [BASE + "/bin/run-as-amuled", BASE + "/bin/amuled",
         "--config-dir=" + RUNTIME + "/config", "--set-ec-pass-stdin"],
        stdin=subprocess.PIPE, env=env)
    process.communicate(password + b"\n")
    if process.returncode:
        fail("Cannot initialize the EC password")
    print("Created fresh daemon configuration and an EC password.")


def main(public):
    if os.geteuid() != 0:
        fail("State setup must run as root")
    retained = os.path.lexists(STATE)
    if retained != os.path.lexists(RUNTIME):
        fail("Partial retained state exists; inspect it before reinstalling")
    account = ensure_account(retained)
    if not retained:
        os.mkdir(STATE, 0o700)
    state = open_dir(STATE, 0)
    try:
        save_identity(state, account)
        if retained:
            reuse(state, account)
        else:
            fresh(state, account, public)
    finally:
        os.close(state)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            fail("Usage: setup-state.py PUBLIC_SHARE")
        main(sys.argv[1])
    except (OSError, IOError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        print("QPKG state setup failed: %s" % error, file=sys.stderr)
        sys.exit(1)
