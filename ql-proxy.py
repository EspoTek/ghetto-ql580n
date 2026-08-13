#!/usr/bin/env python3
"""TCP:9100 <-> /dev/ql570 bridge that makes a USB Brother QL-570 accept
print jobs intended for a network QL-580N.

The QL-570 and QL-580N speak the same raster language with one exception:
the 580N accepts TIFF/PackBits-compressed raster lines and the 570 does not.
Brother drivers and apps targeting a 580N always compress. This proxy parses
the incoming command stream, rewrites the compression-select command
(`M 0x02` -> `M 0x00`) and decompresses every raster line on the fly, so the
570 receives the plain stream it understands.

Connections from localhost are relayed verbatim (no parsing) so a local CUPS
queue pointed at socket://127.0.0.1:9100 keeps working with any driver.

The printer's status backchannel is always relayed to the client, and any
error-status block is logged with its error-info bytes for diagnosability.
"""
import os
import select
import socket
import threading
import time

DEVICE = os.environ.get("QL_DEVICE", "/dev/ql570")
PORT = int(os.environ.get("QL_PORT", "9100"))

LOCAL_PEERS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}

# ESC i <cmd> parameter lengths (Brother QL raster command reference)
ESC_I_PARAM_LEN = {b"S": 0, b"a": 1, b"!": 1, b"A": 1, b"K": 1, b"M": 1,
                   b"d": 2, b"z": 10}


def log(msg):
    print(msg, flush=True)


def packbits_decode(data):
    out = bytearray()
    i = 0
    while i < len(data):
        n = data[i]
        i += 1
        if n < 0x80:                     # literal run of n+1 bytes
            out += data[i:i + n + 1]
            i += n + 1
        elif n > 0x80:                   # repeat next byte 257-n times
            out += bytes([data[i]]) * (257 - n)
            i += 1
        # n == 0x80: no-op
    return bytes(out)


class ClientStream:
    """Buffered reader over the client socket."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""
        self.eof = False

    def _fill(self):
        if self.eof:
            return False
        chunk = self.sock.recv(65536)
        if not chunk:
            self.eof = True
            return False
        self.buf += chunk
        return True

    def read_exact(self, n):
        while len(self.buf) < n:
            if not self._fill():
                remainder, self.buf = self.buf, b""
                return remainder          # short read at EOF
        out, self.buf = self.buf[:n], self.buf[n:]
        return out


def relay_device_to_client(dev_fd, sock, stop):
    """Pump printer status bytes back to the client; log error blocks."""
    while not stop.is_set():
        r, _, _ = select.select([dev_fd], [], [], 0.5)
        if not r:
            continue
        try:
            data = os.read(dev_fd, 512)
        except OSError:
            break
        if not data:
            time.sleep(0.05)
            continue
        for off in range(0, len(data) - 31, 32):
            blk = data[off:off + 32]
            if blk[0] == 0x80 and (blk[8] or blk[9]):
                log(f"printer ERROR status: info1={blk[8]:#04x} info2={blk[9]:#04x} "
                    f"(full: {blk.hex()})")
        try:
            sock.sendall(data)
        except OSError:
            break


def transcode(stream, dev_fd, peer):
    """Parse a remote client's stream, neuter compression, forward to device."""
    compression = False
    lines = 0
    decompressed = 0

    def dev_write(b):
        os.write(dev_fd, b)

    while True:
        b = stream.read_exact(1)
        if not b:
            break
        if b == b"\x1b":
            nxt = stream.read_exact(1)
            if nxt == b"\x40":
                dev_write(b"\x1b\x40")
            elif nxt == b"\x69":
                cmd = stream.read_exact(1)
                plen = ESC_I_PARAM_LEN.get(cmd)
                if plen is None:
                    log(f"{peer}: unknown ESC i {cmd.hex()} — passing through; "
                        "if printing fails, report this line in a GitHub issue")
                    dev_write(b"\x1b\x69" + cmd)
                    continue
                params = stream.read_exact(plen)
                dev_write(b"\x1b\x69" + cmd + params)
            else:
                dev_write(b + nxt)
        elif b == b"M":
            mode = stream.read_exact(1)
            if mode == b"\x02":
                compression = True
                log(f"{peer}: compression requested — rewriting to uncompressed")
                dev_write(b"M\x00")
            else:
                compression = False
                dev_write(b"M" + mode)
        elif b == b"g":
            hdr = stream.read_exact(2)
            n = hdr[1] if hdr[0] == 0 else int.from_bytes(hdr, "little")
            payload = stream.read_exact(n)
            lines += 1
            if compression:
                raw = packbits_decode(payload)
                decompressed += 1
                dev_write(b"g\x00" + bytes([len(raw)]) + raw)
            else:
                dev_write(b"g" + hdr + payload)
        elif b == b"Z":
            lines += 1
            if compression:
                dev_write(b"g\x00\x5a" + b"\x00" * 90)
            else:
                dev_write(b"Z")
        else:
            # padding, FF (0x0c), EOJ (0x1a), stray bytes: pass through
            dev_write(b)
    if lines:
        log(f"{peer}: job done — {lines} raster lines"
            f"{f', {decompressed} decompressed' if decompressed else ''}")


def passthrough(stream, dev_fd, peer):
    """Localhost (e.g. CUPS) path: verbatim relay."""
    total = 0
    while True:
        chunk = stream.read_exact(65536)
        if not chunk:
            break
        os.write(dev_fd, chunk)
        total += len(chunk)
    log(f"{peer}: relayed {total} bytes verbatim")


def handle(sock, addr):
    peer = addr[0]
    try:
        dev_fd = os.open(DEVICE, os.O_RDWR)
    except OSError as e:
        log(f"{peer}: cannot open {DEVICE}: {e} — dropping connection "
            "(is the printer plugged in and powered on?)")
        sock.close()
        return
    log(f"{peer}: connected, {DEVICE} opened")
    stop = threading.Event()
    t = threading.Thread(target=relay_device_to_client,
                         args=(dev_fd, sock, stop), daemon=True)
    t.start()
    stream = ClientStream(sock)
    try:
        if peer in LOCAL_PEERS:
            passthrough(stream, dev_fd, peer)
        else:
            transcode(stream, dev_fd, peer)
        time.sleep(0.5)               # let trailing status flow back
    except OSError as e:
        log(f"{peer}: connection error: {e}")
    finally:
        stop.set()
        t.join(timeout=2)
        os.close(dev_fd)
        sock.close()
        log(f"{peer}: closed")


def make_server():
    """Dual-stack listener (v4+v6) with IPv4-only fallback."""
    try:
        srv = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        srv.bind(("::", PORT))
    except OSError:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", PORT))
    srv.listen(5)
    return srv


def main():
    srv = make_server()
    log(f"ql-proxy: listening on :{PORT}, device {DEVICE}")
    while True:
        sock, addr = srv.accept()
        handle(sock, addr)            # one client at a time, by design


if __name__ == "__main__":
    main()
