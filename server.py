#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agent Mission Control — DeepSeek Harness 实时数据后端
=====================================================
数据源：~/.dsh/sessions/**/session.v4.jsonl(.zstd)
输出：  /api/snapshot  (JSON 快照)
        /api/stream    (SSE 实时推送)
静态：  同目录前端资源（agent-mission-control.html / assets / _shared）

启动：  python server.py [port]    (默认 8866)
手机访问：http://<本机局域网IP>:<port>/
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

# 项目目录名 -> 人类可读 cwd：'--D-sheji--' -> 'D:\\sheji'
def decode_project(name):
    s = name.strip("-")
    if not s:
        return name
    # '--D-sheji--' -> 去掉首尾的 '--' 后是 'D-sheji'，还原为 'D:\sheji'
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

    sid = header.get("id") or os.path.basename(dir_path)
    cwd = header.get("cwd", "")
    createdAt = header.get("createdAt", 0)
    preset = header.get("agentPreset", "standard")

    # 标题：优先 session/title，否则用户消息摘要，否则项目名
    title = ""
    last_user = ""
    for e in events:
        if e.get("type") == "session/title" and e.get("data", {}).get("title"):
            t = e["data"]["title"]
            if t.startswith("@"):
                t = t[1:]
            title = t.strip()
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
        if ts:
            last_activity = max(last_activity, ts)
        data = e.get("data", {})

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
            # 估算 token
            total_tokens += len(txt) // 3
            # 取 reasoning / text 作为思考轨迹
            if isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "reasoning" and c.get("text"):
                        push_trace("think", "思考", c["text"][:90], ts)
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
                push_trace("run", "执行", cmd, ts)
            else:
                push_trace("run", name, (str(a)[:70] if a else ""), ts)

        elif t == "job/registered":
            job_feed.append((ts, "启动任务 · " + str(data.get("label", ""))[:60]))
        elif t == "job/settled":
            st = data.get("status", "")
            job_feed.append((ts, ("完成 · " if st == "completed" else "结束 · ") + str(data.get("detail", ""))[:40]))

        elif t == "user/message":
            last_user = last_user or extract_text(data.get("content"))

    running = turn_started > turn_ended
    status = "running" if running else "done"

    # 进度：running 时按已结束 step 比例，压到 5~95；done 100
    if status == "done":
        progress = 100
    else:
        base = step_ended
        progress = min(95, max(5, int(base / (base + 2) * 100))) if base else 12

    # 阶段：真实 DSH 没有固定六阶段，按最新活动类型映射 0..5
    phase_idx = min(5, step_ended // 2) if status == "running" else 5

    elapsed = max(0, int((last_activity - createdAt) / 1000)) if createdAt else 0
    tokens = max(total_tokens, 200)

    trace = trace[-18:]
    file_rows = [{"name": k, "a": v[0], "d": v[1]} for k, v in list(files.items())[:8]]
    feed_rows = []
    for ts, msg in job_feed[-12:]:
        feed_rows.append({"time": fmt_time(ts), "msg": msg})

    return {
        "id": sid,
        "title": title,
        "cwd": cwd,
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
            agents[proj] = {
                "id": proj,
                "name": decode_project(proj),
                "short": (os.path.basename(decode_project(proj)) or proj)[:4].upper(),
                "color": color_for(proj),
                "status": "running" if running else "idle",
                "task": latest["title"][:30],
                "uptime": "—",
                "sessions": len(sessions),
                "createdAt": latest.get("lastActivity", 0),
            }
            tasks.extend(sessions)

    tasks.sort(key=lambda x: x.get("lastActivity", 0), reverse=True)

    # 今日统计（粗略：活跃会话数 / token 总量）
    done = sum(1 for t in tasks if t["status"] == "done")
    running = sum(1 for t in tasks if t["status"] == "running")
    tokens_total = sum(t["tokens"] for t in tasks)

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
        "sessionsRoot": SESSION_ROOT,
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
    """极简线程安全队列。"""
    def __init__(self):
        self._items = []
        self._cv = threading.Condition()

    def put(self, item):
        with self._cv:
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

    def _send(self, code, ctype, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path

        if path in ("/", "/index.html", "/agent-mission-control.html"):
            p = os.path.join(STATIC_DIR, "agent-mission-control.html")
            self._send(200, "text/html; charset=utf-8", open(p, "rb").read())
            return

        if path == "/api/snapshot":
            snap = scan()
            self._send(200, "application/json; charset=utf-8",
                       json.dumps(snap, ensure_ascii=False).encode("utf-8"))
            return

        if path == "/api/stream":
            q = Queue()
            with _lock:
                _clients.append(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                # 首帧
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
            return

        # 静态资源
        rel = urllib.parse.unquote(path.lstrip("/"))
        fp = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not fp.startswith(os.path.normpath(STATIC_DIR)) or not os.path.isfile(fp):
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
        self._send(200, ctype, open(fp, "rb").read())


def main():
    threading.Thread(target=watcher_loop, daemon=True).start()
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Agent Mission Control 后端已启动")
    print(f"  数据源: {SESSION_ROOT}")
    print(f"  本机访问:  http://127.0.0.1:{PORT}/")
    print(f"  手机访问:  http://<本机局域网IP>:{PORT}/")
    print(f"  API:       http://127.0.0.1:{PORT}/api/snapshot")
    print(f"  SSE:       http://127.0.0.1:{PORT}/api/stream")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
