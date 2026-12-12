"""`theseus app`: compare two CAD files by dragging them into a browser window.

A small web server on this computer only (127.0.0.1, a random port, and a random token in every
URL so other websites open in the same browser can't drive it). Dropped files are written to a
temporary folder, compared, and deleted; nothing is sent anywhere. Reports stay viewable until
the app is closed.
"""

from __future__ import annotations

import email.parser
import email.policy
import html
import json
import mimetypes
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import theseus
from theseus import style
from theseus.compare import DEFAULT_THRESHOLDS, Thresholds
from theseus.formats import extensions
from theseus.local import compare_files, summary_lines

MAX_UPLOAD_MB = 500
_JOB = re.compile(r"^[A-Za-z0-9_-]{1,64}$")  # the page's name for one comparison, to ask how it's going


class App:
    def __init__(self, thresholds: Thresholds = DEFAULT_THRESHOLDS, units: str | None = None,
                 host: str = "127.0.0.1", port: int = 0, technical: bool = False):
        self.token = secrets.token_urlsafe(16)
        self.workdir = tempfile.mkdtemp(prefix="theseus-app-")
        self.thresholds, self.units, self.technical = thresholds, units, technical
        self._lock = threading.Lock()
        self._count = 0
        self.jobs: dict[str, dict] = {}  # job -> {"stage": ..., "summary": [...] once the text is ready}
        self.last_seen = time.monotonic()  # the last request from a browser
        self.busy = 0                      # comparisons running now
        app = self

        class Handler(_Handler):
            owner = app

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.server.daemon_threads = True

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/{self.token}/"

    def serve_forever(self) -> None:
        try:
            self.server.serve_forever()
        finally:
            self.close()

    def serve_until_idle(self, idle_s: float, check_s: float = 15.0) -> None:
        """serve_forever(), but stop once no page has asked for anything for idle_s seconds and no
        comparison is running. For the desktop shortcut, which has no terminal to press Ctrl+C in:
        an open drop page pings every minute, so this only happens after its tab is closed."""
        stop = threading.Event()

        def watch() -> None:
            while not stop.wait(check_s):
                with self._lock:
                    idle = not self.busy and time.monotonic() - self.last_seen > idle_s
                if idle:
                    self.server.shutdown()
                    return

        threading.Thread(target=watch, daemon=True).start()
        try:
            self.serve_forever()
        finally:
            stop.set()

    def close(self) -> None:
        self.server.server_close()
        shutil.rmtree(self.workdir, ignore_errors=True)

    def progress(self, job: str) -> dict | None:
        """How comparison `job` is going: {"stage": "loading" | "comparing" | "drawing",
        "summary": the text answer once it exists, before the pictures}. None if unknown."""
        with self._lock:
            state = self.jobs.get(job)
            return dict(state) if state is not None else None

    def compare(self, uploads: dict[str, tuple[str, bytes]], technical: bool | None = None,
                job: str | None = None) -> dict:
        """uploads: field ("old"/"new") -> (file name, content). Returns the JSON for the page.
        technical: the face-level wording instead of plain sentences (default: the app's setting).
        job: the page's name for this comparison, for progress() while it runs."""
        technical = self.technical if technical is None else technical

        def update(**changes) -> None:
            if job:
                with self._lock:
                    self.jobs.setdefault(job, {"stage": "loading", "summary": None}).update(changes)

        update(stage="loading")
        with self._lock:
            self.busy += 1
            self._count += 1
            run = f"r{self._count}"
        upload_dir = os.path.join(self.workdir, "uploads", run)
        out_dir = os.path.join(self.workdir, run)
        paths: dict[str, str | None] = {"old": None, "new": None}
        names: dict[str, str | None] = {"old": None, "new": None}
        try:
            for field, (name, content) in uploads.items():
                name = os.path.basename(name.replace("\\", "/")) or field
                folder = os.path.join(upload_dir, field)
                os.makedirs(folder)
                paths[field] = os.path.join(folder, name)
                names[field] = name
                with open(paths[field], "wb") as f:
                    f.write(content)
            if names["old"] and names["old"] == names["new"]:
                names["old"] += " (old)"
            report, results, errors = compare_files(paths["old"], paths["new"], out_dir, units=self.units,
                                                    thresholds=self.thresholds, names=(names["old"], names["new"]),
                                                    technical=technical,
                                                    on_text=lambda lines: update(summary=lines),
                                                    on_stage=lambda stage: update(stage=stage))
        finally:
            shutil.rmtree(upload_dir, ignore_errors=True)  # the uploads; the report folder stays
            with self._lock:
                self.busy -= 1
                self.last_seen = time.monotonic()
                if job:
                    self.jobs.pop(job, None)
        return {"report": f"/{self.token}/{run}/report.html",
                "summary": summary_lines(results, {}, self.thresholds, technical), "errors": errors}


