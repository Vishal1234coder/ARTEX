#!/usr/bin/env python3
"""Phone-side WebSocket relay agent (Daytona -> phone -> Colab hosts).

Binary frames (single multiplexed WS connection):
  0x01 OPEN      Daytona->phone [01][id u32 BE][host_len u8][host][port u16 BE]
  0x02 OPEN_OK   phone->Daytona [02][id]
  0x03 OPEN_FAIL phone->Daytona [03][id][reason utf8]
  0x04 DATA      both ways      [04][id][payload]
  0x05 CLOSE     both ways      [05][id]  (half-close: no more DATA this way)

The token and preview URL are re-read on every (re)connect attempt and are
never logged. Only the URL host part is ever logged.
"""

import os
import signal
import socket
import struct
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import websocket
from websocket import ABNF

TYPE_OPEN = 0x01
TYPE_OPEN_OK = 0x02
TYPE_OPEN_FAIL = 0x03
TYPE_DATA = 0x04
TYPE_CLOSE = 0x05

CHUNK = 16384
CONNECT_TIMEOUT = 20
MAX_BACKOFF = 30.0
INITIAL_BACKOFF = 2.0
PENDING_MAX_BYTES = 16 * 1024 * 1024


def log(msg):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{ts} {msg}", flush=True)


def relay_dir():
    # Default ~/colab-relay (Path.home()); override only for tests.
    override = os.environ.get("COLAB_RELAY_DIR")
    if override:
        return Path(override)
    return Path.home() / "colab-relay"


# --------------------------------------------------------------------------
# Frame codec
# --------------------------------------------------------------------------

def _check_stream_id(stream_id):
    if not isinstance(stream_id, int) or not (0 <= stream_id <= 0xFFFFFFFF):
        raise ValueError("stream_id out of range")


def encode_open(stream_id, host, port):
    _check_stream_id(stream_id)
    host_b = host.encode("utf-8")
    if len(host_b) > 255:
        raise ValueError("host too long")
    if not (0 <= int(port) <= 65535):
        raise ValueError("port out of range")
    return struct.pack(">BI", TYPE_OPEN, stream_id) + bytes([len(host_b)]) + host_b + struct.pack(">H", int(port))


def encode_open_ok(stream_id):
    _check_stream_id(stream_id)
    return struct.pack(">BI", TYPE_OPEN_OK, stream_id)


def encode_open_fail(stream_id, reason=""):
    _check_stream_id(stream_id)
    if isinstance(reason, str):
        reason_b = reason.encode("utf-8", "replace")[:200]
    else:
        reason_b = bytes(reason)[:200]
    return struct.pack(">BI", TYPE_OPEN_FAIL, stream_id) + reason_b


def encode_data(stream_id, payload):
    _check_stream_id(stream_id)
    if isinstance(payload, (bytearray, memoryview)):
        payload = bytes(payload)
    return struct.pack(">BI", TYPE_DATA, stream_id) + payload


def encode_close(stream_id):
    _check_stream_id(stream_id)
    return struct.pack(">BI", TYPE_CLOSE, stream_id)


class Frame:
    __slots__ = ("type", "stream_id", "payload", "host", "port", "reason")

    def __init__(self, ftype, stream_id, payload=b"", host="", port=0, reason=""):
        self.type = ftype
        self.stream_id = stream_id
        self.payload = payload
        self.host = host
        self.port = port
        self.reason = reason

    def __repr__(self):
        return (
            f"Frame(type=0x{self.type:02x}, stream_id={self.stream_id}, "
            f"host={self.host!r}, port={self.port}, reason={self.reason!r}, "
            f"payload_len={len(self.payload)})"
        )


