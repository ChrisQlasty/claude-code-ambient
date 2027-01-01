"""Use a phone on the same Wi-Fi as a remote-controlled camera for filming effects.

    uv run python spikes/phone_camera.py serve --dir DIR      # prints the URL to open on the phone
    uv run python spikes/phone_camera.py set --dir DIR '[{"exposureMode": "manual"}]'
    uv run python spikes/phone_camera.py take --dir DIR -- uv run ambient simulate Stop

`take` starts recording on the phone, runs the command, stops, and prints the saved clip's path.
Browsers only allow camera access over HTTPS, hence the throwaway self-signed certificate (the
phone shows a warning once). Everything is behind a random URL token, and the endpoints that
control recording only answer to this machine.
"""

import argparse
import json
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MAX_CLIP = 500 * 1024 * 1024
PHONE_TIMEOUT = 5.0  # seconds without a poll before the phone counts as gone

PAGE = """<!doctype html><meta charset="utf-8"><title>Ambient camera</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{margin:0;background:#111;color:#eee;font:16px system-ui;text-align:center}
video{width:100%;max-height:75vh;background:#000}
button{font-size:20px;padding:14px 28px;margin:12px;border-radius:10px;border:0}
#s{padding:8px;overflow-wrap:anywhere}.rec{background:#a00}
</style>
<video id="v" playsinline muted autoplay></video>
<div id="s">Tap start, then point the camera at all the lights.</div>
<button id="b">Start camera</button>
<script>
const $ = id => document.getElementById(id);
const say = (text, rec) => { $('s').textContent = text; $('s').className = rec ? 'rec' : ''; };
const PAGE_ID = '__PAGE_ID__';
let stream, recorder, state = 'ready', take = 0, info = {};
async function wake() { try { await navigator.wakeLock.request('screen'); } catch (e) {} }
// Auto exposure and white balance hide the brightness and color changes being measured, but what
// a phone accepts varies (some go black in manual mode), so the constraints are set remotely.
let applied = 0;
async function configure(version, constraints) {
  applied = version;
  const track = stream.getVideoTracks()[0];
  info.error = null;
  for (const c of constraints) {
    try { await track.applyConstraints({advanced: [c]}); } catch (e) { info.error = String(e); }
  }
  report();
}
function report() {
  const track = stream.getVideoTracks()[0];
  info.applied = applied;
  info.settings = track.getSettings();
  info.caps = track.getCapabilities ? track.getCapabilities() : {};
}
async function start(id) {
  take = id;
  state = 'starting';
  report();
  const type = ['video/mp4', 'video/webm'].find(t => MediaRecorder.isTypeSupported(t));
  const chunks = [];
  recorder = new MediaRecorder(stream, {mimeType: type, videoBitsPerSecond: 12e6});
  recorder.ondataavailable = e => chunks.push(e.data);
  recorder.onstart = () => { state = 'recording'; say('Recording ' + id, true); };
  recorder.onstop = async () => {
    state = 'uploading'; say('Sending ' + id);
    try {
      const r = await fetch('clip/' + id, {method: 'POST', body: new Blob(chunks, {type})});
      say(r.ok ? 'Sent ' + id + '. Keep the phone still.' : 'Upload failed: ' + r.status);
    } catch (e) { say('Upload failed: ' + e); }
    state = 'ready';
  };
  recorder.start();
}
async function poll() {
  try {
    const r = await fetch('poll', {method: 'POST', body: JSON.stringify({state, take, info})});
    const {take: want, version, constraints, page} = await r.json();
    if (page !== PAGE_ID && state === 'ready') { location.reload(); return; }
    if (version !== applied && state === 'ready') await configure(version, constraints);
    if (want && want !== take && state === 'ready') await start(want);
    else if (!want && state === 'recording') { state = 'stopping'; recorder.stop(); }
  } catch (e) { state = state === 'starting' ? 'ready' : state; say('Problem: ' + e); }
  setTimeout(poll, 250);
}
const open = async () => {
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: false, video: {
      facingMode: 'environment', width: {ideal: 1280}, height: {ideal: 720},
      frameRate: {ideal: 60}}});
  } catch (e) { say('No camera: ' + e); return; }
  $('v').srcObject = stream;
  $('b').remove();
  sessionStorage.auto = 1;
  info.agent = navigator.userAgent;
  document.addEventListener('visibilitychange', wake);
  wake();
  say('Connected. Prop the phone up and keep this page open.');
  poll();
};
$('b').onclick = open;
if (sessionStorage.auto) open();  // reloaded remotely
</script>"""