def parse_multipart(content_type: str, body: bytes) -> dict[str, tuple[str, bytes]]:
    """Files from a multipart/form-data body: field name -> (file name, content). (The `cgi`
    module that used to do this is gone from Python 3.13; the email parser reads the same format.)"""
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + body)
    files = {}
    if not message.is_multipart():
        return files
    for part in message.iter_parts():
        field = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        if field and filename:
            files[field] = (filename, part.get_payload(decode=True) or b"")
    return files


class _Handler(BaseHTTPRequestHandler):
    owner: App

    def log_message(self, format, *args):  # keep the terminal for results, not access logs
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _route(self) -> str | None:
        """The path after the token, or None if the token is missing or wrong."""
        path = urllib.parse.urlsplit(self.path).path
        prefix = f"/{self.owner.token}/"
        if not path.startswith(prefix):
            return None
        with self.owner._lock:
            self.owner.last_seen = time.monotonic()
        return path[len(prefix):]

    def do_GET(self):
        rest = self._route()
        if rest is None:
            return self._send(404, b"not found", "text/plain")
        if rest == "ping":  # the open drop page saying it's still there
            return self._send(204, b"", "text/plain")
        if rest == "progress":
            job = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("job", [""])[0]
            state = self.owner.progress(job) if _JOB.match(job) else None
            return self._json(200, state or {"stage": None, "summary": None})
        if rest == "":
            page = _PAGE.replace("{base}", style.BASE_CSS).replace("{favicon}", style.FAVICON).replace(
                "{theme_script}", style.THEME_SCRIPT).replace(
                "{header}", style.header("v" + html.escape(theseus.__version__) + " · runs on this computer")).replace(
                "{accept}", ",".join(extensions())).replace("{max_mb}", str(MAX_UPLOAD_MB))
            return self._send(200, page.encode(), "text/html; charset=utf-8")
        # A finished report or one of its images/viewer.
        root = os.path.realpath(self.owner.workdir)
        target = os.path.realpath(os.path.join(root, urllib.parse.unquote(rest)))
        if not target.startswith(root + os.sep) or os.sep + "uploads" + os.sep in target[len(root):] \
                or not os.path.isfile(target):
            return self._send(404, b"not found", "text/plain")
        with open(target, "rb") as f:
            body = f.read()
        kind = mimetypes.guess_type(target)[0] or "application/octet-stream"
        self._send(200, body, kind + ("; charset=utf-8" if kind.startswith("text/") else ""))

    def do_POST(self):
        if self._route() != "compare":
            return self._send(404, b"not found", "text/plain")
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD_MB * 1024 * 1024:
            return self._json(413, {"error": f"files are larger than {MAX_UPLOAD_MB} MB in total"})
        body = self.rfile.read(length)
        uploads = {k: v for k, v in parse_multipart(self.headers.get("Content-Type", ""), body).items()
                   if k in ("old", "new")}
        if not uploads:
            return self._json(400, {"error": "drop at least one file"})
        try:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            technical = query["technical"][0] == "1" if "technical" in query else None
            job = query.get("job", [""])[0]
            self._json(200, self.owner.compare(uploads, technical, job if _JOB.match(job) else None))
        except Exception as e:  # report it on the page rather than leave it spinning
            self._json(500, {"error": f"comparison failed: {e}"})


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>theseus — compare CAD files</title>
{favicon}
{theme_script}
<style>
{base}
main { max-width:880px; margin:0 auto; padding:16px 20px 40px; }
h1 { margin:0 0 6px; font-size:26px; font-weight:650; letter-spacing:-0.3px; }
p.lead { color:var(--muted); margin:0 0 24px; max-width:620px; }
.drops { display:grid; grid-template-columns:1fr 1fr; gap:14px; }
@media (max-width:640px) { .drops { grid-template-columns:1fr; } }
.drop { background:var(--sheet); border:1.5px dashed var(--dash); border-radius:10px; padding:26px 16px; text-align:center;
  cursor:pointer; min-height:160px; display:flex; flex-direction:column; justify-content:center; align-items:center; gap:6px;
  transition:border-color .15s, background .15s; }
