#!/usr/bin/env python3
"""Apply TS-212 safety changes to a disposable copy of QDK 2.5.3."""

import pathlib
import sys


def replace_once(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected QDK source in {path} for {old[:80]!r}; refusing to patch")
    path.write_text(text.replace(old, new))


if len(sys.argv) != 2:
    raise SystemExit("usage: patch-qdk.py QDK_COPY")

qdk = pathlib.Path(sys.argv[1])
qbuild = qdk / "bin/qbuild"
for command in (
    "/bin/tar -cvzf tmp.$$/data.tar.gz",
    "/bin/tar -cvzf tmp.$$/${QDK_CONTROL_FILE}.gz",
    "/bin/tar -cf tmp.$$/$QDK_CONTROL_FILE",
):
    replace_once(qbuild, command, command.replace("/bin/tar ", "/bin/tar --owner=0 --group=0 --numeric-owner "))
replace_once(
    qbuild,
    '/bin/tar -xO | /bin/tar -xzv -C \\$_EXTRACT_DIR',
    '/bin/tar -xO | /bin/tar --no-same-owner -xzv -C \\$_EXTRACT_DIR',
)
replace_once(
    qbuild,
    "\t\tqpkg_encrypt $QDK_QPKG_FILE\n",
    '\t\tqpkg_encrypt "$QDK_QPKG_FILE" || err_msg "QPKG checksum failed"\n',
)
replace_once(
    qbuild,
    '''\t/bin/dd if="\\${0}" bs=\\$offset skip=1 | /bin/cat | /bin/dd bs=1024 count=$((($data_len + 1023) / 1024)) of=\\$_EXTRACT_DIR/$QDK_COMPRESS_FILE || exit 1
\t[ -f /usr/local/bin/python ] && /usr/local/bin/python -c "with open('\\$_EXTRACT_DIR/$QDK_COMPRESS_FILE', 'rw+') as f: f.seek($data_len); f.truncate()"
''',
    '''\t[ -x /usr/local/bin/python ] || { echo "Python is required to extract this QPKG." >&2; exit 1; }
\t/usr/local/bin/python - "\\${0}" "\\$offset" "$data_len" "\\$_EXTRACT_DIR/$QDK_COMPRESS_FILE" <<'PYTHON' || exit 1
\timport sys
\tremaining = int(sys.argv[3])
\twith open(sys.argv[1], 'rb') as src, open(sys.argv[4], 'wb') as dst:
\t    src.seek(int(sys.argv[2]))
\t    while remaining:
\t        chunk = src.read(min(remaining, 65536))
\t        if not chunk:
\t            raise IOError('truncated QPKG data')
\t        dst.write(chunk)
\t        remaining -= len(chunk)
\tPYTHON
''',
)
replace_once(
    qbuild,
    '\tfind_base\n\t_EXTRACT_DIR="$extract_dir"\n\t/bin/mkdir -p \\$_EXTRACT_DIR || exit 1\n',
    '''\tQPKG_INSTALL_PATH=/mnt/HDA_ROOT/.qpkg
\tfor dir in /mnt /mnt/HDA_ROOT /mnt/HDA_ROOT/.qpkg /mnt/HDA_ROOT/.config; do
\t\t[ "\\$(/usr/bin/stat -c '%u:%g:%a:%F' "\\$dir")" = '0:0:755:directory' ] || {
\t\t\techo "Unsafe package directory: \\$dir" >&2; exit 1
\t\t}
\tdone
\t_EXTRACT_DIR="$extract_dir"
\t/bin/mkdir -m 700 "\\$_EXTRACT_DIR" || exit 1
\ttrap '/bin/rm -fr "\\$_EXTRACT_DIR"' EXIT
''',
)
replace_once(
    qbuild,
    '''\t( cd \\$_EXTRACT_DIR && /bin/sh ${QDK_INSTALL_SCRIPT##*/} || echo "Installation Abort." )
\t/bin/rm -fr \\$_EXTRACT_DIR && exit $retval
\texit 1
''',
    '''\tstatus=0
\t( cd "\\$_EXTRACT_DIR" && /bin/sh ${QDK_INSTALL_SCRIPT##*/} ) || status=\\$?
\t/bin/rm -fr "\\$_EXTRACT_DIR" || exit 1
\ttrap - EXIT
\t[ "\\$status" -eq 0 ] || exit "\\$status"
\texit $retval
\texit 1
''',
)
qinstall = qdk / "scripts/qinstall.sh"
replace_once(
    qinstall,
    '\n\t\t\t$CMD_TAR xvf "$archive" -C "$root_dir" 2>/dev/null >>$SYS_QPKG_DIR/.list',
    '\n\t\t\t$CMD_TAR --no-same-owner -xvf "$archive" -C "$root_dir" 2>/dev/null >>$SYS_QPKG_DIR/.list',
)
replace_once(
    qinstall,
    '''\tif [ -f $SYS_QPKG_DIR/.list ]; then
\t\t$CMD_SORT -r $SYS_QPKG_DIR/.list > $SYS_QPKG_DIR/.oldlist
\t\t$CMD_RM $SYS_QPKG_DIR/.list
\tfi

\tadd_config_prefix

\tsource package_routines

\t# Package specific routines as defined in package_routines.
\tcall_defined_routine pkg_init
''',
    '''\tsource package_routines
\tcall_defined_routine pkg_init

\tif [ -f $SYS_QPKG_DIR/.list ]; then
\t\t$CMD_SORT -r $SYS_QPKG_DIR/.list > $SYS_QPKG_DIR/.oldlist
\t\t$CMD_RM $SYS_QPKG_DIR/.list
\tfi

\tadd_config_prefix
''',
)
replace_once(
    qinstall,
    '''\t\t$SYS_INIT_DIR/$QPKG_SERVICE_PROGRAM start
\t\t$CMD_SLEEP 5
''',
    '''\t\t$SYS_INIT_DIR/$QPKG_SERVICE_PROGRAM start || return 1
\t\t$CMD_SLEEP 5
''',
)
replace_once(
    qinstall,
    '''\t\tstart_service || disable_qpkg
''',
    '''\t\tstart_service || { disable_qpkg; err_log "aMuleTS212 failed to start."; }
''',
)
replace_once(
    qinstall,
    '''\t$SYS_INIT_DIR/$QPKG_SERVICE_PROGRAM stop
\t$SYS_INIT_DIR/$QPKG_SERVICE_PROGRAM remove
''',
    '''\t$SYS_INIT_DIR/$QPKG_SERVICE_PROGRAM stop || exit 1
\t$SYS_INIT_DIR/$QPKG_SERVICE_PROGRAM remove || exit 1
''',
)
replace_once(
    qinstall,
    '''if which rsync >/dev/null 2>&1; then
\t$CMD_MKDIR -p /tmp/qpkg_blankdir
\trsync -a --delete /tmp/qpkg_blankdir "$SYS_QPKG_DIR"
\t$CMD_RM -fr "$SYS_QPKG_DIR"
fi
''',
    "",
)
