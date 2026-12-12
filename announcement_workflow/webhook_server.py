"""Local mock webhook (stdlib only). Binds to 127.0.0.1 - never exposed.

  POST /webhook            body = event JSON  -> validates, drafts, parks as PENDING_APPROVAL
  POST /approve/<event_id> body = {"decision": "approve"|"reject", "reviewer": "name", "reason": "..."}
  GET  /status/<event_id>  -> stored record
  GET  /health
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .workflow import AnnouncementWorkflow

MAX_BODY = 64 * 1024


def make_handler(workflow: AnnouncementWorkflow):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict) -> None:
            payload = json.dumps(body, indent=2).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _read_json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return None, "body too large"
            try:
                return json.loads(self.rfile.read(length) or b"null"), None
            except json.JSONDecodeError as exc:
                return None, f"malformed JSON: {exc}"

        def do_POST(self):  # noqa: N802
            body, error = self._read_json()
            if self.path == "/webhook":
                if error:  # still routed through the workflow so it is logged as rejected
                    res = workflow.run({"payload": error})
                    return self._send(400, res.to_dict())
                res = workflow.run(body, approver=None)  # human approval happens via /approve
                code = {"REJECTED_INVALID": 422, "CONFLICT_REJECTED": 409}.get(res.status, 202)
                return self._send(code, res.to_dict())
            if self.path.startswith("/approve/"):
                if error or not isinstance(body, dict) or body.get("decision") not in ("approve", "reject"):
                    return self._send(400, {"error": "body must be {decision: approve|reject, reviewer: str}"})
                reviewer = str(body.get("reviewer") or "").strip()
                if not reviewer:
                    return self._send(400, {"error": "reviewer is required"})
                eid = self.path.rsplit("/", 1)[1]
                res = workflow.decide(eid, body["decision"] == "approve", reviewer, str(body.get("reason", "")))
                return self._send(404 if res.status == "NOT_PENDING" else 200, res.to_dict())
            self._send(404, {"error": "not found"})

        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                return self._send(200, {"ok": True})
            if self.path.startswith("/status/"):
                rec = workflow.store.get(self.path.rsplit("/", 1)[1])
                if not rec:
                    return self._send(404, {"error": "unknown event_id"})
                return self._send(200, {k: rec.get(k) for k in ("status", "attempts", "message_id", "approval",
                                                                   "last_error", "updated_at")})
            self._send(404, {"error": "not found"})

        def log_message(self, *args):  # keep console quiet; the JSONL log is the record
            pass

    return Handler


def serve(workdir: str, port: int) -> None:
    wf = AnnouncementWorkflow(workdir)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(wf))
    print(f"mock webhook listening on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