.drop:hover { border-color:var(--ink); }
.drop.over { border-color:var(--accent); background:var(--drop-over); }
.drop.has { border-style:solid; border-color:var(--ink); }
#drop-new.has { border-color:var(--accent); }
.drop .label { font:600 11px var(--mono); letter-spacing:1.2px; color:var(--muted); }
.drop .file { font:15px var(--mono); color:var(--link); word-break:break-all; }
.drop.has .file { color:var(--ink); }
.drop .hint { color:var(--muted); font-size:13px; }
.actions { display:flex; align-items:center; gap:16px; flex-wrap:wrap; margin-top:16px; }
#go { flex:1; min-width:200px; padding:12px 22px; font-size:16px; }
.option { color:var(--muted); font-size:14px; display:flex; align-items:center; gap:6px; }
#status { margin-top:18px; }
#status .card { padding:14px 18px; }
#status ul { margin:0 0 12px; padding-left:20px; } #status li { margin:4px 0; }
.took { color:var(--muted); margin-left:10px; font-family:var(--mono); font-size:13px; }
.clock, .took { font-variant-numeric:tabular-nums; } .clock { font-family:var(--mono); }
.error { color:var(--deleted); }
.spinner { display:inline-block; width:14px; height:14px; border:2px solid var(--line); border-top-color:var(--accent);
  border-radius:50%; animation:spin 0.8s linear infinite; vertical-align:-2px; margin-right:8px; }
@keyframes spin { to { transform:rotate(360deg); } }
footer { margin-top:36px; border-top:1px solid var(--line); padding-top:14px; }
input[type=file] { display:none; }
</style></head>
<body><main>
{header}
<h1>Compare two CAD files</h1>
<p class="lead">Drop the old and the new version of a part. You'll see what changed in plain words: which hole got wider, which wall moved, by how much.</p>
<div class="drops">
  <label class="drop" id="drop-old"><span class="label">OLD VERSION</span><span class="file">drop a file or click to choose</span>
    <span class="hint">optional: leave empty to just look at the new file</span><input type="file" id="old" accept="{accept}"></label>
  <label class="drop" id="drop-new"><span class="label">NEW VERSION</span><span class="file">drop a file or click to choose</span>
    <span class="hint">STEP, IGES, BREP, STL, 3MF, OBJ, PLY, OFF, GLB</span><input type="file" id="new" accept="{accept}"></label>
</div>
<div class="actions">
  <button class="btn" id="go" disabled>Compare</button>
  <label class="option"><input type="checkbox" id="technical"> Technical wording (faces, planes, offsets)</label>