def decode_frame(data):
    """Decode one binary frame. Returns a Frame. Raises ValueError if bad."""
    if isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    if not isinstance(data, (bytes,)):
        raise ValueError("frame is not bytes")
    if len(data) < 5:
        raise ValueError("frame too short")
    ftype = data[0]
    (stream_id,) = struct.unpack(">I", data[1:5])
    rest = data[5:]
    if ftype == TYPE_OPEN:
        if len(rest) < 1:
            raise ValueError("OPEN truncated: host_len")
        host_len = rest[0]
        if len(rest) < 1 + host_len + 2:
            raise ValueError("OPEN truncated: host/port")
        host = rest[1:1 + host_len].decode("utf-8")
        (port,) = struct.unpack(">H", rest[1 + host_len:1 + host_len + 2])
        return Frame(ftype, stream_id, host=host, port=port)
    if ftype == TYPE_OPEN_OK:
        return Frame(ftype, stream_id)
    if ftype == TYPE_OPEN_FAIL:
        return Frame(ftype, stream_id, reason=rest.decode("utf-8", "replace"))
    if ftype == TYPE_DATA:
        return Frame(ftype, stream_id, payload=rest)
    if ftype == TYPE_CLOSE:
        return Frame(ftype, stream_id)
    raise ValueError(f"unknown frame type 0x{ftype:02x}")


# Backwards-friendly aliases for the codec sanity test / callers.
parse_frame = decode_frame
encode_frame_open = encode_open


def normalize_url(raw):
    """https://host[...] -> wss://host[...]/relay (idempotent). Drops query."""
    raw = raw.strip()
    if not raw:
        raise ValueError("empty url")
    # File is a single line; take the first non-empty line defensively.
    for line in raw.splitlines():
        if line.strip():
            raw = line.strip()
            break
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme == "https":
        scheme = "wss"
    elif scheme == "http":
        scheme = "ws"
    elif scheme not in ("wss", "ws"):
        raise ValueError("url scheme is not http(s)/ws(s)")
    if not parsed.netloc:
        raise ValueError("url has no host")
    path = parsed.path.rstrip("/")
    if not path.endswith("/relay"):
        path = path + "/relay"
    return urlunparse((scheme, parsed.netloc, path, "", "", ""))


def url_host_for_log(normalized_url):
    try:
        host = urlparse(normalized_url).hostname
    except Exception:
        host = None
    return host or "unknown-host"


def read_token(path):
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("token file empty")
    return token


def read_preview_url(path):
    raw = path.read_text(encoding="utf-8")
    return normalize_url(raw)


# --------------------------------------------------------------------------
# Stream / connection handling
# --------------------------------------------------------------------------

class StreamState:
    def __init__(self, stream_id, host, port):
        self.stream_id = stream_id
        self.host = host
        self.port = port
        self.sock = None
        self.lock = threading.Lock()
        self.ws_closed = False     # received CLOSE from Daytona
        self.local_eof = False     # local socket EOF (we sent CLOSE)
        self.close_sent = False    # CLOSE sent to Daytona
        self.closed = False        # fully closed / deregistered
        self.pending = []          # DATA buffered while dialling
        self.pending_bytes = 0
        self.bytes_to_local = 0    # WS -> local socket
        self.bytes_from_local = 0  # local socket -> WS


