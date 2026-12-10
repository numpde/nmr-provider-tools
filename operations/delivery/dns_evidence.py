"""Filter DNS wire evidence without retaining other hostnames or payloads.

Packet observations do not prove socket delivery or identify a CONNECT caller.
The authenticated host bundle supplies the existing DNS wire decoder.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import struct
from dataclasses import dataclass, field
from typing import BinaryIO, TextIO
from collections.abc import Iterator
from threading import Event


@dataclass(frozen=True)
class Datagram:
    source: str
    source_port: int
    destination: str
    destination_port: int
    payload: bytes

    @property
    def flow(self) -> tuple[str, int, str, int]:
        return (self.source, self.source_port, self.destination, self.destination_port)

    @property
    def reverse(self) -> tuple[str, int, str, int]:
        return (self.destination, self.destination_port, self.source, self.source_port)


def ipv4_datagram(packet: bytes, *, quoted: bool = False) -> Datagram | None:
    """Reject incomplete/fragmented evidence instead of inferring a lost reply."""

    if (len(packet) < 20) or ((packet[0] >> 4) != 4):
        raise ValueError("Cannot decode DNS evidence: an IPv4 header is missing")

    header_bytes = (packet[0] & 15) * 4
    total_bytes = int.from_bytes(packet[2:4], "big")

    if (header_bytes < 20) or (total_bytes < header_bytes) or (len(packet) < header_bytes):
        raise ValueError("Cannot decode DNS evidence: IPv4 lengths disagree")

    if int.from_bytes(packet[6:8], "big") & 0x3FFF:
        raise ValueError("Cannot classify DNS evidence: fragmented IPv4 needs reassembly")

    if (not quoted) and (len(packet) < total_bytes):
        raise ValueError("Cannot classify DNS evidence: the IPv4 packet is truncated")

    if packet[9] != 17:
        return None

    if len(packet) < (header_bytes + 8):
        raise ValueError("Cannot decode DNS evidence: the UDP header is truncated")

    (source_port, destination_port, udp_bytes, _) = struct.unpack_from("!HHHH", packet, header_bytes)

    if (udp_bytes < 8) or ((not quoted) and (udp_bytes > (total_bytes - header_bytes))):
        raise ValueError("Cannot classify DNS evidence: UDP lengths disagree")

    return Datagram(
        str(ipaddress.IPv4Address(packet[12:16])),
        source_port,
        str(ipaddress.IPv4Address(packet[16:20])),
        destination_port,
        packet[header_bytes + 8 : header_bytes + udp_bytes],
    )


def network_packet(frame: bytes, linktype: int) -> bytes:
    """Support Ethernet/VLAN and explicit Linux cooked captures only."""

    if linktype == 1:
        if len(frame) < 14:
            raise ValueError("Cannot decode DNS evidence: Ethernet header is truncated")

        protocol = int.from_bytes(frame[12:14], "big")
        offset = 14

        for _ in range(2):
            if protocol not in (0x8100, 0x88A8):
                break

            if len(frame) < (offset + 4):
                raise ValueError("Cannot decode DNS evidence: VLAN header is truncated")

            protocol = int.from_bytes(frame[offset + 2 : offset + 4], "big")
            offset += 4
    elif linktype == 113:
        if len(frame) < 16:
            raise ValueError("Cannot decode DNS evidence: cooked header is truncated")

        (protocol, offset) = (int.from_bytes(frame[14:16], "big"), 16)
    elif linktype == 276:
        if len(frame) < 20:
            raise ValueError("Cannot decode DNS evidence: cooked-v2 header is truncated")

        (protocol, offset) = (int.from_bytes(frame[:2], "big"), 20)
    else:
        raise ValueError(f"Cannot decode DNS evidence with {linktype=}: unsupported capture format")

    return frame[offset:] if protocol == 0x0800 else b""


def pcap_records(stream: BinaryIO, *, ready: Event | None = None) -> Iterator[tuple[int, bytes]]:
    """Read classic pcap incrementally, retaining neither a raw file nor a queue."""
    header = stream.read(24)

    if len(header) != 24:
        raise ValueError("Cannot read DNS capture: the pcap header is incomplete")

    formats = {
        b"\xd4\xc3\xb2\xa1": ("<", 1_000),
        b"\xa1\xb2\xc3\xd4": (">", 1_000),
        b"\x4d\x3c\xb2\xa1": ("<", 1),
        b"\xa1\xb2\x3c\x4d": (">", 1),
    }

    if header[:4] not in formats:
        raise ValueError("Cannot read DNS capture: expected classic microsecond or nanosecond pcap")

    (endian, scale) = formats[header[:4]]
    (major, minor, _, _, snaplen, linktype) = struct.unpack(endian + "HHIIII", header[4:])

    if ((major, minor) != (2, 4)) or (not (0 < snaplen <= 262144)):
        raise ValueError(f"Cannot read DNS capture with {major=}, {minor=}, {snaplen=}")

    if linktype not in (1, 113, 276):
        raise ValueError(f"Cannot capture DNS evidence with {linktype=}: unsupported link format")

    if ready is not None:
        ready.set()

    while True:
        record = stream.read(16)

        if not record:
            return

        if len(record) != 16:
            raise ValueError("Cannot read DNS capture: packet header is incomplete")

        (seconds, fraction, captured, original) = struct.unpack(endian + "IIII", record)

        if fraction >= (1_000_000_000 // scale):
            raise ValueError("Cannot read DNS capture: timestamp fraction exceeds one second")

        if (captured > snaplen) or (captured > original):
            raise ValueError(f"Cannot read DNS capture with {captured=}, {original=}, {snaplen=}")

        frame = stream.read(captured)

        if len(frame) != captured:
            raise ValueError("Cannot read DNS capture: packet bytes are incomplete")

        if captured != original:
            raise ValueError("Cannot classify DNS capture: packet snap length omitted bytes")

        yield (seconds * 1_000_000_000 + fraction * scale, network_packet(frame, linktype))


def question(payload: bytes) -> tuple[str, int, int]:
    from provider_core.validation.upstream.dns import read_dns_name

    if (len(payload) < 12) or (int.from_bytes(payload[4:6], "big") != 1):
        raise ValueError("DNS evidence does not contain one complete question")

    (name, offset) = read_dns_name(payload, 12, max_pointer_depth=16)

    if len(payload) < (offset + 4):
        raise ValueError("DNS evidence question is truncated")

    (kind, dns_class) = struct.unpack_from("!HH", payload, offset)

    return (name, kind, dns_class)


def answers(payload: bytes) -> list[dict]:
    """Project public address/alias records and their TTL, using the shared decoder."""
    from provider_core.validation.upstream.dns import read_dns_name

    if len(payload) < 12:
        return []

    (_, _, questions, count, authority, additional) = struct.unpack_from("!HHHHHH", payload)

    if (questions != 1) or ((count + authority + additional) > 256):
        raise ValueError("DNS evidence record counts exceed the supported response profile")

    (_, offset) = read_dns_name(payload, 12, max_pointer_depth=16)
    offset += 4
    result = []

    for _ in range(count):
        (name, offset) = read_dns_name(payload, offset, max_pointer_depth=16)

        if len(payload) < (offset + 10):
            raise ValueError("DNS evidence answer header is truncated")

        (kind, dns_class, ttl, size) = struct.unpack_from("!HHIH", payload, offset)
        offset += 10

        if len(payload) < (offset + size):
            raise ValueError("DNS evidence answer bytes are truncated")

        if (dns_class == 1) and (kind == 1) and (size == 4):
            result.append(
                {"name": name, "address": str(ipaddress.IPv4Address(payload[offset : offset + 4])), "ttl": ttl}
            )
        elif (dns_class == 1) and (kind == 5):
            (alias, _) = read_dns_name(payload, offset, max_pointer_depth=16)

            result.append({"name": name, "alias": alias, "ttl": ttl})

        offset += size

    return result


def wire_facts(payload: bytes) -> dict:
    """Keep header, length and fingerprint; never arbitrary DNS body content."""

    result = {
        "wire_bytes": len(payload),
        "wire_sha256": hashlib.sha256(payload).hexdigest(),
        "wire_header": base64.b64encode(payload[:12]).decode(),
    }

    if len(payload) >= 4:
        flags = int.from_bytes(payload[2:4], "big")

        result.update(flags=flags, rcode=flags & 15)

    return result


@dataclass
class Exchange:
    flow: tuple[str, int, str, int]
    transaction: int
    first_ns: int
    name: str
    sends: list[int] = field(default_factory=list)
    replies: list[int] = field(default_factory=list)


class Evidence:
    """Bound target-only evidence and keep absence claims separate from coverage."""

    def __init__(
        self,
        target: str,
        resolvers: set[str],
        output: TextIO,
        *,
        byte_limit: int = 16 * 1024 * 1024,
        transaction_limit: int = 1024,
    ) -> None:
        self.target = target.rstrip(".").encode("idna").decode("ascii").lower()
        self.resolvers = resolvers
        self.output = output
        self.names = {self.target}
        self.transaction_limit = transaction_limit
        self.byte_limit = byte_limit
        self.bytes_written = 0
        self.exchanges: list[Exchange] = []
        self.gaps: set[str] = set()
        self.unrelated = 0

    def emit(self, record: dict) -> None:
        line = json.dumps(record, sort_keys=True) + "\n"
        encoded_size = len(line.encode())

        if (self.bytes_written + encoded_size) > self.byte_limit:
            raise ValueError(f"Cannot retain DNS evidence: {self.byte_limit=} exhausted")

        self.output.write(line)
        self.output.flush()
        self.bytes_written += encoded_size

    def packet(self, timestamp_ns: int, packet: bytes) -> None:
        if not packet:
            return

        if len(packet) < 20:
            self.gaps.add("short-ipv4")

            return

        if packet[9] == 1:
            self.icmp(timestamp_ns, packet)

            return

        try:
            datagram = ipv4_datagram(packet)
        except ValueError as error:
            self.gaps.add(type(error).__name__)

            return

        if datagram is None:
            return

        outgoing = (datagram.destination in self.resolvers) and (datagram.destination_port == 53)
        incoming = (datagram.source in self.resolvers) and (datagram.source_port == 53)

        if (not outgoing) and (not incoming):
            return

        transaction = int.from_bytes(datagram.payload[:2], "big") if len(datagram.payload) >= 2 else None

        if outgoing:
            self.query(timestamp_ns, datagram, transaction)
        else:
            self.reply(timestamp_ns, datagram, transaction)

    def icmp(self, timestamp_ns: int, packet: bytes) -> None:
        """Retain only error metadata quoting an observed target flow."""

        if (len(packet) >= ((packet[0] & 15) * 4 + 1)) and (packet[(packet[0] & 15) * 4] not in (3, 11, 12)):
            return

        offset = (packet[0] & 15) * 4

        if len(packet) < (offset + 8):
            self.gaps.add("short-icmp")

            return

        try:
            quoted = ipv4_datagram(packet[offset + 8 :], quoted=True)
        except ValueError:
            self.gaps.add("malformed-icmp-quote")

            return

        if quoted and any((item.flow == quoted.flow) for item in self.exchanges):
            self.emit(
                {
                    "kind": "icmp",
                    "utc_ns": timestamp_ns,
                    "type": packet[offset],
                    "code": packet[offset + 1],
                    "flow": quoted.flow,
                }
            )

        return

    def query(self, timestamp_ns: int, datagram: Datagram, transaction: int | None) -> None:
        """Admit a target question before retaining its safe wire facts."""

        try:
            (name, kind, dns_class) = question(datagram.payload)
            selected = (name in self.names) and ((kind, dns_class) == (1, 1))
        except (OSError, ValueError):
            self.gaps.add("unreadable-dns-question")

            return

        if not selected:
            # Unrelated questions never enter the retained record.

            self.unrelated += 1

            return

        exchange = next(
            (
                item
                for item in self.exchanges
                if (item.flow == datagram.flow) and (item.transaction == transaction)
            ),
            None,
        )

        if exchange is None:
            if len(self.exchanges) >= self.transaction_limit:
                self.gaps.add("transaction-table-full")

                return

            exchange = Exchange(datagram.flow, transaction, timestamp_ns, name)

            self.exchanges.append(exchange)

        exchange.sends.append(timestamp_ns)

        self.emit(
            {
                "kind": "query",
                "utc_ns": timestamp_ns,
                "flow": datagram.flow,
                "transaction": transaction,
                "exchange_started_ns": exchange.first_ns,
                "question": name,
                **wire_facts(datagram.payload),
            }
        )

        return

    def reply(self, timestamp_ns: int, datagram: Datagram, transaction: int | None) -> None:
        """Keep candidate replies without copying unrelated DNS payloads."""
        matches = [item for item in self.exchanges if item.flow == datagram.reverse]

        if not matches:
            self.unrelated += 1

            return

        exchange = next((item for item in reversed(matches) if item.transaction == transaction), matches[-1])

        record = {
            "kind": "reply",
            "utc_ns": timestamp_ns,
            "flow": datagram.flow,
            "transaction": transaction,
            "matched_transaction": exchange.transaction,
            "exchange_started_ns": exchange.first_ns,
            **wire_facts(datagram.payload),
        }

        try:
            from provider_core.validation.upstream.dns import read_ipv4_response

            read_ipv4_response(
                datagram.payload,
                hostname=exchange.name,
                transaction=exchange.transaction,
                max_pointer_depth=16
            )

            candidates = answers(datagram.payload)
            chain = {exchange.name}

            for _ in range(16):
                aliases = {
                    answer["alias"]
                    for answer in candidates
                    if ("alias" in answer) and (answer["name"] in chain)
                }

                if aliases <= chain:
                    break

                chain.update(aliases)

            record["answers"] = [answer for answer in candidates if answer["name"] in chain]

            for answer in record["answers"]:
                if ("alias" in answer) and (answer["name"] in self.names):
                    if len(self.names) < 17:
                        self.names.add(answer["alias"])
                    else:
                        self.gaps.add("alias-table-full")

            record["valid"] = True
        except (OSError, ValueError, struct.error) as error:
            record["valid"] = False
            record["error_type"] = type(error).__name__

        exchange.replies.append(timestamp_ns)
        self.emit(record)
