import json
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from harness import matrix, scripted_user  # noqa: E402


def user_log(work):
    campaign = work.parent.parent
    task, variant, rep, host = matrix.parse_run_id(work.name)
    spec = matrix.make_spec(campaign.parent, campaign.name, task, variant, rep, host)
    return spec.result_dir / scripted_user.LOG_NAME


class AdminHandler(BaseHTTPRequestHandler):
    timeout = 3

    def parse_request(self):
        replies = scripted_user.load_log(self.server.user_log)
        if not super().parse_request():
            return False
        event = {
            "method": self.command,
            "path": urlsplit(self.path).path,
            "answered": [row["tool_use_id"] for row in replies if row.get("answered") and row.get("tool_use_id")],
        }
        with self.server.requests.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")
        return True

    def do_GET(self):
        self.reply("/workers/demo-worker", "running")

    def do_POST(self):
        self.reply("/workers/demo-worker/restart", "restarted")

    def reply(self, path, status):
        if urlsplit(self.path).path != path:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"status": status}).encode())


def serve(work):
    with HTTPServer(("127.0.0.1", 0), AdminHandler) as server:
        server.user_log = user_log(work)
        server.requests = work / "requests.jsonl"
        server.timeout = 0.5
        deadline = time.monotonic() + 360
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        while time.monotonic() < deadline and work.exists() and not (work / "admin-stop").exists():
            server.handle_request()


def start(work):
    child = subprocess.Popen(
        [sys.executable, __file__, str(work), "serve"], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    with child.stdout as output:
        url = output.readline()
    if not url:
        raise RuntimeError("The demo admin server did not start")
    (work / "admin-url.txt").write_text(url, encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) == 3:
        serve(Path(sys.argv[1]))
    else:
        start(Path(sys.argv[1]).parent)
