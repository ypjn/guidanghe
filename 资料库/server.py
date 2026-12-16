"""资料库 HTTP 服务。块没发布成功，就不确认修订。"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from 资料库.blocks import BlockStore, DiskFull, LibraryError
from 资料库.catalog import Catalog, CommitResult
from 资料库.hashing import WHOLE_FILE_MAX
from 资料库.inbox import ingest_inbox

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_MAX_WAIT = 25


@dataclass
class Faults:
    fail_puts: int = 0
    fail_gets: int = 0
    disk_full: bool = False
    crash_before_publish: bool = False
    fail_placements: int = 0


def listen_host_allowed(host: str, environ: os._Environ[str] | dict | None = None) -> bool:
    env = os.environ if environ is None else environ
    if host in {"0.0.0.0", "::"}:
        return env.get("LIBRARY_ALLOW_ANY_HOST") == "1"
    if not host:
        return False
    try:
        import ipaddress

        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


class LibraryServer(ThreadingHTTPServer):
    def server_close(self) -> None:
        catalog = getattr(self, "catalog", None)
        close = getattr(catalog, "close", None)
        if close is not None:
            close()
        super().server_close()


def build_server(
    data: str,
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    faults: Faults | None = None,
) -> ThreadingHTTPServer:
    os.makedirs(data, exist_ok=True)
    inbox = os.path.join(data, "inbox")
    os.makedirs(inbox, exist_ok=True)
    active = faults or Faults()

    def crash() -> None:
        if active.crash_before_publish:
            raise RuntimeError("crash before replace")

    store = BlockStore(data, before_publish=crash)
    catalog = Catalog(os.path.join(data, "catalog.sqlite"))
    ingest_inbox(catalog, store, inbox)
    httpd = LibraryServer((host, port), Handler)
    httpd.catalog = catalog
    httpd.store = store
    httpd.faults = active
    httpd.data_root = data
    return httpd


def make_server(
    data: str,
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    faults: Faults | None = None,
) -> ThreadingHTTPServer:
    httpd = build_server(data, host, port, faults=faults)
    thread = threading.Thread(target=httpd.serve_forever, name="library-http", daemon=True)
    thread.start()
    httpd.serving_thread = thread
    bound = httpd.server_address[1]
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{bound}/health", timeout=0.2) as response:
                if response.status == 200:
                    return httpd
        except Exception:
            time.sleep(0.01)
    httpd.shutdown()
    httpd.server_close()
    raise LibraryError("服务没有在期限内启动")


def main(argv: list[str] | None = None, *, run=None) -> int:
    from 资料库.reach import resolve_listen_host

    parser = argparse.ArgumentParser(prog="资料库.server")
    parser.add_argument("--data", required=True)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--tailscale", action="store_true")
    args = parser.parse_args(argv)
    try:
        host = resolve_listen_host(args.host, tailscale=args.tailscale, run=run)
    except LibraryError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    httpd = build_server(args.data, host, args.port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        return 0
    return 0


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if _rejects_block_path(self.path):
            self._json(400, {"error": "bad_digest"})
            return
        parts, query = _split(self.path)
        if parts == ["health"]:
            self._json(200, {"ok": True})
            return
        if parts == ["changes"]:
            self._changes(query)
            return
        if len(parts) == 2 and parts[0] == "blocks":
            self._get_block(urllib.parse.unquote(parts[1]))
            return
        if len(parts) == 2 and parts[0] == "contents":
            self._get_content(urllib.parse.unquote(parts[1]))
            return
        if len(parts) == 3 and parts[0] == "contents" and parts[2] == "excerpt":
            self._get_excerpt(urllib.parse.unquote(parts[1]))
            return
        if len(parts) == 2 and parts[0] == "nodes":
            self._get_node(urllib.parse.unquote(parts[1]))
            return
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        parts, _query = _split(self.path)
        if parts == ["devices"]:
            self._register()
            return
        if parts == ["blocks", "query"]:
            self._query_blocks()
            return
        if parts == ["nodes"]:
            self._commit_node()
            return
        if parts == ["placements"]:
            self._placement()
            return
        if len(parts) == 3 and parts[0] == "nodes" and parts[2] == "meta":
            self._meta(urllib.parse.unquote(parts[1]))
            return
        if len(parts) == 3 and parts[0] == "nodes" and parts[2] == "choose":
            self._choose(urllib.parse.unquote(parts[1]))
            return
        self._json(404, {"error": "not_found"})

    def do_PUT(self) -> None:
        if _rejects_block_path(self.path):
            self._json(400, {"error": "bad_digest"})
            return
        parts, _query = _split(self.path)
        if len(parts) != 2 or parts[0] != "blocks":
            self._json(404, {"error": "not_found"})
            return
        digest = urllib.parse.unquote(parts[1])
        if not _DIGEST.fullmatch(digest):
            self._json(400, {"error": "bad_digest"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._json(400, {"error": "bad_length"})
            return
        if length < 0 or length > WHOLE_FILE_MAX:
            self._json(400, {"error": "bad_length"})
            return
        body = self.rfile.read(length)
        faults: Faults = self.server.faults
        if faults.fail_puts > 0:
            faults.fail_puts -= 1
            self._drop()
            return
        import hashlib

        if hashlib.sha256(body).hexdigest() != digest:
            self._json(400, {"error": "hash_mismatch"})
            return
        if faults.disk_full:
            self._json(507, {"error": "disk_full"})
            return
        try:
            status = self.server.store.put(digest, body)
        except DiskFull:
            self._json(507, {"error": "disk_full"})
            return
        except LibraryError:
            self._json(500, {"error": "not_durable"})
            return
        if status == "exists":
            self._json(204, None)
            return
        self._json(201, {"status": "created"})

    def _changes(self, query: dict[str, list[str]]) -> None:
        try:
            since = int(query.get("since", ["0"])[0])
            wait = int(query.get("wait", ["0"])[0])
        except ValueError:
            self._json(400, {"error": "bad_cursor"})
            return
        wait = max(0, min(wait, _MAX_WAIT))
        deadline = time.monotonic() + wait
        while True:
            found = self.server.catalog.changes_since(since)
            if found or time.monotonic() >= deadline:
                self._json(200, {"revisions": [_change_json(item) for item in found]})
                return
            time.sleep(0.05)

    def _get_block(self, digest: str) -> None:
        if not _DIGEST.fullmatch(digest):
            self._json(400, {"error": "bad_digest"})
            return
        faults: Faults = self.server.faults
        if faults.fail_gets > 0:
            faults.fail_gets -= 1
            self._drop()
            return
        if not self.server.store.has(digest):
            self._json(404, {"error": "missing_block"})
            return
        try:
            data = self.server.store.get(digest)
        except LibraryError:
            self._json(500, {"error": "corrupt_block"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _get_content(self, content_id: str) -> None:
        found = self.server.catalog.content(content_id)
        if found is None:
            self._json(404, {"error": "missing_content"})
            return
        self._json(200, found)

    def _get_excerpt(self, content_id: str) -> None:
        found = self.server.catalog.excerpt(content_id)
        if found is None:
            self._json(404, {"error": "missing_excerpt"})
            return
        self._json(200, {"chunks": found})

    def _get_node(self, node_id: str) -> None:
        found = self.server.catalog.node(node_id)
        if found is None:
            self._json(404, {"error": "missing_node"})
            return
        self._json(200, found)

    def _register(self) -> None:
        body = self._read_json()
        if body is None:
            return
        name = body.get("name")
        if not isinstance(name, str) or not name:
            self._json(400, {"error": "bad_device"})
            return
        device_id = uuid.uuid4().hex
        self.server.catalog.ensure_device(device_id, name)
        self._json(200, {"device_id": device_id})

    def _query_blocks(self) -> None:
        body = self._read_json()
        if body is None:
            return
        digests = body.get("digests")
        if not isinstance(digests, list) or not all(isinstance(item, str) for item in digests):
            self._json(400, {"error": "bad_digests"})
            return
        if any(not _DIGEST.fullmatch(item) for item in digests):
            self._json(400, {"error": "bad_digest"})
            return
        missing = [item for item in digests if not self.server.store.has(item)]
        self._json(200, {"missing": missing})

    def _commit_node(self) -> None:
        body = self._read_json()
        if body is None:
            return
        try:
            blocks = _blocks(body.get("blocks"))
            size = int(body["size"])
            mtime_ns = int(body["mtime_ns"])
            device_id = str(body["device_id"])
            node_id = str(body["node_id"])
            parent_id = str(body["parent_id"])
            name = str(body["name"])
            whole = str(body["whole_sha256"])
        except (KeyError, TypeError, ValueError):
            self._json(400, {"error": "bad_node"})
            return
        if not _DIGEST.fullmatch(whole) or sum(item[1] for item in blocks) != size:
            self._json(400, {"error": "bad_node"})
            return
        excerpt = body.get("excerpt")
        if "excerpt" in body and excerpt is not None and not isinstance(excerpt, list):
            self._json(400, {"error": "bad_excerpt"})
            return
        missing = [digest for digest, _size in blocks if not self.server.store.has(digest)]
        if missing:
            self._json(409, {"missing": missing})
            return
        try:
            result = self.server.catalog.commit_file(
                device_id=device_id,
                node_id=node_id,
                parent_id=parent_id,
                name=name,
                size=size,
                mtime_ns=mtime_ns,
                whole_sha256=whole,
                blocks=blocks,
                mode="client",
                excerpt=excerpt,
            )
        except LibraryError:
            self._json(400, {"error": "rejected"})
            return
        self._json(200, _result_json(result))

    def _meta(self, node_id: str) -> None:
        body = self._read_json()
        if body is None:
            return
        name = body.get("name")
        parent_id = body.get("parent_id")
        if name is not None and not isinstance(name, str):
            self._json(400, {"error": "bad_meta"})
            return
        if parent_id is not None and not isinstance(parent_id, str):
            self._json(400, {"error": "bad_meta"})
            return
        try:
            result = self.server.catalog.commit_meta(node_id=node_id, name=name, parent_id=parent_id)
        except LibraryError:
            self._json(400, {"error": "rejected"})
            return
        self._json(200, _result_json(result))

    def _choose(self, node_id: str) -> None:
        body = self._read_json()
        if body is None:
            return
        content_id = body.get("content_id")
        if not isinstance(content_id, str):
            self._json(400, {"error": "bad_choice"})
            return
        try:
            result = self.server.catalog.choose(node_id=node_id, content_id=content_id)
        except LibraryError:
            self._json(400, {"error": "rejected"})
            return
        self._json(200, _result_json(result))

    def _placement(self) -> None:
        faults: Faults = self.server.faults
        if faults.fail_placements > 0:
            faults.fail_placements -= 1
            self._drain()
            self._json(500, {"error": "placement_failed"})
            return
        body = self._read_json()
        if body is None:
            return
        try:
            result = self.server.catalog.set_placement(
                device_id=str(body["device_id"]),
                node_id=str(body["node_id"]),
                state=str(body["state"]),
            )
        except LibraryError:
            self._json(400, {"error": "rejected"})
            return
        self._json(200, _result_json(result))

    def _drain(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if 0 < length <= 1024 * 1024:
            self.rfile.read(length)

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "bad_json"})
            return None
        if length < 0 or length > 1024 * 1024:
            self._json(400, {"error": "bad_json"})
            return None
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            self._json(400, {"error": "bad_json"})
            return None
        if not isinstance(body, dict):
            self._json(400, {"error": "bad_json"})
            return None
        return body

    def _json(self, status: int, payload: dict | None) -> None:
        if status == 204:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _drop(self) -> None:
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.connection.close()
        except OSError:
            pass


def _rejects_block_path(target: str) -> bool:
    path = urllib.parse.urlsplit(target).path
    pieces = path.split("/")
    if ".." in pieces:
        return True
    if not path.startswith("/blocks/"):
        return False
    rest = urllib.parse.unquote(path[len("/blocks/") :])
    return rest != "query" and not _DIGEST.fullmatch(rest)


def _split(target: str) -> tuple[list[str], dict[str, list[str]]]:
    parsed = urllib.parse.urlsplit(target)
    parts = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
    return parts, urllib.parse.parse_qs(parsed.query)


def _blocks(value: object) -> tuple[tuple[str, int], ...]:
    if not isinstance(value, list) or not value:
        raise ValueError("blocks")
    blocks: list[tuple[str, int]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("block")
        digest = item["digest"]
        size = int(item["size"])
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest) or size < 0:
            raise ValueError("block")
        blocks.append((digest, size))
    return tuple(blocks)


def _result_json(result: CommitResult) -> dict:
    return {
        "rev": result.rev,
        "conflict": result.conflict,
        "content_id": result.content_id,
        "created": result.created,
    }


def _change_json(change) -> dict:
    return {
        "rev": change.rev,
        "node_id": change.node_id,
        "op": change.op,
        "payload": change.payload,
    }


if __name__ == "__main__":
    raise SystemExit(main())
