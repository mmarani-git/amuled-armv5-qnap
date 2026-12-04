"""Run only inside the network-isolated WSL emulator container.

Read a disposable test password from stdin; never pass it in process arguments.
The caller supplies an isolated /test directory and the mounted binaries.
"""
import os
import select
import signal
import subprocess
import sys
import time

password = sys.stdin.readline().rstrip("\r\n")
if not password:
    raise SystemExit("No test password supplied")

qemu = [
    "qemu-arm", "-cpu", "arm926", "-L", "/sdk",
    "-E", "HOME=/test/home", "-E", "TMPDIR=/test/home", "-E", "LC_ALL=C",
    "-E", "LD_LIBRARY_PATH=/runtime/lib:/atomic:/nasgcc:/sdk/lib:/sdk/usr/lib",
    "/app/amuled", "--config-dir=/test/config",
]
os.makedirs("/test/config", exist_ok=True)
os.makedirs("/test/data/Temp", exist_ok=True)
os.makedirs("/test/data/Incoming", exist_ok=True)
with open("/test/config/amule.conf", "w", encoding="ascii") as config:
    config.write("""[eMule]
Address=127.0.0.1
Port=4662
UDPPort=4672
UDPEnable=0
Autoconnect=0
ConnectToED2K=0
ConnectToKad=0
Serverlist=0
AddServerListFromServer=0
AddServerListFromClient=0
UPnPEnabled=0
TempDir=/test/data/Temp
IncomingDir=/test/data/Incoming

[ExternalConnect]
AcceptExternalConnections=0
ECAddress=127.0.0.1
ECPort=48072
UPnPECEnabled=0
""")
setup = subprocess.run(qemu + ["--set-ec-pass-stdin"], input=password + "\n",
                       text=True, capture_output=True, timeout=30)
if setup.returncode:
    print(setup.stdout, setup.stderr, file=sys.stderr)
    raise SystemExit("EC setup failed")

server = subprocess.Popen(qemu + ["--log-stdout", "--disable-fatal"],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          bufsize=0)


def bound_sockets(table_paths, ports):
    found = {port: [] for port in ports}
    for path in table_paths:
        try:
            with open(path, encoding="ascii") as table:
                next(table)
                for line in table:
                    fields = line.split()
                    local = fields[1]
                    address, port_text = local.split(":")
                    port = int(port_text, 16)
                    if port in found:
                        found[port].append((path.rsplit("/", 1)[-1], address))
        except FileNotFoundError:
            continue
    return found


try:
    deadline = time.monotonic() + 30
    startup = b""
    while b"ECServer) listening on 127.0.0.1:48072" not in startup:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([server.stdout], [], [], remaining)[0]:
            raise RuntimeError("Daemon did not report its loopback EC listener:\n" +
                               startup.decode(errors="replace"))
        chunk = os.read(server.stdout.fileno(), 4096)
        if not chunk:
            raise RuntimeError("Daemon exited before the EC listener was ready")
        startup += chunk

    tcp_tables = ["/proc/net/tcp", "/proc/net/tcp6"]
    udp_tables = ["/proc/net/udp", "/proc/net/udp6"]
    socket_deadline = time.monotonic() + 10
    while time.monotonic() < socket_deadline:
        tcp = bound_sockets(tcp_tables, {4662, 48072})
        if tcp[4662] and tcp[48072]:
            break
        time.sleep(0.1)
    if not tcp[4662] or not tcp[48072]:
        raise RuntimeError(f"TCP listeners were not found: {tcp}")
    loopback = {
        "tcp": {"0100007F"},
        "tcp6": {"00000000000000000000000001000000"},
        "udp": {"0100007F"},
        "udp6": {"00000000000000000000000001000000"},
    }
    for port, listeners in tcp.items():
        for table, address in listeners:
            if address not in loopback[table]:
                raise RuntimeError(f"TCP port {port} is not loopback-only: {table} {address}")
    udp = bound_sockets(udp_tables, {4665, 4672})
    for table, address in udp[4665]:
        if address not in loopback[table]:
            raise RuntimeError(f"Server UDP port is not loopback-only: {table} {address}")
    if udp[4672]:
        raise RuntimeError(f"Client UDP is enabled unexpectedly: {udp[4672]}")
    print("P2P TCP and server UDP are loopback-only; client UDP is disabled")

    command = ["/client/amulecmd", "--host=127.0.0.1", "--port=48072",
               "--config-file=/test/remote.conf", "--password-stdin", "--command=status"]
    for label, credential in [("wrong", password + "-wrong"), ("correct", password)]:
        result = subprocess.run(command, input=credential + "\n", text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=30, env={"HOME": "/test/home", "LC_ALL": "C"})
        print(f"{label} password: exit {result.returncode}")
        print(result.stdout)
        if label == "wrong" and ("Access denied" not in result.stdout or
                                  "Succeeded! Connection established" in result.stdout):
            raise RuntimeError("Wrong password was not explicitly rejected")
        if label == "correct" and "Succeeded! Connection established" not in result.stdout:
            raise RuntimeError("Correct password did not establish an EC connection")
        status = result.stdout.lower()
        if label == "correct" and (
                "ed2k: not connected" not in status or "kad: not running" not in status):
            raise RuntimeError("Status did not report both networks inactive")
finally:
    if server.poll() is None:
        server.send_signal(signal.SIGINT)
    try:
        output, _ = server.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
        output, _ = server.communicate()
    print("Daemon shutdown output:")
    shutdown = output.decode(errors="replace")
    print(shutdown)
    if "aMule shutdown completed." not in shutdown:
        raise RuntimeError("Daemon did not report a clean shutdown")
