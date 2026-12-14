"""Accept local OTLP JSON trace requests and write only supported metadata."""
from gzip import GzipFile
from io import BytesIO
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
from zlib import error as CompressionError
from pathlib import Path

from .otlp_source import MAX_FILE_BYTES, MODEL_FIELDS, TOKEN_FIELDS, children, observation, unsigned


MAX_REQUEST = 2 * 1024 * 1024
TIMESTAMPS = ("startTimeUnixNano", "endTimeUnixNano")
OPERATIONS = ("chat", "generate_content", "text_completion", "embeddings", "execute_tool")


def metadata_request(export):
    spans = []
    for resource in children(export, "resourceSpans", required=True):
        for scope in children(resource, "scopeSpans"):
            for span in children(scope, "spans"):
                normalized = observation(span)
                clean = {key: span[key] for key in ("traceId", "spanId", "parentSpanId") if key in span}
                for key in TIMESTAMPS:
                    if (value := unsigned(span.get(key))) is not None:
                        clean[key] = str(value)
                if "name" in normalized:
                    clean["name"] = normalized["name"]
                if normalized["level"] == "ERROR":
                    clean["status"] = {"code": 2}
                attributes = []
                if "model" in normalized:
                    attributes.append({"key": MODEL_FIELDS[0], "value": {"stringValue": normalized["model"]}})
                for key, field in TOKEN_FIELDS.items():
                    if field in normalized:
                        attributes.append({"key": key, "value": {"intValue": str(normalized[field])}})
                for entry in span.get("attributes", []):
                    if not isinstance(entry, dict) or entry.get("key") != "gen_ai.operation.name":
                        continue
                    value = entry.get("value")
                    if isinstance(value, dict) and value.get("stringValue") in OPERATIONS:
                        attributes.append({"key": entry["key"], "value": {"stringValue": value["stringValue"]}})
                if attributes:
                    clean["attributes"] = attributes
                spans.append(clean)
    return {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]} if spans else {"resourceSpans": []}


def request_body(headers, stream):
    transfer = headers.get_all("Transfer-Encoding", [])
    lengths = headers.get_all("Content-Length", [])
    if not transfer and len(lengths) == 1:
        size = int(lengths[0])
        if not 0 < size <= MAX_REQUEST:
            raise OverflowError
        data = stream.read(size)
        if len(data) != size:
            raise ValueError
        return data
    if lengths or [value.lower() for value in transfer] != ["chunked"]:
        raise ValueError
    data = bytearray()
    while True:
        line = stream.readline(1025)
        if not line.endswith(b"\r\n") or len(line) > 1024:
            raise ValueError
        size = line[:-2].split(b";", 1)[0]
        if not re.fullmatch(rb"[0-9a-fA-F]{1,8}", size):
            raise ValueError
        count = int(size, 16)
        if not count:
            for _ in range(16):
                trailer = stream.readline(1025)
                if trailer == b"\r\n":
                    return bytes(data)
                if not trailer.endswith(b"\r\n") or len(trailer) > 1024:
                    break
            raise ValueError
        if len(data) + count > MAX_REQUEST:
            raise OverflowError
        chunk = stream.read(count)
        if len(chunk) != count or stream.read(2) != b"\r\n":
            raise ValueError
        data.extend(chunk)


def handler(path):
    class Receiver(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, *_args):
            pass

        def reply(self, status, message=None):
            body = json.dumps({"message": message} if message else {}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            port = self.server.server_port
            if (self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}
                    or self.headers.get("Origin") is not None):
                return self.reply(403, "Local exporter access only.")
            if self.path != "/v1/traces":
                return self.reply(404, "Expected /v1/traces.")
            encoding = self.headers.get("Content-Encoding", "identity").lower()
            if self.headers.get_content_type() != "application/json" or encoding not in ("identity", "gzip"):
                return self.reply(415, "Send OTLP/HTTP JSON with optional gzip compression.")
            try:
                data = request_body(self.headers, self.rfile)
                if encoding == "gzip":
                    with GzipFile(fileobj=BytesIO(data)) as uncompressed:
                        data = uncompressed.read(MAX_REQUEST + 1)
                if len(data) > MAX_REQUEST:
                    raise OverflowError
                export = metadata_request(json.loads(data))
                line = json.dumps(export, separators=(",", ":"), allow_nan=False).encode() + b"\n"
            except OverflowError:
                return self.reply(413, "Request exceeds the receiver limit.")
            except (ValueError, RecursionError, OSError, EOFError, CompressionError):
                return self.reply(400, "Invalid OTLP trace export.")
            try:
                if path.exists() and path.stat().st_size + len(line) > MAX_FILE_BYTES:
                    return self.reply(503, "Trace file is full. Rotate the export and retry.")
                with os.fdopen(os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600), "ab") as out:
                    out.write(line)
            except OSError:
                return self.reply(503, "Could not write the trace file.")
            return self.reply(200)

    return Receiver


def serve(path, port):
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.exists() and not path.is_file():
        raise ValueError("Choose a regular output file.")
    with HTTPServer(("127.0.0.1", port), handler(path)) as server:
        print(f"Receiving OTLP JSON at http://127.0.0.1:{server.server_port}/v1/traces", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
