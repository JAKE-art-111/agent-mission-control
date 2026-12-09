#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agent Mission Control — DeepSeek Harness 实时数据后端
=====================================================
数据源：~/.dsh/sessions/**/session.v4.jsonl(.zstd)
输出：  /api/snapshot  (JSON 快照)
        /api/stream    (SSE 实时推送)
静态：  仅白名单 assets/ 与 _shared/ 目录

安全：
  - 默认绑定 127.0.0.1（仅本机可访问），无远程暴露。
  - 需远程/局域网访问时显式设置 token：
      AMC_TOKEN=xxx python server.py 8866
    或  python server.py 8866 xxx
    此时绑定 0.0.0.0，且所有数据接口要求 token。
    访问： http://<IP>:<port>/?token=xxx
  - 静态资源仅允许白名单子目录，拒绝点文件与 .git。
  - 数据接口不发送 CORS 头（同源访问）。
  - SSE 并发有上限，客户端队列有界。

启动：  python server.py [port] [token]
"""
import os, sys, json, time, threading, hashlib, urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

try:
    import zstandard
except ImportError:
    print("[!] 缺少 zstandard，执行: python -m pip install zstandard")
    sys.exit(1)

SESSION_ROOT = os.path.expanduser("~/.dsh/sessions")
STATIC_DIR = os.path.dirname(os.path.abspath(__file__))
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8866

# 访问令牌：未设置则仅绑定回环地址（安全默认）；设置后绑定 0.0.0.0 并要求认证。
TOKEN = os.environ.get("AMC_TOKEN", "")
if not TOKEN and len(sys.argv) > 2:
    TOKEN = sys.argv[2]
BIND_HOST = "0.0.0.0" if TOKEN else "127.0.0.1"

# 静态资源白名单（仅这两个子目录可被提供）
ALLOWED_PREFIXES = ("assets/", "_shared/")

# SSE 并发上限
MAX_SSE_CLIENTS = 50
_sse_sem = threading.BoundedSemaphore(MAX_SSE_CLIENTS)

# 项目目录名 -> 人类可读 cwd：'--D-sheji--' -> 'D:\\sheji'
def decode_project(name):
    s = name.strip("-")
    if not s:
        return name
    parts = s.split("-")
    if len(parts) >= 2 and len(parts[0]) == 1:
        drive = parts[0].upper() + ":"
        rest = "\\".join(parts[1:])
        return drive + "\\" + rest
    return name

def project_of_cwd(cwd):
    # 反向：cwd -> 项目目录名（用于把 session 归到项目）
    if not cwd:
        return "_no-cwd"
    norm = cwd.replace("\\", "-").replace("/", "-").replace(":", "-")
    return "--" + norm + "--"

# 稳定颜色（按项目名 hash）
PALETTE = ["#4f8cff", "#34d399", "#e8853d", "#b58cff", "#f5a524",
           "#22d3ee", "#f472b6", "#a3e635", "#fb7185", "#818cf8"]

def color_for(key):
    h = int(hashlib.md5(key.encode("utf-8")).hexdigest(), 16)
    return PALETTE[h % len(PALETTE)]


# ---------------- 会话解析 ----------------

def read_session_file(path):
    """读取并解压会话日志，返回行列表。"""
    if not os.path.exists(path):
        return []
    try:
        if path.endswith(".zstd"):
            d = zstandard.ZstdDecompressor()
            out = bytearray()
            with open(path, "rb") as fh:
                reader = d.stream_reader(fh)
                while True:
                    chunk = reader.read(65536)
                    if not chunk:
                        break
                    out += chunk
            text = bytes(out).decode("utf-8", errors="replace")
        else:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        return text.splitlines()
    except Exception:
        return []


def extract_text(content):
    """从 message content 数组里拼出文本。"""
    if isinstance(content, str):
        return content
    parts = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict):
                if c.get("type") == "text" and c.get("text"):
                    parts.append(c["text"])
                elif c.get("type") == "reasoning" and c.get("text"):
                    parts.append(c["text"])
    return "\n".join(parts)


def fmt_time(ms):
    try:
        t = time.localtime(ms / 1000)
        return time.strftime("%H:%M:%S", t)
    except Exception:
        return "--:--:--"


def parse_session(dir_path):
    """把单个 session 目录解析成 task 字典。"""
    cands = ["session.v4.jsonl.zstd", "session.v4.jsonl",
             "session.v3.jsonl.zstd", "session.v3.jsonl"]
    lines = []
    for c in cands:
        p = os.path.join(dir_path, c)
        if os.path.exists(p):
            lines = read_session_file(p)
            break
    if not lines:
        return None

    events = []
    for ln in lines:
        try:
            events.append(json.loads(ln))
        except Exception:
            continue
    if not events:
        return None

    header = next((e for e in events if e.get("type") == "session"), None)
    if not header:
        return None

    # 强制转换为字符串，避免非字符串 id 导致客户端渲染崩溃
    sid = str(header.get("id") or os.path.basename(dir_path))
    cwd = str(header.get("cwd", "") or "")
    createdAt = header.get("createdAt", 0)
    if not isinstance(createdAt, (int, float)):
        createdAt = 0

    # 标题：优先 session/title，否则用户消息摘要，否则项目名
    title = ""
    last_user = ""
    for e in events:
        if e.get("type") == "session/title" and e.get("data", {}).get("title"):
            t = e["data"]["title"]
            if t.startswith("@"):
                t = t[1:]
            title = str(t).strip()
            break
    if not title:
        for e in events:
            if e.get("type") in ("user/message", "agent/inbox/spliced"):
                txt = extract_text(e.get("data", {}).get("content"))
                if txt:
                    last_user = txt
                    break
        if last_user:
            title = last_user.strip().splitlines()[0][:60]
    if not title:
        title = os.path.basename(cwd or "会话")

    # 状态 / 进度 / 时间线
    turn_started = 0
    turn_ended = 0
    last_activity = createdAt
    step_ended = 0
    step_started = 0
    trace = []
    files = {}      # file_path -> [add, del]
    total_tokens = 0
    job_feed = []   # (time, msg) 最近命令

    def push_trace(etype, name, desc, ts):
        trace.append({"type": etype, "name": name, "desc": desc, "time": fmt_time(ts)})

    for e in events:
        t = e.get("type")
        ts = e.get("time", 0)
        if isinstance(ts, (int, float)) and ts:
            last_activity = max(last_activity, ts)
        data = e.get("data", {})
        if not isinstance(data, dict):
            data = {}

        if t == "turn/start":
            turn_started += 1
        elif t == "turn/end":
            turn_ended += 1
        elif t == "step/start":
            step_started += 1
        elif t == "step/end":
            step_ended += 1

        elif t == "assistant/message":
            content = data.get("message", {}).get("content", [])
            txt = extract_text(content)
            total_tokens += len(txt) // 3
            if isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "reasoning" and c.get("text"):
                        push_trace("think", "思考", str(c["text"])[:90], ts)
                        break
                else:
                    if txt:
                        push_trace("think", "回复", txt[:90], ts)

        elif t == "tool/call":
            name = data.get("name", "")
            args = data.get("arguments", "")
            try:
                a = json.loads(args) if args else {}
            except Exception:
                a = {}
            if not isinstance(a, dict):
                a = {}
            if name in ("read", "grep", "glob", "advanced_search", "web_search", "platform_search", "research"):
                fp = a.get("file_path") or a.get("path") or (a.get("query", "")[:40])
                push_trace("read", "读取", str(fp)[:80], ts)
            elif name in ("write", "edit"):
                fp = a.get("file_path", "")
                push_trace("edit", "编辑", str(fp)[:80], ts)
                if fp:
                    add = deln = 0
                    if name == "write":
                        add = (a.get("content", "") or "").count("\n") + 1
                    else:
                        add = (a.get("new_string", "") or "").count("\n")
                        deln = (a.get("old_string", "") or "").count("\n")
                    f = files.setdefault(fp, [0, 0])
                    f[0] += max(add, 1)
                    f[1] += deln
            elif name in ("pwsh", "bash", "terminal"):
                cmd = (a.get("command", "") or a.get("cmd", "") or "")[:70]
                push_trace("run", "执行", str(cmd), ts)
            else:
                push_trace("run", str(name), (str(a)[:70] if a else ""), ts)

        elif t == "job/registered":
            job_feed.append((ts, "启动任务 · " + str(data.get("label", ""))[:60]))
        elif t == "job/settled":
            st = data.get("status", "")
            job_feed.append((ts, ("完成 · " if st == "completed" else "结束 · ") + str(data.get("detail", ""))[:40]))

        elif t == "user/message":
            last_user = last_user or extract_text(data.get("content"))

    running = turn_started > turn_ended
    status = "running" if running else "done"

    if status == "done":
        progress = 100
    else:
        base = step_ended
        progress = min(95, max(5, int(base / (base + 2) * 100))) if base else 12

    phase_idx = min(5, step_ended // 2) if status == "running" else 5

    elapsed = max(0, int((last_activity - createdAt) / 1000)) if createdAt else 0
    tokens = max(total_tokens, 200)

    trace = trace[-18:]
    file_rows = [{"name": str(k), "a": int(v[0]), "d": int(v[1])} for k, v in list(files.items())[:8]]
    feed_rows = []
    for ts, msg in job_feed[-12:]:
        feed_rows.append({"time": fmt_time(ts), "msg": str(msg)})

    # 仅返回用于显示的标识符（项目 basename），不返回绝对 cwd 路径
    _decoded = decode_project(project_of_cwd(cwd))
    display_cwd = _decoded.replace("\\", "/").rstrip("/").split("/")[-1] if _decoded else "会话"

    return {
        "id": sid,
        "title": title,
        "cwd": display_cwd,
        "agent": project_of_cwd(cwd),
        "status": status,
        "progress": progress,
        "tokens": tokens,
        "elapsed": elapsed,
        "phaseIdx": phase_idx,
        "trace": trace,
        "files": file_rows,
        "lastActivity": last_activity,
        "feed": feed_rows,
    }


# ---------------- 快照 ----------------

_scan_cache = None
_scan_lock = threading.Lock()


def scan():
    """扫描会话目录，结果缓存；watcher 循环每 2s 刷新。"""
    global _scan_cache
    with _scan_lock:
        if _scan_cache is not None:
            return _scan_cache
        _scan_cache = _scan_impl()
        return _scan_cache


def _scan_impl():
    agents = {}
    tasks = []
    if os.path.isdir(SESSION_ROOT):
        for proj in sorted(os.listdir(SESSION_ROOT)):
            proj_path = os.path.join(SESSION_ROOT, proj)
            if not os.path.isdir(proj_path):
                continue
            sessions = []
            for sdir in sorted(os.listdir(proj_path)):
                sp = os.path.join(proj_path, sdir)
                if not os.path.isdir(sp):
                    continue
                t = parse_session(sp)
                if t:
                    sessions.append(t)
            sessions.sort(key=lambda x: x.get("lastActivity", 0), reverse=True)
            if not sessions:
                continue
            running = sum(1 for s in sessions if s["status"] == "running")
            latest = sessions[0]
            _name = decode_project(proj)
            _name = _name.replace("\\", "/").rstrip("/").split("/")[-1] if _name else proj
            agents[proj] = {
                "id": proj,
                "name": _name,
                "short": (os.path.basename(_name) or proj)[:4].upper(),
                "color": color_for(proj),
                "status": "running" if running else "idle",
                "task": latest["title"][:30],
                "uptime": "—",
                "sessions": len(sessions),
                "createdAt": latest.get("lastActivity", 0),
            }
            tasks.extend(sessions)

    tasks.sort(key=lambda x: x.get("lastActivity", 0), reverse=True)

    done = sum(1 for t in tasks if t["status"] == "done")
    running = sum(1 for t in tasks if t["status"] == "running")
    tokens_total = sum(t["tokens"] for t in tasks)

    # 不再返回 sessionsRoot（泄露主目录路径）；cwd 已改为显示名
    return {
        "ts": int(time.time() * 1000),
        "agents": list(agents.values()),
        "tasks": tasks,
        "stats": {
            "doneToday": done,
            "running": running,
            "tokensToday": tokens_total,
            "costToday": round(tokens_total * 0.000015, 2),
        },
    }


# ---------------- SSE ----------------

_clients = []
_lock = threading.Lock()
_last_hash = None


def notify():
    global _last_hash, _scan_cache
    _scan_cache = None  # 强制重新扫描
    snap = scan()
    payload = json.dumps(snap, ensure_ascii=False).encode("utf-8")
    h = hashlib.md5(payload).hexdigest()
    if h == _last_hash:
        return
    _last_hash = h
    with _lock:
        clients = list(_clients)
    for q in clients:
        q.put(("snapshot", snap))


def watcher_loop():
    while True:
        try:
            notify()
        except Exception:
            pass
        time.sleep(2.0)


class Queue:
    """有界线程安全队列：满时丢弃最旧快照，防止慢客户端导致内存无限增长。"""
    def __init__(self, maxsize=4):
        self._items = []
        self._maxsize = maxsize
        self._cv = threading.Condition()

    def put(self, item):
        with self._cv:
            if len(self._items) >= self._maxsize:
                self._items.pop(0)
            self._items.append(item)
            self._cv.notify_all()

    def get(self, timeout=None):
        with self._cv:
            if not self._items:
                self._cv.wait(timeout)
            if self._items:
                return self._items.pop(0)
            return None


class Handler(BaseHTTPRequestHandler):
    server_version = "AMC/1.0"

    def log_message(self, *a):
        pass

    def _authed(self):
        """数据接口认证：未设置 TOKEN 时不要求（但此时仅绑定 127.0.0.1）。"""
        if not TOKEN:
            return True
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if qs.get("token", [""])[0] == TOKEN:
            return True
        auth = self.headers.get("Authorization", "")
        if auth == "Bearer " + TOKEN:
            return True
        return False

    def _send(self, code, ctype, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        # 不发送 Access-Control-Allow-Origin（同源访问，避免跨源读取）
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path

        if path in ("/", "/index.html", "/agent-mission-control.html"):
            p = os.path.join(STATIC_DIR, "agent-mission-control.html")
            try:
                body = open(p, "rb").read()
            except OSError:
                self._send(404, "text/plain; charset=utf-8", b"not found")
                return
            self._send(200, "text/html; charset=utf-8", body)
            return

        if path == "/api/snapshot":
            if not self._authed():
                self._send(401, "application/json; charset=utf-8", b'{"error":"unauthorized"}')
                return
            snap = scan()
            self._send(200, "application/json; charset=utf-8",
                       json.dumps(snap, ensure_ascii=False).encode("utf-8"))
            return

        if path == "/api/stream":
            if not self._authed():
                self._send(401, "application/json; charset=utf-8", b'{"error":"unauthorized"}')
                return
            # 并发上限：超出返回 503
            if not _sse_sem.acquire(blocking=False):
                self._send(503, "text/plain; charset=utf-8", b"too many streams")
                return
            q = Queue()
            with _lock:
                _clients.append(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                snap = scan()
                self.wfile.write(b"event: snapshot\n")
                self.wfile.write(b"data: " + json.dumps(snap, ensure_ascii=False).encode("utf-8") + b"\n\n")
                self.wfile.flush()
                while True:
                    item = q.get(timeout=15)
                    if item is None:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        continue
                    kind, data = item
                    if kind == "snapshot":
                        self.wfile.write(b"event: snapshot\n")
                        self.wfile.write(b"data: " + json.dumps(data, ensure_ascii=False).encode("utf-8") + b"\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                with _lock:
                    if q in _clients:
                        _clients.remove(q)
                _sse_sem.release()
            return

        # 静态资源：仅白名单子目录，拒绝点文件/点目录与 .git
        rel = urllib.parse.unquote(path.lstrip("/"))
        segments = rel.split("/")
        if any(seg.startswith(".") for seg in segments):
            self._send(404, "text/plain; charset=utf-8", b"not found")
            return
        if not rel.startswith(ALLOWED_PREFIXES):
            self._send(404, "text/plain; charset=utf-8", b"not found")
            return
        fp = os.path.realpath(os.path.join(STATIC_DIR, rel))
        base = os.path.realpath(STATIC_DIR)
        if not (fp == base or fp.startswith(base + os.sep)):
            self._send(404, "text/plain; charset=utf-8", b"not found")
            return
        if not os.path.isfile(fp):
            self._send(404, "text/plain; charset=utf-8", b"not found")
            return
        ctype = "application/octet-stream"
        if fp.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif fp.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif fp.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        elif fp.endswith(".ttf"):
            ctype = "font/ttf"
        try:
            body = open(fp, "rb").read()
        except OSError:
            self._send(404, "text/plain; charset=utf-8", b"not found")
            return
        self._send(200, ctype, body)


def main():
    threading.Thread(target=watcher_loop, daemon=True).start()
    httpd = ThreadingHTTPServer((BIND_HOST, PORT), Handler)
    print("Agent Mission Control 后端已启动")
    print(f"  数据源: {SESSION_ROOT}")
    if TOKEN:
        print(f"  绑定:   {BIND_HOST}:{PORT}（已启用访问令牌）")
        print(f"  访问:   http://<IP>:{PORT}/?token={TOKEN}")
    else:
        print(f"  绑定:   {BIND_HOST}:{PORT}（仅本机可访问，未设置令牌）")
        print(f"  访问:   http://127.0.0.1:{PORT}/")
        print("  需远程访问时设置令牌：AMC_TOKEN=xxx python server.py 8866")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
