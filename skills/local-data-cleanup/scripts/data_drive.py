"""Move an encrypted image to the user's Google Drive and back through the signed-in Aside browser.

One `aside` call may take 120 seconds, so the image travels in parts. A page script can only use files in its own session
folder, so it tells a one-time address on this machine where that folder is, and this process copies the part in or out.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlsplit

from data_common import InputError

ASIDE = "aside"
CALL_SECONDS = 150
PART_BYTES = 32 * 1024 * 1024
PART_NAME = re.compile(r"\.part(\d{3})of(\d{3})$")
MAX_PARTS = 999
RESULT_MARK = "RESULT "
SCRIPT = r"""
const drive = 'https://drive.google.com/drive/';
const search = drive + 'search?q=' + encodeURIComponent('"' + job.name + '"');
const deadline = Date.now() + 100000;
const answer = r => console.log('RESULT ' + JSON.stringify(r));
const handOver = async () => {
  const r = await fetch(job.handoff + '?dir=' + encodeURIComponent(path.resolve('./artifacts')));
  if (!r.ok) throw new Error('the file could not be handed over');
};
const rowIds = p => p.locator('[data-id]').evaluateAll((all, name) => [...new Set(all
  .filter(e => e.outerHTML.includes(name)).map(e => e.getAttribute('data-id')))].filter(id => id && id.length > 20), job.name);