class Camera:
    """What we want the phone to do, and what it last reported."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.lock = threading.Lock()
        self.next_take = int(time.time())  # unique across restarts, so clips aren't overwritten
        self.want = 0
        self.page = secrets.token_hex(4)  # a new one makes the phone reload the page
        self.version = 0
        self.constraints: list[dict[str, Any]] = []
        self.seen = 0.0
        self.phone: dict[str, Any] = {}
        self.clips: dict[int, str] = {}

    def status(self) -> dict[str, Any]:
        online = time.monotonic() - self.seen < PHONE_TIMEOUT
        return {
            "online": online,
            "phone": self.phone,
            "want": self.want,
            "version": self.version,
            "clips": self.clips,
        }


def make_handler(camera: Camera, token: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _route(self) -> str | None:
            _, _, rest = self.path.partition("/")
            given, slash, route = rest.partition("/")
            if slash and secrets.compare_digest(given.encode(), token.encode()):
                return route
            self._reply(404, b"not found", "text/plain")
            return None

        def _reply(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, code: int = 200) -> None:
            self._reply(code, json.dumps(data).encode(), "application/json")

        def do_GET(self) -> None:
            route = self._route()
            if route == "":
                self._reply(
                    200,
                    PAGE.replace("__PAGE_ID__", camera.page).encode(),
                    "text/html; charset=utf-8",
                )
            elif route is not None:
                self._json({}, 404)

        def do_POST(self) -> None:
            route = self._route()
            if route is None:
                return
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 <= size <= MAX_CLIP:
                self.close_connection = True
                self._json({}, 413)
            elif route == "poll":
                camera.phone = json.loads(self.rfile.read(size))
                camera.seen = time.monotonic()
                self._json(
                    {
                        "take": camera.want,
                        "version": camera.version,
                        "constraints": camera.constraints,
                        "page": camera.page,
                    }
                )
            elif route.startswith("clip/") and route[5:].isdigit():
                self._save(int(route[5:]), size)
            elif (
                route in ("start", "stop", "status", "set")
                and self.client_address[0] == "127.0.0.1"
            ):
                body = self.rfile.read(size)
                with camera.lock:
                    if route == "start":
                        camera.next_take += 1
                        camera.want = camera.next_take
                    elif route == "stop":
                        camera.want = 0
                    elif route == "set":
                        camera.constraints = json.loads(body)
                        camera.version = time.time_ns() // 1_000_000
                    self._json(camera.status())
            else:
                self._json({}, 404)

        def _save(self, take: int, size: int) -> None:
            suffix = "webm" if "webm" in (self.headers.get("Content-Type") or "") else "mp4"
            path = camera.folder / f"take-{take}.{suffix}"
            with path.open("wb") as out:
                while size > 0 and (chunk := self.rfile.read(min(size, 1 << 20))):
                    out.write(chunk)
                    size -= len(chunk)
            if size:
                path.unlink()
                return
            camera.clips[take] = str(path)
            self._json({})

    return Handler


def lan_ip() -> str:
    # Connecting a UDP socket sends nothing; it only picks the outgoing interface.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("192.0.2.1", 9))
        return str(sock.getsockname()[0])


def serve(folder: Path, port: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    ip, session = lan_ip(), folder / "session.json"
    # Kept across restarts, so the page open on the phone stays valid.
    token = json.loads(session.read_text())["token"] if session.exists() else secrets.token_hex(5)
    cert, key = folder / "cert.pem", folder / "key.pem"
    if not cert.exists():
        subprocess.run(
            [
                *("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "7"),
                *("-subj", "/CN=ambient-camera"),
                *("-addext", f"subjectAltName=IP:{ip},IP:127.0.0.1"),
                *("-keyout", str(key), "-out", str(cert)),
            ],
            check=True,
            capture_output=True,
        )
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(Camera(folder), token))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    # Handshake in the request's thread, so one stalled client can't block the others.
    server.socket = context.wrap_socket(
        server.socket, server_side=True, do_handshake_on_connect=False
    )
    session.write_text(json.dumps({"url": f"https://127.0.0.1:{port}/{token}/", "token": token}))
    session.chmod(0o600)
    print(f"Open on the phone: https://{ip}:{port}/{token}/", flush=True)
    server.serve_forever()


Call = Callable[..., dict[str, Any]]


def connect(folder: Path) -> Call:
    base = json.loads((folder / "session.json").read_text())["url"]
    context = ssl.create_default_context(cafile=str(folder / "cert.pem"))

    def call(route: str, data: Any = None) -> dict[str, Any]:
        request = urllib.request.Request(
            base + route, data=json.dumps(data).encode(), method="POST"
        )
        with urllib.request.urlopen(request, context=context, timeout=10) as response:
            reply: dict[str, Any] = json.load(response)
            return reply

    return call


def waiter(call: Call) -> Call:
    def wait(check: Any, what: str, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check(status := call("status")):
                return status
            time.sleep(0.1)
        raise SystemExit(f"timed out waiting for {what}: {call('status')}")

    return wait


def configure(folder: Path, constraints: list[dict[str, Any]]) -> None:
    """Apply camera constraints on the phone, in order, and print what it reports back."""
    call = connect(folder)
    call("set", constraints)
    applied = waiter(call)(
        lambda s: s["online"] and s["phone"].get("info", {}).get("applied") == s["version"],
        "the phone",
        10,
    )
    print(json.dumps(applied["phone"]["info"]))


def take(folder: Path, command: list[str], margin: float) -> int:
    call = connect(folder)
    wait = waiter(call)
    wait(lambda s: s["online"] and s["phone"].get("state") == "ready", "the phone", 10)
    number = call("start")["want"]
    try:
        status = wait(
            lambda s: s["phone"]["take"] == number and s["phone"]["state"] == "recording",
            "recording to start",
            10,
        )
        time.sleep(margin)
        code = subprocess.run(command).returncode if command else 0
        time.sleep(margin)
    finally:
        call("stop")
    status = wait(lambda s: str(number) in s["clips"], "the clip", 60)
    print(json.dumps({"clip": status["clips"][str(number)], "phone": status["phone"]["info"]}))
    return code


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("serve", "take", "set"):
        sub = commands.add_parser(name)
        sub.add_argument("--dir", type=Path, required=True, help="where clips are saved")
        if name == "serve":
            sub.add_argument("--port", type=int, default=8443)
        elif name == "set":
            sub.add_argument("constraints", type=json.loads, help="JSON list of constraints")
        else:
            sub.add_argument("--margin", type=float, default=1.5, help="seconds before and after")
            sub.add_argument("command", nargs="*")
    args = parser.parse_args()
    if args.action == "take":
        sys.exit(take(args.dir, args.command, args.margin))
    if args.action == "set":
        configure(args.dir, args.constraints)
        return
    if not shutil.which("openssl"):
        sys.exit("openssl is required")
    serve(args.dir, args.port)


if __name__ == "__main__":
    main()
