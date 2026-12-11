"""Commit Queue: a small local page for saving commits that the
"Release pending commit" workflow publishes one at a time on a schedule.

Run:  python scripts/commit_queue_ui.py      (or double-click scripts/commit-queue.cmd)
Opens http://127.0.0.1:8766. Listens on localhost only; every write needs the
page's one-time token, so other websites can't post to it.
Stdlib only (Python 3.10+).
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("COMMIT_QUEUE_PORT", "8766"))
REPO = Path(os.environ.get("COMMIT_QUEUE_REPO") or Path(__file__).resolve().parent.parent)
PENDING = REPO / "pending"
WORKFLOW = REPO / ".github" / "workflows" / "release-pending.yml"
SAVE_SH = (REPO / "scripts" / "save-commit.sh").as_posix()
TOKEN = secrets.token_urlsafe(24)
LOCK = threading.Lock()
CRON_RE = re.compile(r'^(\s*- cron: ")(\S+) (\S+) \* \* \*(".*)$', re.M)


def bash() -> str:
    for p in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"):
        if Path(p).exists():
            return p
    return shutil.which("bash") or "bash"


def run(cmd: list[str]) -> tuple[bool, str]:
    r = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (r.stdout + r.stderr).strip()
    out = "\n".join(l for l in out.splitlines() if not l.startswith("warning: in the working copy"))
    return r.returncode == 0, out


# ---------- schedule ----------
def read_schedule() -> dict:
    text = WORKFLOW.read_text(encoding="utf-8") if WORKFLOW.exists() else ""
    m = CRON_RE.search(text)
    if not m:
        return {"hours": None, "label": "schedule not found", "next": None}
    minute, hour = int(m.group(2)), m.group(3)
    if hour == "*":
        step, fits = 1, (lambda h: True)
    elif hour.startswith("*/"):
        step = int(hour[2:]); fits = (lambda h: h % step == 0)
    else:
        step = 24; fits = (lambda h: h == int(hour))
    now = dt.datetime.now(dt.timezone.utc)
    cand = now.replace(minute=minute, second=0, microsecond=0)
    while not (cand > now and fits(cand.hour)):
        cand += dt.timedelta(hours=1)
    return {"hours": step, "label": f"every {step} h" if step < 24 else "once a day",
            "next": cand.isoformat()}


def set_interval(hours: int) -> tuple[bool, str]:
    if hours not in (1, 2, 3, 4, 6, 8, 12, 24):
        return False, "pick 1, 2, 3, 4, 6, 8, 12 or 24 hours"
    text = WORKFLOW.read_text(encoding="utf-8")
    hour_field = "*" if hours == 1 else ("0" if hours == 24 else f"*/{hours}")
    new = CRON_RE.sub(lambda m: f"{m.group(1)}30 {hour_field} * * *{m.group(4)}", text, count=1)
    WORKFLOW.write_text(new, encoding="utf-8", newline="\n")
    rel = WORKFLOW.relative_to(REPO).as_posix()
    for cmd in (["git", "add", "--", rel],
                ["git", "commit", "-q", "-m", f"ci: release pending every {hours}h", "--", rel],
                ["git", "pull", "-q", "--rebase", "--autostash"], ["git", "push", "-q"]):
        ok, out = run(cmd)
        if not ok:
            return False, out
    return True, f"Releases now run {'every ' + str(hours) + ' h' if hours < 24 else 'once a day'}."


# ---------- pending ----------
def list_pending() -> list[dict]:
    items = []
    if PENDING.is_dir():
        for d in sorted(p for p in PENDING.iterdir() if (p / "message").is_file()):
            files = sorted(f.relative_to(d / "files").as_posix() for f in (d / "files").rglob("*") if f.is_file())
            items.append({"id": d.name, "message": (d / "message").read_text(encoding="utf-8").strip(),
                          "files": files})
    return items


def safe_dest(p: str) -> str | None:
    p = p.replace("\\", "/").strip().strip("/")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts or ".." in parts or parts[0] in ("pending", ".git", ".github", "scripts"):
        return None
    return "/".join(parts)


def save(message: str, files: list[dict]) -> tuple[bool, str]:
    message = message.strip()
    if not message:
        return False, "Write a commit message first."
    if not files:
        return False, "Add at least one file."
    tmp = Path(tempfile.mkdtemp(prefix="cq-"))
    try:
        tops: set[str] = set()
        for f in files:
            dest = safe_dest(f.get("dest", ""))
            if not dest:
                return False, f"Not allowed as a destination: {f.get('dest')!r}"
            out = tmp / dest
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(base64.b64decode(f.get("b64", "")))
            tops.add(dest.split("/")[0])
        args = [bash(), SAVE_SH, "-m", message]
        for t in sorted(tops):
            args += [(tmp / t).as_posix(), t]
        return run(args)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- http ----------
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep the console quiet
        pass

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        if self.path in ("/", "/index.html"):
            return self._send(200, PAGE.replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            return self._json(200, {"pending": list_pending(), "schedule": read_schedule()})
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Token") != TOKEN:
            return self._json(403, {"ok": False, "out": "Reload the page (token expired)."})
        n = int(self.headers.get("Content-Length", "0"))
        if n > 200 * 1024 * 1024:
            return self._json(413, {"ok": False, "out": "Too big (200 MB max)."})
        data = json.loads(self.rfile.read(n) or b"{}")
        with LOCK:
            if self.path == "/api/save":
                ok, out = save(data.get("message", ""), data.get("files", []))
            elif self.path == "/api/drop":
                ok, out = run([bash(), SAVE_SH, "--drop", str(data.get("id", ""))])
            elif self.path == "/api/interval":
                ok, out = set_interval(int(data.get("hours", 0)))
            elif self.path == "/api/release-now":
                ok, out = run(["gh", "workflow", "run", "release-pending.yml"])
                if ok:
                    out = "Started. The next commit goes out in about a minute (check the Actions tab)."
            else:
                return self._json(404, {"ok": False, "out": "unknown"})
        self._json(200, {"ok": ok, "out": out})


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Commit queue</title>
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#262b36;--text:#e6e8ee;--dim:#8b93a7;--acc:#6ea8fe;--ok:#4cc38a;--bad:#f06a6a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,Segoe UI,sans-serif}
main{max-width:860px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:15px;margin:0 0 12px;color:var(--dim);font-weight:600;text-transform:uppercase;letter-spacing:.06em}
.sub{color:var(--dim);margin:0 0 22px}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;margin-bottom:18px}
textarea,input[type=text],select{width:100%;background:#0c0e12;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:10px;font:inherit}
textarea{min-height:70px;resize:vertical}textarea:focus,input:focus,select:focus{outline:2px solid var(--acc);border-color:transparent}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0 14px}.chip{background:#0c0e12;border:1px solid var(--line);color:var(--dim);border-radius:99px;padding:3px 10px;cursor:pointer;font-size:13px}
.chip:hover{color:var(--text);border-color:var(--acc)}
.drop{border:2px dashed var(--line);border-radius:10px;padding:22px;text-align:center;color:var(--dim)}.drop.over{border-color:var(--acc);color:var(--text)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.row>label{color:var(--dim);font-size:13px}
button{background:var(--acc);color:#07101f;border:0;border-radius:8px;padding:9px 16px;font:600 14px system-ui;cursor:pointer}
button.ghost{background:transparent;color:var(--text);border:1px solid var(--line)}button.danger{background:transparent;color:var(--bad);border:1px solid #4a2a2e}
button:disabled{opacity:.5;cursor:default}
.files{list-style:none;padding:0;margin:12px 0 0;max-height:260px;overflow:auto}.files li{display:flex;gap:8px;align-items:center;padding:4px 0;border-bottom:1px solid var(--line)}
.files input{flex:1;padding:5px 8px;font:13px ui-monospace,Consolas,monospace}.x{background:none;color:var(--dim);padding:2px 8px;font-size:16px}
.msg{margin-top:12px;white-space:pre-wrap;font-size:13px}.msg.ok{color:var(--ok)}.msg.bad{color:var(--bad)}
.q{display:flex;gap:12px;align-items:flex-start;padding:10px 0;border-bottom:1px solid var(--line)}.q:last-child{border:0}
.n{color:var(--dim);font:13px ui-monospace,Consolas,monospace;min-width:22px}.q .t{flex:1}.q .f{color:var(--dim);font-size:12px;font-family:ui-monospace,Consolas,monospace}
.q .eta{color:var(--acc);font-size:12px}.empty{color:var(--dim)}
</style></head><body><main>
<h1>Commit queue</h1>
<p class="sub">Write a commit, add the files, save. They go out one at a time on the schedule below.</p>

<section class="card">
  <h2>New commit</h2>
  <textarea id="msg" placeholder="feat: add login page"></textarea>
  <div class="chips" id="chips"></div>
  <div class="row" style="margin-bottom:10px"><label for="dest">Put files in folder</label>
    <input type="text" id="dest" placeholder="e.g. openby/app  (blank = repo root)" style="flex:1"></div>
  <div class="drop" id="drop">Drop files or a folder here<br>
    <span class="row" style="justify-content:center;margin-top:10px">
      <button class="ghost" id="pickF">Choose files</button><button class="ghost" id="pickD">Choose folder</button></span>
    <input type="file" id="inF" multiple hidden><input type="file" id="inD" webkitdirectory hidden></div>
  <ul class="files" id="files"></ul>
  <div class="row" style="margin-top:14px;justify-content:space-between">
    <span class="empty" id="count">No files yet</span><button id="save">Save commit</button></div>
  <div class="msg" id="out"></div>
</section>

<section class="card">
  <div class="row" style="justify-content:space-between;margin-bottom:10px"><h2 style="margin:0">Waiting to go out</h2>
    <button class="ghost" id="now">Release next now</button></div>
  <div id="list"><span class="empty">Loading...</span></div>
  <div class="msg" id="out2"></div>
</section>

<section class="card">
  <h2>Schedule</h2>
  <div class="row"><label for="every">Release one commit</label>
    <select id="every" style="width:auto">
      <option value="1">every hour</option><option value="2">every 2 h</option><option value="3">every 3 h</option>
      <option value="4">every 4 h</option><option value="6">every 6 h</option><option value="8">every 8 h</option>
      <option value="12">every 12 h</option><option value="24">once a day</option></select>
    <button class="ghost" id="setEvery">Update</button><span class="empty" id="next"></span></div>
  <div class="msg" id="out3"></div>
</section>
</main>
<script>
const TOKEN="__TOKEN__";const $=id=>document.getElementById(id);
const SKIP=/(^|\/)(\.git|node_modules|\.venv|venv|__pycache__|dist|build)(\/|$)|(^|\/)\.env(\.|$)|\.(pem|key|p12|pfx)$/i;
let picked=[];let sched=null;
["feat:","fix:","docs:","refactor:","style:","test:","chore:","perf:"].forEach(t=>{const b=document.createElement("button");
  b.className="chip";b.textContent=t;b.onclick=()=>{const m=$("msg");m.value=t+" "+m.value.replace(/^\w+:\s*/,"");m.focus()};$("chips").append(b)});
function join(a,b){return [a,b].filter(Boolean).join("/").replace(/\\/g,"/").replace(/\/+/g,"/").replace(/^\//,"")}
function add(list){for(const f of list){const rel=f._rel||f.webkitRelativePath||f.name;if(SKIP.test(rel))continue;
  picked.push({file:f,rel})}render()}
function render(){const ul=$("files");ul.innerHTML="";picked.forEach((p,i)=>{const li=document.createElement("li");
  const inp=document.createElement("input");inp.value=p.dest??join($("dest").value.trim(),p.rel);inp.oninput=()=>p.dest=inp.value;
  const x=document.createElement("button");x.className="x";x.textContent="×";x.title="Remove";x.onclick=()=>{picked.splice(i,1);render()};
  li.append(inp,x);ul.append(li)});$("count").textContent=picked.length?picked.length+" file"+(picked.length>1?"s":""):"No files yet"}
$("dest").oninput=()=>{picked.forEach(p=>delete p.dest);render()};
$("pickF").onclick=e=>{e.preventDefault();$("inF").click()};$("pickD").onclick=e=>{e.preventDefault();$("inD").click()};
$("inF").onchange=e=>{add(e.target.files);e.target.value=""};$("inD").onchange=e=>{add(e.target.files);e.target.value=""};
const dz=$("drop");dz.ondragover=e=>{e.preventDefault();dz.classList.add("over")};dz.ondragleave=()=>dz.classList.remove("over");
dz.ondrop=async e=>{e.preventDefault();dz.classList.remove("over");const out=[];
  async function walk(en,path){if(en.isFile){const f=await new Promise(r=>en.file(r));f._rel=path+f.name;out.push(f)}
    else if(en.isDirectory){const rd=en.createReader();let batch;do{batch=await new Promise(r=>rd.readEntries(r));
      for(const c of batch)await walk(c,path+en.name+"/")}while(batch.length)}}
  for(const it of e.dataTransfer.items){const en=it.webkitGetAsEntry&&it.webkitGetAsEntry();if(en)await walk(en,"")}add(out)};
function b64(f){return new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>res(r.result.split(",")[1]||"");r.onerror=rej;r.readAsDataURL(f)})}
async function post(url,body){const r=await fetch(url,{method:"POST",headers:{"Content-Type":"application/json","X-Token":TOKEN},body:JSON.stringify(body)});return r.json()}
function say(el,res){el.className="msg "+(res.ok?"ok":"bad");el.textContent=res.out||(res.ok?"Done.":"Failed.")}
$("save").onclick=async()=>{const b=$("save");b.disabled=true;b.textContent="Saving...";$("out").textContent="";
  try{const files=[];for(const p of picked)files.push({dest:p.dest??join($("dest").value.trim(),p.rel),b64:await b64(p.file)});
    const res=await post("/api/save",{message:$("msg").value,files});say($("out"),res);
    if(res.ok){picked=[];$("msg").value="";render();load()}}
  catch(e){say($("out"),{ok:false,out:String(e)})}b.disabled=false;b.textContent="Save commit"};
function fmt(d){return d.toLocaleString([], {weekday:"short",hour:"numeric",minute:"2-digit"})}
async function load(){const s=await (await fetch("/api/state")).json();sched=s.schedule;const L=$("list");L.innerHTML="";
  if(!s.pending.length)L.innerHTML='<span class="empty">Nothing waiting.</span>';
  const next=sched.next?new Date(sched.next):null;
  s.pending.forEach((p,i)=>{const d=document.createElement("div");d.className="q";
    const eta=next?new Date(next.getTime()+i*sched.hours*3600e3):null;
    d.innerHTML='<span class="n">'+(i+1)+'</span><div class="t"><div class="m"></div><div class="f"></div>'+(eta?'<div class="eta">about '+fmt(eta)+'</div>':'')+'</div>';
    d.querySelector(".m").textContent=p.message;
    d.querySelector(".f").textContent=p.files.slice(0,4).join("  ·  ")+(p.files.length>4?"  +"+(p.files.length-4)+" more":"");
    const x=document.createElement("button");x.className="danger";x.textContent="Remove";
    x.onclick=async()=>{if(!confirm("Remove this saved commit?"))return;x.disabled=true;say($("out2"),await post("/api/drop",{id:p.id}));load()};
    d.append(x);L.append(d)});
  if(sched.hours)$("every").value=String(sched.hours);$("next").textContent=next?"Next release about "+fmt(next):""}
$("now").onclick=async()=>{const b=$("now");b.disabled=true;say($("out2"),await post("/api/release-now",{}));b.disabled=false};
$("setEvery").onclick=async()=>{say($("out3"),await post("/api/interval",{hours:+$("every").value}));load()};
load();
</script></body></html>"""


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"Commit queue running at {url}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