const find = async (p, tries) => {
  for (let i = 0; i < tries && Date.now() < deadline; i++) {
    if (i % 4 === 3) await p.goto(search, { waitUntil: 'domcontentloaded' });
    await sleep(1500);
    const ids = await rowIds(p);
    if (ids.length) return ids[0];
  }
  return null;
};
await fs.mkdir('./artifacts', { recursive: true });
const home = await openTab(drive + 'my-drive');
const signedIn = async () => {
  const labels = await home.locator('a[aria-label*="@"], button[aria-label*="@"]').evaluateAll(all => all.map(e => e.getAttribute('aria-label')));
  return (labels.join(' ').match(/[^\s()<>]+@[^\s()<>]+/) || [null])[0];
};
let account = null;
for (let i = 0; i < 10 && !account; i++) {
  await sleep(800);
  account = await signedIn();
}
if (!account || job.action === 'account') {
  answer({ account });
} else if (job.action === 'list') {
  const p = await openTab(search);
  await find(p, 8);
  const html = await p.locator('body').evaluate(e => e.outerHTML);
  answer({ account, names: [...new Set(html.match(new RegExp(job.name.replace(/[.]/g, '\\.') + '\\.part\\d{3}of\\d{3}', 'g')) || [])] });
} else if (job.action === 'upload' && account === job.account) {
  const p = await openTab(search);
  let id = await find(p, 2);
  if (!id) {
    await handOver();
    await home.locator('[guidedhelpid="new_menu_button"]').first().click();
    const waiting = home.waitForEvent('filechooser', { timeout: 15000 });
    await home.locator('[role=menuitem][jslog^="275109"]').first().click();
    const chooser = await waiting;
    if (await signedIn() !== job.account) throw new Error('the signed-in account changed');
    await chooser.setFiles('./artifacts/' + job.name);
    id = await find(p, 60);
  }
  answer({ account, stored: Boolean(id) });
} else if (job.action === 'download') {
  const id = await find(await openTab(search), 10);
  if (id) {
    const base = 'https://drive.usercontent.google.com/download?';
    let r = await fetch(base + 'export=download&id=' + id);
    if ((r.headers.get('content-type') || '').includes('text/html')) {
      const q = new URLSearchParams();
      for (const m of (await r.text()).matchAll(/<input type="hidden" name="([^"]+)" value="([^"]*)"/g)) q.set(m[1], m[2].replace(/&amp;/g, '&'));
      r = await fetch(base + q.toString());
    }
    if (!r.ok || (r.headers.get('content-type') || '').includes('text/html')) throw new Error('Drive returned no file');
    await fs.writeFile('./artifacts/' + job.name, Buffer.from(await r.arrayBuffer()));
    await handOver();
  }
  answer({ account, stored: Boolean(id) });
} else {
  answer({ account });
}
"""


class DriveError(Exception):
    """The browser could not finish the transfer."""


@contextmanager
def handoff(action: Callable[[str], None]) -> Iterator[str]:
    """Serve one secret local address, for one request, that runs `action` with the folder the page script names."""
    route = "/" + secrets.token_urlsafe(32)
    unused = [True]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            address = urlsplit(self.path)
            folder = parse_qs(address.query).get("dir", [""])[0]
            status = 404
            if unused and secrets.compare_digest(address.path, route) and os.path.isdir(folder):
                unused.clear()
                try:
                    action(folder)
                    status = 200
                except OSError:
                    status = 500
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_: Any) -> None:
            return

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{route}"
        finally:
            server.shutdown()
            thread.join()


def run_job(job: dict[str, str]) -> dict[str, Any]:
    if shutil.which(ASIDE) is None:
        raise InputError("the aside command is not installed, so the user has to upload and download the image by hand")
    with tempfile.TemporaryDirectory(prefix="drive-job-") as folder:
        script = os.path.join(folder, "job.js")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(f"const job = {json.dumps(job)};\n{SCRIPT}")
        try:
            done = subprocess.run(
                [ASIDE, "repl", "--file", script], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                timeout=CALL_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise DriveError(f"aside failed: {type(error).__name__}") from None
    lines = [line for line in done.stdout.splitlines() if line.startswith(RESULT_MARK)]
    if not lines:
        errors = [line for line in (done.stdout + done.stderr).splitlines() if "rror" in line] or ["no result"]
        raise DriveError(f"aside failed: {errors[0][:200]}")
    result = json.loads(lines[-1].removeprefix(RESULT_MARK))
    if not result["account"]:
        raise DriveError("no Google account is signed in; ask the user to sign in to Drive in Aside")
    return result


def copy_slice(source: str, start: int, target: str) -> None:
    with open(source, "rb") as reader, open(target, "xb") as writer:
        reader.seek(start)
        writer.write(reader.read(PART_BYTES))


def upload_part(image: str, account: str, name: str, start: int) -> None:
    with handoff(lambda folder: copy_slice(image, start, os.path.join(folder, name))) as address:
        result = run_job({"action": "upload", "name": name, "account": account, "handoff": address})
    if result["account"] != account:
        raise DriveError(f"Drive is signed in as {result['account']}, not as {account}")
    if not result.get("stored"):
        raise DriveError(f"{name} did not appear in Drive; run the command again to continue")


def run_account() -> tuple[dict[str, Any], int]:
    try:
        return {"command": "drive-account", "account": run_job({"action": "account"})["account"]}, 0
    except DriveError as error:
        return {"command": "drive-account", "error": str(error)}, 1


def run_upload(image: str, account: str) -> tuple[dict[str, Any], int]:
    if not os.path.isfile(image):
        raise InputError(f"{image} is not a file")
    base, size = os.path.basename(image), os.path.getsize(image)
    count = max(1, -(-size // PART_BYTES))
    if count > MAX_PARTS:
        raise InputError(f"the image needs {count} parts, more than {MAX_PARTS}")
    summary = {"command": "drive-upload", "name": base, "size": size, "parts": count}
    done = 0
    try:
        for index in range(count):
            upload_part(image, account, f"{base}.part{index + 1:03d}of{count:03d}", index * PART_BYTES)
            done += 1
    except DriveError as error:
        return {**summary, "uploaded": done, "error": str(error)}, 1
    return {**summary, "account": account, "uploaded": done}, 0


def part_count(name: str) -> int:
    names = run_job({"action": "list", "name": name}).get("names", [])
    counts = {int(match.group(2)) for match in map(PART_NAME.search, names) if match}
    if len(counts) != 1:
        raise DriveError(f"Drive holds no single set of parts of {name}")
    return counts.pop()


def download_part(name: str, target: str) -> None:
    with handoff(lambda folder: shutil.copyfile(os.path.join(folder, name), target)) as address:
        result = run_job({"action": "download", "name": name, "handoff": address})
    if not result.get("stored") or not os.path.isfile(target):
        raise DriveError(f"{name} is missing in Drive")


def run_download(name: str, out: str) -> tuple[dict[str, Any], int]:
    if os.path.basename(name) != name or not name.endswith(".dmg"):
        raise InputError("--name takes the file name of the image, such as session-records-20260105-090000.dmg")
    os.makedirs(out, mode=0o700, exist_ok=True)
    target = os.path.join(os.path.abspath(out), name)
    if os.path.lexists(target):
        raise InputError(f"{target} already exists")
    try:
        with tempfile.TemporaryDirectory(prefix="parts-", dir=out) as folder:
            count, joined = part_count(name), os.path.join(folder, "joined")
            with open(joined, "wb") as writer:
                for index in range(count):
                    part = os.path.join(folder, "part")
                    download_part(f"{name}.part{index + 1:03d}of{count:03d}", part)
                    with open(part, "rb") as reader:
                        shutil.copyfileobj(reader, writer)
                    os.unlink(part)
            os.replace(joined, target)
    except (OSError, DriveError) as error:
        return {"command": "drive-download", "error": str(error)}, 1
    return {"command": "drive-download", "file": target, "size": os.path.getsize(target), "parts": count}, 0
