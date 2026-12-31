"""
testing/smtp_sink.py
--------------------
A tiny SMTP server for tests and measurements.

The email channel could not be exercised without a mail host, so the fan-out's
email cost was invisible. This sink accepts plain SMTP (no STARTTLS), counts
connections and messages, and can refuse specific recipients so a mid-chunk
failure can be tested.

Run it in-process (`with SMTPSink() as sink:`) or as a script:

    python3 testing/smtp_sink.py 8025 /tmp/sink_stats.json

In script mode it writes its counters to the JSON file after every message, so
a measurement can read them while the sink runs.
"""
import json
import socket
import socketserver
import threading


class _Handler(socketserver.StreamRequestHandler):
    def _send(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode())
        self.wfile.flush()

    def handle(self):
        sink = self.server.sink
        sink._connection_opened()
        self._send("220 sink.local ESMTP ready")
        message = {"from": None, "recipients": []}
        while True:
            raw = self.rfile.readline()
            if not raw:
                break
            line = raw.decode(errors="replace").strip()
            upper = line.upper()
            if upper.startswith("EHLO") or upper.startswith("HELO"):
                self._send("250-sink.local")
                self._send("250-SIZE 10240000")
                self._send("250 AUTH PLAIN LOGIN")
            elif upper.startswith("AUTH"):
                self._send("235 2.7.0 Authentication successful")
            elif upper.startswith("MAIL FROM"):
                message = {"from": line, "recipients": []}
                self._send("250 2.1.0 Ok")
            elif upper.startswith("RCPT TO"):
                recipient = line.split(":", 1)[-1].strip().strip("<>")
                if recipient in sink.fail_recipients:
                    self._send("550 5.1.1 No such recipient")
                else:
                    message["recipients"].append(recipient)
                    self._send("250 2.1.5 Ok")
            elif upper == "DATA":
                self._send("354 End data with <CR><LF>.<CR><LF>")
                body_lines = []
                while True:
                    data_line = self.rfile.readline()
                    if not data_line or data_line.strip() == b".":
                        break
                    body_lines.append(data_line)
                sink._message_received(message["recipients"], b"".join(body_lines))
                self._send("250 2.0.0 Ok: queued")
            elif upper == "RSET":
                message = {"from": None, "recipients": []}
                self._send("250 2.0.0 Ok")
            elif upper == "NOOP":
                self._send("250 2.0.0 Ok")
            elif upper == "QUIT":
                self._send("221 2.0.0 Bye")
                break
            else:
                self._send("250 2.0.0 Ok")
        sink._connection_closed()


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class SMTPSink:
    """A local SMTP server that counts what it receives."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, stats_path: str = None):
        self.stats_path = stats_path
        self.fail_recipients = set()
        self.lock = threading.Lock()
        self.connections = 0
        self.open_connections = 0
        self.messages = 0
        self.recipients_seen = []
        self.bodies = []
        self.server = _Server((host, port), _Handler)
        self.server.sink = self
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    # ── counters ──────────────────────────────────────────────────────────────
    def _connection_opened(self):
        with self.lock:
            self.connections += 1
            self.open_connections += 1
        self._write_stats()

    def _connection_closed(self):
        with self.lock:
            self.open_connections -= 1
        self._write_stats()

    def _message_received(self, recipients, body):
        with self.lock:
            self.messages += 1
            self.recipients_seen.extend(recipients)
            if len(self.bodies) < 5:
                self.bodies.append(body.decode(errors="replace"))
        self._write_stats()

    def _write_stats(self):
        if not self.stats_path:
            return
        with self.lock:
            payload = {
                "connections": self.connections,
                "open_connections": self.open_connections,
                "messages": self.messages,
                "recipients": list(self.recipients_seen),
            }
        try:
            with open(self.stats_path, "w") as handle:
                json.dump(payload, handle)
        except OSError:
            pass

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        return False


if __name__ == "__main__":
    import sys
    import time

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8025
    stats = sys.argv[2] if len(sys.argv) > 2 else None
    sink = SMTPSink(port=port, stats_path=stats).start()
    print(f"sink listening on 127.0.0.1:{sink.port}", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        sink.stop()