</div>
<div id="status"></div>
<footer>Runs entirely on this computer: files are compared locally and deleted afterwards; nothing is uploaded
anywhere. Up to {max_mb} MB per comparison.</footer>
</main>
<script>
const files = { old: null, new: null };
const go = document.getElementById("go"), status = document.getElementById("status");
function set(which, file) {
  files[which] = file;
  const box = document.getElementById("drop-" + which);
  box.classList.toggle("has", !!file);
  box.querySelector(".file").textContent = file ? file.name : "drop a file or click to choose";
  go.disabled = !files.new && !files.old;
}
for (const which of ["old", "new"]) {
  const box = document.getElementById("drop-" + which), input = document.getElementById(which);
  input.addEventListener("change", () => set(which, input.files[0] || null));
  box.addEventListener("dragover", e => { e.preventDefault(); box.classList.add("over"); });
  box.addEventListener("dragleave", () => box.classList.remove("over"));
  box.addEventListener("drop", e => {
    e.preventDefault(); box.classList.remove("over");
    const dropped = [...e.dataTransfer.files];
    if (dropped.length >= 2) { set("old", dropped[0]); set("new", dropped[1]); }  // both at once: first is old
    else if (dropped.length === 1) set(which, dropped[0]);
  });
}
setInterval(() => fetch("ping").catch(() => {}), 60000);  // keeps a shortcut-started theseus running while this page is open
function escape(s) { const d = document.createElement("div"); d.textContent = s; return d.innerHTML; }
const STAGES = { loading: "Reading the files", comparing: "Comparing the shapes", drawing: "Drawing the pictures" };
function clock(ms) {  // m:ss.hh, hundredths, like a phone's stopwatch
  const s = Math.floor(ms / 1000);
  return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") + "." + String(Math.floor(ms % 1000 / 10)).padStart(2, "0");
}
function list(lines) { return lines && lines.length ? "<ul>" + lines.map(s => "<li>" + escape(s) + "</li>").join("") + "</ul>" : ""; }
go.addEventListener("click", async () => {
  const form = new FormData();
  for (const which of ["old", "new"]) if (files[which]) form.append(which, files[which], files[which].name);
  go.disabled = true;
  const job = Math.random().toString(36).slice(2) + Date.now().toString(36), started = Date.now();
  let state = { stage: "loading", summary: null }, polling = false;
  const show = () => {
    const step = STAGES[state.stage] || "Sending the files";
    status.innerHTML = '<div class="card">' + list(state.summary) + '<p style="margin:0"><span class="spinner"></span>' + step +
      '… <span class="clock">' + clock(Date.now() - started) + "</span>" +
      (state.summary ? " — the result above is ready; the pictures follow" : "") + "</p></div>";
  };
  show();
  let ticking = true;  // the clock runs every frame; the page itself is redrawn once a second
  const tick = () => { if (!ticking) return; const c = status.querySelector(".clock");
    if (c) c.textContent = clock(Date.now() - started); requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
  const timer = setInterval(async () => {
    show();
    if (polling) return;
    polling = true;
    try { const r = await fetch("progress?job=" + job); if (r.ok) { const s = await r.json(); if (s.stage) state = s; } }
    catch (e) {} finally { polling = false; }
  }, 1000);
  try {
    const technical = document.getElementById("technical").checked ? "1" : "0";
    const response = await fetch("compare?technical=" + technical + "&job=" + job, { method: "POST", body: form });
    clearInterval(timer); ticking = false;
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || response.statusText);
    const items = data.summary.concat(data.errors).map(s => "<li>" + escape(s) + "</li>").join("");
    status.innerHTML = '<div class="card">' + (items ? "<ul>" + items + "</ul>" : "") +
      '<a class="btn" href="' + data.report + '">Open the full report →</a> <span class="took">took ' +
      clock(Date.now() - started) + "</span></div>";
  } catch (err) {
    clearInterval(timer); ticking = false;
    status.innerHTML = '<div class="card"><p class="error" style="margin:0">' + escape(String(err.message || err)) + "</p></div>";
  } finally {
    go.disabled = !files.new && !files.old;
  }
});
</script>
</body></html>
"""
