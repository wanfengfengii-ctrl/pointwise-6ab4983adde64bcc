import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
import unittest
from urllib.parse import urlsplit

from desk.http_service import serve_desk
from tests.support import ClassroomTest, Response, RunningServer, exchange, post
from web.http_service import serve_web


@dataclass
class Transit:
    method: str
    path: str
    fields: dict | None
    hold: bool
    drop_reply: bool
    arrived: Event = field(default_factory=Event)
    release: Event = field(default_factory=Event)
    forwarded: Event = field(default_factory=Event)
    result: Response | None = None

    def matches(self, method, path, body):
        if (self.method, self.path) != (method, urlsplit(path).path):
            return False
        if self.fields is None:
            return True
        try:
            payload = json.loads(body) if body is not None else None
        except (UnicodeDecodeError, ValueError):
            return False
        return isinstance(payload, dict) and all(
            key in payload and payload[key] == value for key, value in self.fields.items())


class DeskGate(BaseHTTPRequestHandler):
    @staticmethod
    def install(server):
        server.gate_lock = Lock()
        server.gate_rule = None
        server.RequestHandlerClass = DeskGate

    @staticmethod
    def arm(server, method, path, *, fields=None, hold=False, drop_reply=False):
        rule = Transit(method, path, fields, hold, drop_reply)
        with server.gate_lock:
            if server.gate_rule is not None:
                raise RuntimeError("已有尚未命中的链路规则")
            server.gate_rule = rule
        return rule

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        link = self.server
        body = None
        headers = {}
        if self.command == "POST":
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            headers["Content-Type"] = self.headers.get("Content-Type", "application/json")
        with link.gate_lock:
            rule = link.gate_rule
            if rule is not None and rule.matches(self.command, self.path, body):
                link.gate_rule = None
            else:
                rule = None
        if rule is not None:
            rule.arrived.set()
            if rule.hold and not rule.release.wait(8):
                self.send_error(504, "Test relay was not released")
                return
        try:
            result = exchange(link.desk_port, self.command, self.path, body, headers)
        except (OSError, HTTPException):
            result = Response(502, b"{\"error\":\"desk_unreachable\"}", "application/json")
        if rule is not None:
            rule.result = result
            rule.forwarded.set()
            if rule.drop_reply:
                self.close_connection = True
                return
        self.send_response(result.status)
        self.send_header("Content-Type", result.content_type)
        self.send_header("Content-Length", str(len(result.body)))
        self.end_headers()
        try:
            self.wfile.write(result.body)
        except (BrokenPipeError, ConnectionResetError):
            pass


