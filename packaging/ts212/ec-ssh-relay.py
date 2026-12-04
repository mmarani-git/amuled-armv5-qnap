#!/usr/bin/env python3
"""Relay loopback EC connections through ordinary SSH sessions."""

import argparse
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading


REMOTE_COMMAND = (
    "exec /bin/bash -c "
    + shlex.quote(
        "exec 3<>/dev/tcp/127.0.0.1/48072 || exit 1; "
        "cat <&3 & reader=$!; cat >&3; "
        'kill "$reader" 2>/dev/null; wait "$reader" 2>/dev/null'
    )
)


def handle_connection(client, control_path, target):
    with client:
        try:
            process = subprocess.Popen(
                ["ssh", "-S", control_path, "-o", "ControlMaster=no",
                 "-o", "BatchMode=yes", "-T", target, REMOTE_COMMAND],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            )
        except OSError as error:
            print(f"Cannot start SSH session: {error}", file=sys.stderr)
            return

        def send_to_remote():
            try:
                while True:
                    data = client.recv(65536)
                    if not data:
                        break
                    process.stdin.write(data)
                    process.stdin.flush()
            except (OSError, ValueError):
                pass
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass

        sender = threading.Thread(target=send_to_remote, daemon=True)
        sender.start()
        try:
            while True:
                data = os.read(process.stdout.fileno(), 65536)
                if not data:
                    break
                client.sendall(data)
        except OSError as error:
            print(f"EC relay connection ended: {error}", file=sys.stderr)
        finally:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sender.join(timeout=2)
            process.stdout.close()
            if process.poll() is None:
                process.terminate()
            process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True,
                        help="SSH user and NAS host")
    parser.add_argument("--port", type=int, default=48073,
                        help="local loopback listening port (default: 48073)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if not shutil.which("ssh"):
        parser.error("ssh is not installed")
    if args.target.startswith("-") or not args.target:
        parser.error("invalid SSH target")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", args.port))
        listener.listen()
        with tempfile.TemporaryDirectory(prefix="amuled-ec-ssh-") as directory:
            control_path = os.path.join(directory, "control")
            print("Opening SSH session; enter your NAS login password if prompted.",
                  flush=True)
            subprocess.run(
                ["ssh", "-M", "-S", control_path, "-N", "-f",
                 "-o", "ControlPersist=no", args.target],
                check=True,
            )
            try:
                print(f"EC relay listening on 127.0.0.1:{args.port}. "
                      "Press Ctrl-C to stop.", flush=True)
                while True:
                    client, _ = listener.accept()
                    threading.Thread(
                        target=handle_connection,
                        args=(client, control_path, args.target),
                        daemon=True,
                    ).start()
            except KeyboardInterrupt:
                print("\nStopping EC relay.", flush=True)
            finally:
                subprocess.run(
                    ["ssh", "-S", control_path, "-O", "exit", args.target],
                    stdout=subprocess.DEVNULL, check=False,
                )


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"EC relay failed: {error}", file=sys.stderr)
        sys.exit(1)
