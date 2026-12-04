#!/usr/bin/env python
"""Verify that the daemon owns the expected IPv4 EC listening socket."""

from __future__ import print_function

import errno
import os
import sys

if len(sys.argv) != 2 or not sys.argv[1].isdigit():
    sys.exit(2)

pid = sys.argv[1]
try:
    sockets = set()
    directory = "/proc/%s/fd" % pid
    for fd in os.listdir(directory):
        try:
            target = os.readlink(directory + "/" + fd)
            if target.startswith("socket:[") and target.endswith("]"):
                sockets.add(target[8:-1])
        except OSError as error:
            if error.errno != errno.ENOENT:
                raise
    with open("/proc/net/tcp") as table:
        for line in table:
            fields = line.split()
            if (len(fields) > 9 and fields[1] == "00000000:BBC8" and
                    fields[3] == "0A" and fields[9] in sockets):
                sys.exit(0)
except (OSError, IOError) as error:
    if error.errno not in (errno.ENOENT, errno.ESRCH):
        print("Cannot inspect EC listener: %s" % error, file=sys.stderr)
        sys.exit(2)
sys.exit(1)
