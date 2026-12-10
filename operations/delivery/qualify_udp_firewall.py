"""Qualify a candidate firewall's UDP return traffic in a private network namespace.

Invoke through sudo unshare --net --fork. The candidate rules are loaded only
inside that disposable namespace; host firewall and routing state stay intact.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
from pathlib import Path


def receive(channel: socket.socket, expected: bytes) -> bool:
    try:
        (payload, _) = channel.recvfrom(4096)
    except (TimeoutError, ConnectionRefusedError):
        return False

    return (payload == expected)


def returned_datagram(peer_port: int, local_port: int) -> dict:
    payload = secrets.token_bytes(16)

    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client,
    ):
        peer.bind(("127.0.0.1", peer_port))
        client.bind(("127.0.0.1", local_port))
        peer.settimeout(0.5)
        client.settimeout(0.5)
        client.connect(peer.getsockname())
        client.send(payload)
        request_received = receive(peer, payload)

        if request_received:
            peer.sendto(payload, client.getsockname())

        return {
            "source_port": local_port,
            "request_received": request_received,
            "reply_received": receive(client, payload),
        }


def new_datagram(sender_port: int, listener_port: int) -> bool:
    payload = secrets.token_bytes(16)

    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener,
    ):
        sender.bind(("127.0.0.1", sender_port))
        listener.bind(("127.0.0.1", listener_port))
        listener.settimeout(0.5)
        sender.sendto(payload, listener.getsockname())

        return receive(listener, payload)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--rules", type=Path, required=True)
    parser.add_argument("--reply-port", type=int, required=True)
    parser.add_argument("--allowed-port", type=int, required=True)
    parser.add_argument("--denied-port", type=int, required=True)
    parser.add_argument("--peer-port", type=int, required=True)
    options = parser.parse_args()

    if os.stat("/proc/self/ns/net").st_ino == os.stat("/proc/1/ns/net").st_ino:
        parser.error("Refusing the host network namespace; invoke with sudo unshare --net --fork")

    ports = [options.reply_port, options.allowed_port, options.denied_port, options.peer_port, options.peer_port + 1]

    if not (all((1024 <= port <= 65535) for port in ports) and (len(set(ports)) == len(ports))):
        parser.error("The five fixture ports must be distinct unprivileged UDP ports")

    subprocess.run(["/usr/sbin/ip", "link", "set", "lo", "up"], check=True, timeout=3)
    subprocess.run(["/usr/sbin/nft", "-f", str(options.rules)], check=True, timeout=3)
    returned = returned_datagram(options.peer_port, options.reply_port)
    new_allowed = new_datagram(options.peer_port + 1, options.allowed_port)
    new_denied = new_datagram(options.peer_port + 1, options.denied_port)
    passed = returned["request_received"] and returned["reply_received"] and new_allowed and (not new_denied)

    print(
        json.dumps(
            {
                "passed": passed,
                "return_traffic": returned,
                "new_allowed_port_received": new_allowed,
                "new_denied_port_received": new_denied,
            },
            sort_keys=True,
        )
    )

    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
