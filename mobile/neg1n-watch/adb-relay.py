#!/usr/bin/env python3
"""adb-relay.py <host> <port> — forward 127.0.0.1:<free port> to host:port.

Ix's adb server cannot open LAN connections (macOS Local Network privacy;
a bare CLI binary never prompts and cannot be granted in System Settings),
while python3 from the same shell can. install-wear.sh points adb at this
relay instead. Prints the bound port on its first line, then serves until
killed.
"""
import socket
import sys
import threading

host, rport = sys.argv[1], int(sys.argv[2])


def pipe(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


srv = socket.socket()
srv.bind(("127.0.0.1", 0))
srv.listen()
print(srv.getsockname()[1], flush=True)
while True:
    client, _ = srv.accept()
    try:
        upstream = socket.create_connection((host, rport), timeout=10)
        upstream.settimeout(None)
    except OSError as e:
        print(f"relay: {host}:{rport}: {e}", file=sys.stderr, flush=True)
        client.close()
        continue
    threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
    threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