class RelayConnection:
    def __init__(self, ws, stop_event):
        self.ws = ws
        self.stop_event = stop_event
        self.send_lock = threading.Lock()
        self.streams = {}
        self.streams_lock = threading.Lock()
        self.closed = False

    # -- sending -----------------------------------------------------------
    def send_frame(self, frame_bytes):
        with self.send_lock:
            if self.closed:
                raise ConnectionError("connection closed")
            self.ws.send(frame_bytes, opcode=ABNF.OPCODE_BINARY)

    def send_close_once(self, stream):
        with stream.lock:
            if stream.close_sent:
                return
            stream.close_sent = True
        try:
            self.send_frame(encode_close(stream.stream_id))
        except Exception:
            pass

    # -- stream registry ---------------------------------------------------
    def _register(self, stream):
        with self.streams_lock:
            self.streams[stream.stream_id] = stream

    def _get(self, stream_id):
        with self.streams_lock:
            return self.streams.get(stream_id)

    def _deregister(self, stream):
        with self.streams_lock:
            if self.streams.get(stream.stream_id) is stream:
                del self.streams[stream.stream_id]

    def _finalize_close(self, stream):
        """Fully close when both directions are done. Idempotent."""
        with stream.lock:
            if stream.closed:
                return
            if not (stream.ws_closed and stream.local_eof):
                return
            stream.closed = True
            sock = stream.sock
        self._deregister(stream)
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        log(
            f"CLOSE stream={stream.stream_id} {stream.host}:{stream.port} "
            f"bytes_to_local={stream.bytes_to_local} bytes_from_local={stream.bytes_from_local}"
        )

    def close_all(self):
        self.closed = True
        with self.streams_lock:
            streams = list(self.streams.values())
            self.streams.clear()
        for stream in streams:
            with stream.lock:
                stream.closed = True
                sock = stream.sock
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    sock.close()
                except Exception:
                    pass
            log(
                f"CLOSE stream={stream.stream_id} {stream.host}:{stream.port} "
                f"(ws disconnect) bytes_to_local={stream.bytes_to_local} "
                f"bytes_from_local={stream.bytes_from_local}"
            )

    def abort(self):
        # Best effort wake-up of a blocked recv/send from another thread.
        try:
            sock = getattr(self.ws, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            self.ws.close()
        except Exception:
            pass

    # -- OPEN handling -----------------------------------------------------
    def handle_open(self, frame):
        stream = StreamState(frame.stream_id, frame.host, frame.port)
        old = self._get(frame.stream_id)
        if old is not None:
            log(f"WARN duplicate OPEN stream={frame.stream_id}")
            with old.lock:
                old.closed = True
                sock = old.sock
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            self._deregister(old)
        self._register(stream)
        t = threading.Thread(
            target=self._dial_and_start, args=(stream,), daemon=True,
            name=f"dial-{frame.stream_id}",
        )
        t.start()

    def _dial_and_start(self, stream):
        try:
            sock = socket.create_connection(
                (stream.host, stream.port), timeout=CONNECT_TIMEOUT
            )
        except Exception as exc:
            reason = type(exc).__name__
            log(f"OPEN_FAIL stream={stream.stream_id} {stream.host}:{stream.port} {reason}")
            with stream.lock:
                stream.closed = True
            self._deregister(stream)
            if not self.closed:
                try:
                    self.send_frame(encode_open_fail(stream.stream_id, reason))
                except Exception:
                    pass
            return

        try:
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass

        if self.closed:
            try:
                sock.close()
            except Exception:
                pass
            return

        # Install socket, flush any DATA buffered while dialling.
        flush_error = None
        with stream.lock:
            stream.sock = sock
            pending = stream.pending
            stream.pending = []
            stream.pending_bytes = 0
        for payload in pending:
            try:
                sock.sendall(payload)
                stream.bytes_to_local += len(payload)
            except Exception as exc:
                flush_error = exc
                break

        log(f"OPEN stream={stream.stream_id} {stream.host}:{stream.port}")

        if flush_error is not None:
            log(f"WARN stream={stream.stream_id} flush failed {type(flush_error).__name__}")
            with stream.lock:
                stream.local_eof = True
            self.send_close_once(stream)
            try:
                sock.close()
            except Exception:
                pass
            with stream.lock:
                stream.closed = True
            self._deregister(stream)
            return

        try:
            self.send_frame(encode_open_ok(stream.stream_id))
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            return

        t = threading.Thread(
            target=self._forward_socket_to_ws, args=(stream,), daemon=True,
            name=f"fwd-{stream.stream_id}",
        )
        t.start()

        # If CLOSE arrived while dialling, act on it now.
        with stream.lock:
            ws_closed = stream.ws_closed
        if ws_closed:
            try:
                sock.shutdown(socket.SHUT_WR)
            except Exception:
                pass
            self._finalize_close(stream)

    # -- socket -> WS ------------------------------------------------------
    def _forward_socket_to_ws(self, stream):
        sock = stream.sock
        try:
            while not self.closed:
                try:
                    data = sock.recv(CHUNK)
                except Exception:
                    break
                if not data:
                    break
                stream.bytes_from_local += len(data)
                try:
                    self.send_frame(encode_data(stream.stream_id, data))
                except Exception:
                    break
        finally:
            with stream.lock:
                stream.local_eof = True
                already_closed = stream.closed
            if not already_closed and not self.closed:
                self.send_close_once(stream)
            self._finalize_close(stream)

    # -- WS -> socket ------------------------------------------------------
    def handle_data(self, frame):
        stream = self._get(frame.stream_id)
        if stream is None:
            log(f"WARN DATA for unknown stream={frame.stream_id} ({len(frame.payload)} bytes) dropped")
            return
        with stream.lock:
            if stream.closed:
                return
            sock = stream.sock
            if sock is None:
                if stream.pending_bytes + len(frame.payload) > PENDING_MAX_BYTES:
                    log(f"WARN DATA pending overflow stream={frame.stream_id} dropped")
                    return
                stream.pending.append(frame.payload)
                stream.pending_bytes += len(frame.payload)
                return
        # Deliver outside the stream lock; frames arrive in order on the
        # single receiver thread, so ordering is preserved.
        try:
            sock.sendall(frame.payload)
            stream.bytes_to_local += len(frame.payload)
        except Exception as exc:
            log(f"WARN DATA stream={frame.stream_id} local send failed {type(exc).__name__}")
            with stream.lock:
                stream.local_eof = True
                stream.ws_closed = True
                stream.closed = True
                local_sock = stream.sock
            self.send_close_once(stream)
            self._deregister(stream)
            if local_sock is not None:
                try:
                    local_sock.close()
                except Exception:
                    pass
            log(
                f"CLOSE stream={stream.stream_id} {stream.host}:{stream.port} "
                f"bytes_to_local={stream.bytes_to_local} bytes_from_local={stream.bytes_from_local}"
            )

    def handle_close(self, frame):
        stream = self._get(frame.stream_id)
        if stream is None:
            return  # idempotent on duplicate/unknown CLOSE
        with stream.lock:
            if stream.ws_closed:
                return  # duplicate CLOSE: idempotent
            stream.ws_closed = True
            sock = stream.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_WR)
            except Exception:
                pass
        # Keep forwarding local->WS until local EOF, then _finalize_close
        # in the forwarding thread (or here if that thread already ended).
        self._finalize_close(stream)

    def dispatch(self, frame_bytes):
        try:
            frame = decode_frame(frame_bytes)
        except Exception as exc:
            log(f"WARN bad frame ({type(exc).__name__}) dropped")
            return
        if frame.type == TYPE_OPEN:
            self.handle_open(frame)
        elif frame.type == TYPE_DATA:
            self.handle_data(frame)
        elif frame.type == TYPE_CLOSE:
            self.handle_close(frame)
        elif frame.type in (TYPE_OPEN_OK, TYPE_OPEN_FAIL):
            log(f"WARN unexpected frame type 0x{frame.type:02x} from Daytona dropped")
        else:
            log(f"WARN unknown frame type 0x{frame.type:02x} dropped")

    # -- receiver loop -----------------------------------------------------
    def serve(self):
        """Receiver thread body: dispatch frames until WS closes/errors."""
        while not self.closed and not self.stop_event.is_set():
            try:
                opcode, data = self.ws.recv_data()
            except Exception as exc:
                if not self.stop_event.is_set():
                    log(f"WS recv ended: {type(exc).__name__}")
                break
            if opcode == ABNF.OPCODE_CLOSE:
                log("WS close frame received")
                break
            if opcode not in (ABNF.OPCODE_BINARY, ABNF.OPCODE_TEXT, ABNF.OPCODE_CONT):
                continue
            if isinstance(data, str):
                data = data.encode("utf-8", "replace")
            if not data:
                continue
            self.dispatch(data)


