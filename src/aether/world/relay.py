#!/usr/bin/python3 -I
"""The G16 end of the SSH transport (M45): pump bytes between ssh and the world's loopback port.

Meant to be the forced command of a dedicated key (``command="…/relay.py",restrict``), so that key can reach
the world's socket and nothing else. Standard library only; takes no arguments from the client
(``SSH_ORIGINAL_COMMAND`` is ignored). The port comes from ``AETHER_WORLD_PORT`` in the server's own
environment, or the default.
"""

import os
import socket
import sys
import threading

PORT = 7471


def main() -> int:
    port = int(os.environ.get("AETHER_WORLD_PORT", PORT))
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    except OSError:
        return 3  # no world: the client sees the connection end
    sock.settimeout(None)
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer

    def up():
        try:
            while True:
                data = stdin.read1(65536)
                if not data:
                    break
                sock.sendall(data)
        except OSError:
            pass
        finally:
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    threading.Thread(target=up, daemon=True).start()
    try:
        while True:
            data = sock.recv(65536)
            if not data:
                break
            stdout.write(data)
            stdout.flush()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
