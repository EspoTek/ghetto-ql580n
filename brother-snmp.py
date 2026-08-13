#!/usr/bin/env python3
"""SNMP responder that lets Brother apps see a USB QL-570 as a network QL-580N.

Brother software (P-touch Editor, drivers, iPrint&Label) will not print to a
network printer until an SNMP GetRequest for Brother's status OID
(1.3.6.1.4.1.2435.3.3.9.1.6.1.0, community "internal") returns the printer's
32-byte status block. We answer with the REAL printer's live status fetched
through the local ql-proxy (127.0.0.1:9100), with the model-code byte patched
from QL-570 (0x32) to QL-580N (0x33) to match the advertised identity.
"""
import socket
import sys
import time
import traceback

STATUS_OID = "1.3.6.1.4.1.2435.3.3.9.1.6.1.0"
QL570_MODEL_CODE = 0x32
QL580N_MODEL_CODE = 0x33   # status block offset 4

# Fallback before the first successful live fetch: 62mm continuous loaded,
# no error, ready. Only served while the printer is unreachable.
CANNED_STATUS = bytes([
    0x80, 0x20, 0x42, 0x34, QL580N_MODEL_CODE, 0x30, 0x00, 0x00,
    0x00, 0x00, 62,   0x0A, 0x00, 0x00, 0x00, 0x00,
    0x00, 0,    0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
])

TEXT_OIDS = {
    "1.3.6.1.2.1.1.1.0": b"Brother QL-580N",
    "1.3.6.1.2.1.1.5.0": b"QL-580N",
    "1.3.6.1.2.1.25.3.2.1.3.1": b"Brother QL-580N",
}

_status_cache = CANNED_STATUS
_status_time = 0.0


def fetch_live_status():
    """Ask the real printer for status via ql-proxy; ~2s cache; cached on busy."""
    global _status_cache, _status_time
    if time.time() - _status_time < 2.0:
        return _status_cache
    try:
        s = socket.create_connection(("127.0.0.1", 9100), timeout=1.0)
        s.settimeout(1.5)
        # invalidate + initialize + status request (Brother raster reference)
        s.sendall(b"\x00" * 200 + b"\x1b\x40" + b"\x1b\x69\x53")
        buf = b""
        while len(buf) < 32:
            chunk = s.recv(32 - len(buf))
            if not chunk:
                break
            buf += chunk
        s.close()
        if len(buf) == 32:
            _status_cache = buf[:4] + bytes([QL580N_MODEL_CODE]) + buf[5:]
            _status_time = time.time()
    except OSError as e:
        # printer busy printing (ql-proxy is single-connection) or offline:
        # serve the last known status rather than blocking the client's poll
        print(f"status fetch unavailable ({e}); serving cached", flush=True)
    return _status_cache


# --- minimal BER encode/decode (enough for SNMPv1/v2c get) ---

def blen(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag, content):
    return bytes([tag]) + blen(len(content)) + content


def parse_tlv(buf, pos):
    tag = buf[pos]
    pos += 1
    length = buf[pos]
    pos += 1
    if length & 0x80:
        n = length & 0x7F
        length = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    return tag, buf[pos:pos + length], pos + length


def oid_to_str(b):
    parts = [str(b[0] // 40), str(b[0] % 40)]
    v = 0
    for c in b[1:]:
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            parts.append(str(v))
            v = 0
    return ".".join(parts)


def handle(data, addr):
    _, msg, _ = parse_tlv(data, 0)                    # SNMP message SEQ
    vtag, version_raw, p = parse_tlv(msg, 0)          # version INTEGER
    ctag, community, p = parse_tlv(msg, p)            # community OCTET STRING
    pdu_tag, pdu, _ = parse_tlv(msg, p)               # 0xA0 get / 0xA1 getnext
    _, reqid_raw, q = parse_tlv(pdu, 0)
    _, _, q = parse_tlv(pdu, q)                       # error-status
    _, _, q = parse_tlv(pdu, q)                       # error-index
    _, vbl, _ = parse_tlv(pdu, q)                     # varbind list SEQ

    out_binds = []
    error_status = 0
    idx = 0
    r = 0
    while r < len(vbl):
        idx += 1
        _, vb, r = parse_tlv(vbl, r)
        _, oid_raw, v = parse_tlv(vb, 0)
        oid = oid_to_str(oid_raw)
        if pdu_tag == 0xA0 and oid == STATUS_OID:
            value = tlv(0x04, fetch_live_status())
            answered = "status32"
        elif pdu_tag == 0xA0 and oid in TEXT_OIDS:
            value = tlv(0x04, TEXT_OIDS[oid])
            answered = "text"
        else:
            value = tlv(0x05, b"")                    # NULL, flag noSuchName
            error_status = 2
            answered = "noSuchName"
        print(f"{addr[0]} C={community.decode(errors='replace')} "
              f"{'GETNEXT' if pdu_tag == 0xA1 else 'GET'} {oid} -> {answered}",
              flush=True)
        out_binds.append(tlv(0x30, tlv(0x06, oid_raw) + value))

    resp_pdu = (tlv(0x02, reqid_raw)
                + tlv(0x02, bytes([error_status]))
                + tlv(0x02, bytes([idx if error_status else 0]))
                + tlv(0x30, b"".join(out_binds)))
    return tlv(0x30, tlv(0x02, version_raw) + tlv(0x04, community)
               + tlv(0xA2, resp_pdu))


def make_socket():
    """Dual-stack UDP listener with IPv4-only fallback."""
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        sock.bind(("::", 161))
    except OSError:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("0.0.0.0", 161))
    return sock


def main():
    sock = make_socket()
    print("brother-snmp: listening on :161", flush=True)
    while True:
        data, addr = sock.recvfrom(4096)
        try:
            resp = handle(data, addr)
        except Exception:
            print(f"malformed packet from {addr[0]}: {data.hex()}", flush=True)
            traceback.print_exc(file=sys.stdout)
            continue
        sock.sendto(resp, addr)


if __name__ == "__main__":
    main()