# --------------------------------------------------------------------------
# NAT64 getaddrinfo shim (IPv6-only phone networks)
# --------------------------------------------------------------------------
# In proot, glibc DNS returns only A records for some hosts, but this phone
# has no IPv4 route (IPv6-only/NAT64): AF_INET connects fail with
# Errno 101 "Network is unreachable". When getaddrinfo yields no AF_INET6
# result, synthesize well-known-NAT64 (64:ff9b::/96) addresses from the A
# records and try them first; original results remain as fallback.
_real_getaddrinfo = socket.getaddrinfo


def _nat64_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    results = _real_getaddrinfo(host, port, family, type, proto, flags)
    try:
        if family in (0, socket.AF_UNSPEC) and not any(
            r[0] == socket.AF_INET6 for r in results
        ):
            extra = []
            for fam, typ, proto_, canon, sockaddr in results:
                if fam == socket.AF_INET:
                    parts = sockaddr[0].split(".")
                    if len(parts) == 4:
                        try:
                            nums = [int(x) for x in parts]
                        except ValueError:
                            continue
                        if any(not (0 <= n <= 255) for n in nums):
                            continue
                        hi = (nums[0] << 8) | nums[1]
                        lo = (nums[2] << 8) | nums[3]
                        extra.append(
                            (
                                socket.AF_INET6,
                                typ,
                                proto_,
                                canon,
                                (f"64:ff9b::{hi:x}:{lo:x}", sockaddr[1], 0, 0),
                            )
                        )
            if extra:
                results = extra + list(results)
    except Exception:
        pass
    return results


