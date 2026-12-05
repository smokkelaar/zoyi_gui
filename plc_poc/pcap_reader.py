"""Bounded, read-only Ethernet PCAP/PCAPNG input; never opens a network adapter.

Classic savefiles follow libpcap's pcap-savefile specification. PCAPNG support
is SHB/IDB/EPB (draft-ietf-opsawg-pcapng), including per-interface timestamps.
Unknown link types and incomplete captured packets are explicit diagnostics.
"""
from dataclasses import dataclass
from pathlib import Path
import struct

MAX_PACKET = 1 << 20
MAX_BLOCK = 4 << 20
MAX_INTERFACES = 64


class CaptureError(ValueError):
    pass


@dataclass(frozen=True)
class Packet:
    timestamp: float
    data: bytes
    interface: tuple
    wire_length: int
    error: str = ""


def _read(stream, count):
    data = stream.read(count)
    if len(data) != count:
        raise CaptureError("Capture file ends inside a header or packet")
    return data


def _packet(data, stamp, interface, wire, linktype):
    error = ""
    if linktype != 1:
        error = f"Unsupported capture link type {linktype}; Ethernet is required"
    elif len(data) < wire:
        error = f"Packet truncated by capture: {len(data)} of {wire} bytes"
    elif len(data) < 14:
        error = "Ethernet header is incomplete"
    return Packet(stamp, data, interface, wire, error)


def _classic(stream, magic):
    endian, units = {
        b"\xd4\xc3\xb2\xa1": ("<", 1e6), b"\xa1\xb2\xc3\xd4": (">", 1e6),
        b"\x4d\x3c\xb2\xa1": ("<", 1e9), b"\xa1\xb2\x3c\x4d": (">", 1e9),
    }[magic]
    major, minor, _, _, snap, network = struct.unpack(endian + "HHiiII", _read(stream, 20))
    if (major, minor) != (2, 4) or not 0 < snap <= MAX_PACKET:
        raise CaptureError("Unsupported PCAP version or excessive snapshot length")
    # The upper bits carry optional FCS information. Protocol lengths exclude
    # Ethernet padding/FCS; raw bytes are preserved without claiming its CRC.
    linktype = network & 0xFFFF
    while True:
        head = stream.read(16)
        if not head:
            return
        if len(head) != 16:
            raise CaptureError("Incomplete PCAP packet header")
        seconds, fraction, captured, wire = struct.unpack(endian + "IIII", head)
        if captured > snap or captured > wire or captured > MAX_PACKET or fraction >= units:
            raise CaptureError("Invalid PCAP packet length or timestamp")
        yield _packet(_read(stream, captured), seconds + fraction / units, (0, 0), wire, linktype)


def _options(data, endian):
    at = 0
    while at < len(data):
        if len(data) - at < 4:
            raise CaptureError("Truncated PCAPNG option")
        code, size = struct.unpack_from(endian + "HH", data, at)
        at += 4
        if code == 0:
            if size:
                raise CaptureError("Invalid PCAPNG end option")
            return
        padded = (size + 3) & ~3
        if at + padded > len(data):
            raise CaptureError("PCAPNG option exceeds block")
        yield code, data[at:at + size]
        at += padded


def _ng(stream):
    endian = None
    interfaces = []
    section = -1
    while True:
        head = stream.read(12)
        if not head:
            return
        if len(head) != 12:
            raise CaptureError("Incomplete PCAPNG block header")
        is_section = head[:4] == b"\x0a\x0d\x0d\x0a"
        if is_section:
            if head[8:12] == b"\x4d\x3c\x2b\x1a":
                endian = "<"
            elif head[8:12] == b"\x1a\x2b\x3c\x4d":
                endian = ">"
            else:
                raise CaptureError("Invalid PCAPNG byte-order magic")
        if endian is None:
            raise CaptureError("PCAPNG lacks a section header")
        kind, length = struct.unpack_from(endian + "II", head)
        if length < 12 or length > MAX_BLOCK or length % 4:
            raise CaptureError("Invalid or excessive PCAPNG block length")
        block = head + _read(stream, length - 12)
        if struct.unpack_from(endian + "I", block, length - 4)[0] != length:
            raise CaptureError("PCAPNG block lengths disagree")
        body = block[8:-4]
        if is_section:
            if len(body) < 16 or struct.unpack_from(endian + "HH", body, 4) != (1, 0):
                raise CaptureError("Unsupported PCAPNG section version")
            interfaces = []
            section += 1
        elif kind == 1:
            if len(body) < 8 or len(interfaces) >= MAX_INTERFACES:
                raise CaptureError("Invalid or excessive PCAPNG interfaces")
            linktype, _, snap = struct.unpack_from(endian + "HHI", body)
            if snap > MAX_PACKET:
                raise CaptureError("Excessive PCAPNG snapshot length")
            resolution, offset = 1e-6, 0
            for code, value in _options(body[8:], endian):
                if code == 9:
                    if len(value) != 1:
                        raise CaptureError("Invalid PCAPNG timestamp resolution")
                    exponent = value[0] & 127
                    resolution = (2 if value[0] & 128 else 10) ** -exponent
                elif code == 14:
                    if len(value) != 8:
                        raise CaptureError("Invalid PCAPNG timestamp offset")
                    offset = struct.unpack(endian + "q", value)[0]
            interfaces.append((linktype, snap, resolution, offset))
        elif kind == 6:
            if len(body) < 20:
                raise CaptureError("Incomplete PCAPNG enhanced packet")
            interface, high, low, captured, wire = struct.unpack_from(endian + "IIIII", body)
            if interface >= len(interfaces):
                raise CaptureError("Unknown PCAPNG interface")
            linktype, snap, resolution, offset = interfaces[interface]
            if captured > MAX_PACKET or captured > wire or (snap and captured > snap):
                raise CaptureError("Invalid PCAPNG packet length")
            padded = (captured + 3) & ~3
            if 20 + padded > len(body):
                raise CaptureError("PCAPNG packet exceeds its block")
            stamp = ((high << 32) | low) * resolution + offset
            yield _packet(body[20:20 + captured], stamp, (section, interface), wire, linktype)
        elif kind in (2, 3):
            raise CaptureError("Legacy/simple PCAPNG packets are not supported; save Enhanced Packet Blocks")


def packets(path):
    with Path(path).open("rb") as stream:
        magic = _read(stream, 4)
        if magic == b"\x0a\x0d\x0d\x0a":
            stream.seek(0)
            yield from _ng(stream)
        elif magic in (b"\xd4\xc3\xb2\xa1", b"\xa1\xb2\xc3\xd4", b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d"):
            yield from _classic(stream, magic)
        else:
            raise CaptureError("Expected an Ethernet PCAP or PCAPNG file")