class FrozenClassroomProbe(ClassroomTest):
    def setUp(self):
        super().setUp()
        DeskGate.install(self.link.server)

    def test_answer_before_late_reveal(self):
        attempt, _ = self.start()
        self.arm_card(attempt, "paper")
        late = self.held_action("paper", "desk-yi", "yi")
        status = DeskGate.arm(self.link.server, "GET", "/status", drop_reply=True)
        answer = self.answer(attempt, "A")
        self.assertTrue(status.forwarded.is_set())
        self.assertEqual(status.result.data["state"], "open")
        self.assertEqual(answer.status, 201, answer.text)
        before = self.report(attempt_id=attempt).data
        revealed = late.deliver(self)
        self.assertEqual(revealed.status, 200, revealed.text)
        self.assertEqual(revealed.data["origin_action_id"], "desk-yi")
        self.assertEqual(self.report(attempt_id=attempt).data, before)
        self.assertEqual((before["card_state"], before["entries"]), ("unknown", []))
        print("普通交件：答卷已封，迟到实揭原号=" + revealed.data["origin_action_id"]
              + "，封存复盘的提示条数=" + str(len(before["entries"])))

    def test_late_ordinary_return(self):
        attempt, _ = self.start()
        self.arm_card(attempt, "paper")
        payload = self.action_fields("paper", "ordinary-return", "return", None)
        ticket = DeskGate.arm(self.link.server, "POST", "/action", fields=payload, hold=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            delivery = pool.submit(post, self.link.port, "/action", payload)
            try:
                self.assertTrue(ticket.arrived.wait(2))
                self.assertEqual(self.desk_status("paper").data["state"], "open")
                self.assertEqual(self.report(attempt_id=attempt).status, 404)
            finally:
                ticket.release.set()
            returned = delivery.result(timeout=5)
        self.assertTrue(ticket.forwarded.is_set())
        self.assertEqual(returned.status, 200, returned.text)
        self.assertEqual(returned.data["state"], "returned")
        reveal = self.action("paper", "desk-yi", face="yi")
        self.assertEqual(reveal.status, 409, reveal.text)
        self.assertEqual(self.report(attempt_id=attempt).status, 404)
        print("普通交回：卡况=" + returned.data["state"] + "，随后首揭=" + str(reveal.status))


class ReviewedClassroomProbe(ClassroomTest):
    """Real-request demonstration of reviewed hand-in: re-review, lost answer, withdraw."""

    def setUp(self):
        super().setUp()
        DeskGate.install(self.link.server)

    def start_reviewed(self):
        response = self.web_post("/start", {"version_id": self.sample, "mode": "reviewed"}, form=True)
        self.assertEqual(response.status, 201, response.text)
        return self.attribute(response, "attempt")

    def preview(self, attempt, fold_id="A"):
        return self.web_post("/answer/preview", {"attempt_id": attempt, "fold_id": fold_id})

    def confirm(self, attempt, preview_id, submission_id):
        return self.web_post("/answer", {"attempt_id": attempt, "preview_id": preview_id,
                                         "submission_id": submission_id})

    def withdraw(self, attempt, submission_id):
        return self.web_post("/answer/withdraw", {"attempt_id": attempt,
                                                  "submission_id": submission_id})

    def test_review_required_after_late_reveal(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, "paper")
        self.clue(attempt, "diagonal", "w1")
        first = self.preview(attempt)
        self.action("paper", "desk-yi", face="yi")
        stale = self.confirm(attempt, first.data["preview_id"], "sub-1")
        self.assertEqual((stale.status, stale.data["error"]), (409, "review_required"))
        self.assertEqual(self.report(attempt_id=attempt).status, 404)
        second = self.preview(attempt)
        signed = self.confirm(attempt, second.data["preview_id"], "sub-2")
        report = self.report(attempt_id=attempt).data
        self.assertEqual(signed.data["state"], "confirmed")
        print("核对交件·重审：迟到实揭后确认=" + str(stale.status) + "，"
              "重审答卷提示条数=" + str(len(report["entries"]))
              + "，最后来源=" + report["entries"][-1]["source"])

    def test_lost_answer_then_withdraw(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, "paper")
        preview = self.preview(attempt)
        lost = DeskGate.arm(self.link.server, "POST", "/review-lock",
                            fields={"submission_id": "sub-1"}, drop_reply=True)
        first = self.confirm(attempt, preview.data["preview_id"], "sub-1")
        self.assertTrue(lost.forwarded.is_set())
        self.assertEqual(first.data["state"], "pending")
        lookup = self.web_get(f"/answer/status?attempt_id={attempt}&submission_id=sub-1",
                              as_json=True)
        self.assertEqual(lookup.data["state"], "pending")
        withdrawn = self.withdraw(attempt, "sub-1")
        late = self.confirm(attempt, preview.data["preview_id"], "sub-1")
        reveal = self.action("paper", "late-first", face="yi")
        print("核对交件·失答核回：受理后待定=" + first.data["state"]
              + "，按号查回=" + lookup.data["state"]
              + "，撤回=" + withdrawn.data["state"]
              + "，迟到确认=" + late.data["state"]
              + "，原卡首揭=" + str(reveal.status))

    def test_confirm_wins_blocks_late_reveal(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, "paper")
        self.clue(attempt, "diagonal", "w1")
        preview = self.preview(attempt)
        signed = self.confirm(attempt, preview.data["preview_id"], "sub-1")
        blocked = self.action("paper", "late", face="yi")
        refused = self.withdraw(attempt, "sub-1")
        print("核对交件·确认：终局=" + signed.data["state"]
              + "，迟到首揭=" + str(blocked.status)
              + "，撤回=" + str(refused.status))


def serve(host, port, directory):
    if host != "127.0.0.1":
        raise ValueError("课堂服务只监听 127.0.0.1")
    with ExitStack() as resources:
        if directory is None:
            directory = Path(resources.enter_context(TemporaryDirectory(prefix="paper-runtime-")))
        else:
            directory.mkdir(parents=True, exist_ok=True)
        desk = RunningServer(serve_desk(directory / "desk.db", 0))
        resources.callback(desk.close)
        web = resources.enter_context(serve_web(directory / "web.db", port, f"http://127.0.0.1:{desk.port}"))
        print(f"课堂 http://{host}:{web.server_port}，桌端 http://{host}:{desk.port}", flush=True)
        try:
            web.serve_forever()
        except KeyboardInterrupt:
            pass


def main():
    parser = argparse.ArgumentParser(description="纸艺课堂运行和链路对照")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("frozen")
    commands.add_parser("reviewed")
    commands.add_parser("demo")
    launch = commands.add_parser("serve")
    launch.add_argument("--host", default="127.0.0.1")
    launch.add_argument("--port", type=int, default=8765)
    launch.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    if args.command == "serve":
        serve(args.host, args.port, args.data_dir)
        return 0
    if args.command == "demo":
        from tests.test_classroom import ClassroomFlowTests
        cases = (ClassroomFlowTests, FrozenClassroomProbe, ReviewedClassroomProbe)
    else:
        cases = (FrozenClassroomProbe if args.command == "frozen" else ReviewedClassroomProbe,)
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in cases)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