def _install_nat64_getaddrinfo():
    socket.getaddrinfo = _nat64_getaddrinfo


# --------------------------------------------------------------------------
# Main reconnect loop
# --------------------------------------------------------------------------

def main():
    _install_nat64_getaddrinfo()
    stop_event = threading.Event()
    active = {"conn": None}

    def _signal(signum, frame):
        stop_event.set()
        conn = active.get("conn")
        if conn is not None:
            # Wake blocked recv; run in a thread so the handler returns fast.
            threading.Thread(target=conn.abort, daemon=True).start()

    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)

    base = relay_dir()
    token_path = base / "token"
    url_path = base / "preview_url.txt"

    log("phone_relay starting")
    backoff = INITIAL_BACKOFF

    while not stop_event.is_set():
        # Re-read token + URL on every attempt.
        try:
            token = read_token(token_path)
        except Exception as exc:
            log(f"token unavailable ({type(exc).__name__}); retry in 10s")
            stop_event.wait(10)
            continue
        try:
            url = read_preview_url(url_path)
        except Exception as exc:
            log(f"preview_url unavailable ({type(exc).__name__}); retry in 10s")
            stop_event.wait(10)
            continue

        host_log = url_host_for_log(url)
        log(f"connecting to ws host={host_log}")
        ws = None
        conn = None
        connected = False
        try:
            ws = websocket.create_connection(
                url,
                timeout=CONNECT_TIMEOUT,
                header=[f"Authorization: Bearer {token}"],
                enable_multithread=True,
                skip_utf8_validation=True,
            )
            ws.settimeout(None)
            connected = True
            log(f"connected to ws host={host_log}")
            conn = RelayConnection(ws, stop_event)
            active["conn"] = conn
            backoff = INITIAL_BACKOFF
            recv_thread = threading.Thread(target=conn.serve, daemon=True, name="ws-recv")
            recv_thread.start()
            while recv_thread.is_alive() and not stop_event.is_set():
                recv_thread.join(timeout=0.5)
            if stop_event.is_set():
                conn.abort()
                recv_thread.join(timeout=5)
        except Exception as exc:
            # Never log exception text that could contain URL/token details:
            # class name + host only.
            log(f"connect failed host={host_log} error={type(exc).__name__}")
        finally:
            active["conn"] = None
            if conn is not None:
                conn.close_all()
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            # token variable goes out of scope next iteration; never logged.
            del token

        if stop_event.is_set():
            break
        if connected:
            log(f"disconnected from ws host={host_log}; reconnect in {backoff:.0f}s")
        stop_event.wait(backoff)
        backoff = min(backoff * 2, MAX_BACKOFF)

    log("phone_relay stopping")
    return 0


if __name__ == "__main__":
    sys.exit(main())
