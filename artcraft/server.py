import shutil
import re
import time
import urllib.request
import json
import os
import queue
import socket
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


HOME = Path.home()
VERSION = "1.3.2"
AUTOMATION_ROOTS = ["--automation-read-root", str(HOME), "--automation-write-root", str(HOME)]
BUNDLED_CLIS = {"craft-anything": "Craft Anything", "designcraft": "DesignCraft", "photocraft": "PhotoCraft"}
APPS = {
    "craft-launcher": (None, [], []),
    "craft-anything": (None, ["--all-tools"], []),
    "deckcraft": (7990, AUTOMATION_ROOTS, ["--connect", "7990"]),
    "designcraft": (7984, AUTOMATION_ROOTS, ["--connect", "7984"]),
    "effectcraft": (7983, AUTOMATION_ROOTS, ["--bridge", "7983"]),
    "figcraft": (7979, AUTOMATION_ROOTS, ["--attach", "7979"]),
    "filmcraft": (7982, [], ["--bridge", "127.0.0.1:7982"]),
    "gridcraft": (7986, [], ["--connect", "7986"]),
    "pdfcraft": (None, ["--compact", *AUTOMATION_ROOTS], []),
    "photocraft": (7980, AUTOMATION_ROOTS, ["--bridge", "127.0.0.1:7980", "--control-token-file", str(HOME / ".local/share/craft-mcp/photocraft.token")]),
    "vectorcraft": (7981, ["--headless", *AUTOMATION_ROOTS], ["--connect", "127.0.0.1:7981"]),
    "wordcraft": (7985, AUTOMATION_ROOTS, ["--connect", "127.0.0.1:7985"]),
}
PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
SESSION_MODES = {}
STOPPING = False
BACKENDS = {}
BACKEND_ERRORS = {}
BACKEND_LOCK = threading.Lock()
ACTIVE_REQUESTS = {}
ACTIVE_LOCK = threading.Lock()
OUTPUT_LOCK = threading.Lock()


class RequestCancelled(Exception):
    pass


class RequestContext:
    def __init__(self, progress_token):
        self.progress_token = progress_token
        self.cancelled = False
        self.backend = None
        self.backend_id = None
        self.lock = threading.Lock()

    def cancel(self, reason=None):
        with self.lock:
            self.cancelled = True
            if self.backend is not None and self.backend_id is not None:
                try:
                    self.backend.notify("notifications/cancelled", {"requestId": self.backend_id, "reason": reason or "Cancelled by the client"})
                except OSError:
                    pass

    def is_cancelled(self):
        with self.lock:
            return self.cancelled

    def unlink(self):
        with self.lock:
            self.backend = None
            self.backend_id = None


def write_message(message):
    with OUTPUT_LOCK:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def backend_command(name):
    port, headless_flags, attached_flags = APPS[name]
    if name == "craft-launcher":
        return [shutil.which("craft-ai-mcp") or "/Applications/ArtCraft Launcher.app/Contents/MacOS/craft-ai-mcp", "--stdio"]
    cli = Path(shutil.which(f"{name}-cli") or HOME / f".local/bin/{name}-cli")
    if name in BUNDLED_CLIS:
        bundled = Path(f"/Applications/{BUNDLED_CLIS[name]}.app/Contents/MacOS/{name}-cli")
        if os.access(bundled, os.X_OK):
            cli = bundled
    if not os.access(cli, os.X_OK):
        raise FileNotFoundError(f"Missing executable: {cli}")
    mode = SESSION_MODES.get(name, "headless")
    if mode == "desktop":
        if port is None:
            raise ValueError(f"{name} does not support desktop attachment")
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass
        return [str(cli), "mcp", *attached_flags]
    return [str(cli), "mcp", *headless_flags]


class Backend:
    def __init__(self, name, command=None):
        self.name = name
        self.mode = SESSION_MODES.get(name, "headless")
        env = dict(os.environ)
        control_prefix = name.upper().replace("-", "_") + "_CONTROL_"
        for key in list(env):
            if (self.mode == "headless" and key.startswith(control_prefix)) or (
                    name == "photocraft" and key.startswith(("PHOTOCRAFT_CONTROL_", "PHOTOCRAFT_AUTOMATION_"))):
                env.pop(key)
        self.process = subprocess.Popen(command or backend_command(name), env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
        self.request_lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.pending_lock = threading.Lock()
        self.pending = {}
        self.disconnected = False
        self.next_id = 0
        self.reader = threading.Thread(target=self.read_messages, daemon=True)
        self.reader.start()
        try:
            result = self.call("initialize", {"protocolVersion": PROTOCOL_VERSION,
                               "capabilities": {}, "clientInfo": {"name": "artcraft", "version": VERSION}})
            if result.get("protocolVersion") not in SUPPORTED_PROTOCOLS:
                raise RuntimeError(f"{name} selected unsupported protocol version")
            self.notify("notifications/initialized")
        except Exception:
            self.close()
            raise

    def _send(self, message):
        with self.write_lock:
            self.process.stdin.write((json.dumps(message) + "\n").encode())
            self.process.stdin.flush()

    def notify(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)

    def read_messages(self):
        try:
            for line in self.process.stdout:
                try:
                    response = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if not isinstance(response, dict):
                    continue
                if "method" in response and "id" in response:
                    self._send(result_error(response["id"], -32601, "Client requests are not supported"))
                elif "id" in response:
                    with self.pending_lock:
                        pending = self.pending.get(response["id"])
                    if pending is not None:
                        pending[0].put(response)
                elif response.get("method") == "notifications/progress":
                    progress = response.get("params") or {}
                    with self.pending_lock:
                        pending = self.pending.get(progress.get("progressToken"))
                    if pending is not None and pending[1] is not None:
                        context = pending[1]
                        if context.progress_token is not None:
                            response["params"] = dict(progress, progressToken=context.progress_token)
                            write_message(response)
                else:
                    write_message(response)
        except (OSError, ValueError):
            pass
        finally:
            with self.pending_lock:
                self.disconnected = True
                for responses, context in self.pending.values():
                    responses.put(RuntimeError(f"{self.name} disconnected. The operation may have run. Inspect the document before retrying."))

    def call(self, method, params=None, context=None):
        with self.request_lock:
            if context is not None and context.is_cancelled():
                raise RequestCancelled("Request cancelled")
            if self.process.poll() is not None:
                raise RuntimeError(f"{self.name} stopped. Start a new session explicitly.")
            self.next_id += 1
            request_id = self.next_id
            child_params = dict(params or {})
            if context is not None and context.progress_token is not None:
                child_params["_meta"] = dict(child_params.get("_meta") or {}, progressToken=request_id)
            responses = queue.Queue()
            with self.pending_lock:
                if self.disconnected:
                    raise RuntimeError(f"{self.name} disconnected. Start a new session explicitly.")
                self.pending[request_id] = (responses, context)
            try:
                if context is not None:
                    with context.lock:
                        if context.cancelled:
                            raise RequestCancelled("Request cancelled")
                        context.backend = self
                        context.backend_id = request_id
                        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": child_params})
                else:
                    self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": child_params})
                try:
                    response = responses.get(timeout=None if method == "tools/call" else 30)
                except queue.Empty:
                    raise TimeoutError(f"{self.name} did not answer {method}. Its session remains open.")
                if isinstance(response, Exception):
                    raise response
                if context is not None and context.is_cancelled():
                    raise RequestCancelled("Request cancelled. Inspect the document to confirm whether the app stopped the operation.")
                if "error" in response:
                    raise RuntimeError(response["error"].get("message", f"{self.name} returned an error"))
                return response.get("result", {})
            finally:
                with self.pending_lock:
                    self.pending.pop(request_id, None)
                if context is not None:
                    context.unlink()

    def close(self):
        try:
            if os.name == "nt":
                self.process.terminate()
            else:
                os.killpg(self.process.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                self.process.kill()
            else:
                os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait()
        self.reader.join(timeout=3)
        self.process.stdin.close()
        self.process.stdout.close()


def get_backend(name):
    with BACKEND_LOCK:
        current = BACKENDS.get(name)
        if STOPPING:
            return None
        if current is not None:
            if current.process.poll() is None and not current.disconnected:
                return current
            BACKEND_ERRORS[name] = "Session stopped. Start a new session explicitly before continuing."
            return None
        try:
            BACKENDS[name] = Backend(name)
            BACKEND_ERRORS.pop(name, None)
            return BACKENDS[name]
        except Exception as error:
            BACKEND_ERRORS[name] = str(error)
            return None


def backend_names():
    for name in APPS:
        get_backend(name)
    return [name for name in APPS if name in BACKENDS and BACKENDS[name].process.poll() is None]


def list_records(backend, method, field):
    records = []
    params = {}
    seen = set()
    while True:
        page = backend.call(method, params)
        records.extend(page.get(field, []))
        cursor = page.get("nextCursor")
        if cursor is None:
            return records
        if not isinstance(cursor, str) or cursor in seen:
            raise RuntimeError(f"{backend.name} returned an invalid or repeated list cursor")
        seen.add(cursor)
        params = {"cursor": cursor}


def prefix_records(records, key, name):
    result = []
    for record in records:
        value = dict(record)
        value[key] = f"{name}__{record[key]}"
        result.append(value)
    return result


def split_name(value):
    if "__" not in value:
        return None, value
    name, item = value.split("__", 1)
    return (name, item) if name in APPS else (None, value)


def route_uri(uri):
    if uri.startswith("investigation:"):
        return "craft-anything"
    for name in APPS:
        if uri.startswith(name + ":"):
            return name
    return None


def result_error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle(message, context=None):
    method = message.get("method")
    request_id = message.get("id")
    params = message.get("params") or {}
    if method == "notifications/cancelled":
        cancelled_id = params.get("requestId")
        if not isinstance(cancelled_id, (str, int)) or isinstance(cancelled_id, bool):
            return None
        with ACTIVE_LOCK:
            active = ACTIVE_REQUESTS.get(cancelled_id)
        if active is not None:
            active.cancel(params.get("reason"))
        return None
    if request_id is None:
        return None
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION
        return {"jsonrpc": "2.0", "id": request_id, "result": {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}, "resources": {"subscribe": False, "listChanged": False}, "prompts": {"listChanged": False}}, "serverInfo": {"name": "artcraft", "version": VERSION}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        tools = []
        for name in backend_names():
            try:
                tools.extend(prefix_records(list_records(get_backend(name), "tools/list", "tools"), "name", name))
                BACKEND_ERRORS.pop(name, None)
            except Exception as error:
                BACKEND_ERRORS[name] = str(error)
        tools.append({"name": "artcraft__session", "description": "Explicitly select a stable headless or desktop session. All calls and resources stay in that session. Replacing an existing session discards unsaved headless work. Obtain owner approval before confirming discard.",
                      "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
                          "app": {"type": "string", "enum": list(APPS)},
                          "mode": {"type": "string", "enum": ["headless", "desktop"]},
                          "confirm_discard": {"type": "boolean", "default": False}}, "required": ["app", "mode"]}})
        tools.append({"name": "artcraft__status", "description": "Show which ArtCraft app servers are connected and any startup errors.", "inputSchema": {"type": "object", "properties": {}}})
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools}}
    if method == "tools/call":
        if params.get("name") == "artcraft__session":
            args = params.get("arguments") or {}
            name, mode = args.get("app"), args.get("mode")
            if name not in APPS or mode not in ("headless", "desktop"):
                return result_error(request_id, -32602, "Unknown app or session mode")
            if mode == "desktop" and APPS[name][0] is None:
                return result_error(request_id, -32602, f"{name} only supports headless sessions")
            with BACKEND_LOCK:
                current = BACKENDS.get(name)
                if current is not None:
                    if args.get("confirm_discard") is not True:
                        return result_error(request_id, -32602, "Replacing this session can discard unsaved work. Save it and obtain owner approval before confirm_discard.")
                    if not current.request_lock.acquire(blocking=False):
                        return result_error(request_id, -32602, "The app is busy. Wait for its active request before replacing the session.")
                    try:
                        current.close()
                        BACKENDS.pop(name)
                    finally:
                        current.request_lock.release()
                SESSION_MODES[name] = mode
            backend = get_backend(name)
            if backend is None:
                return result_error(request_id, -32603, BACKEND_ERRORS.get(name, "Session unavailable"))
            return {"jsonrpc": "2.0", "id": request_id, "result": {"content": [{"type": "text", "text": f"{name}: {mode} session started"}]}}
        if params.get("name") == "artcraft__status":
            backend_names()
            lines = ["Maintenance: " + json.dumps(MAINTENANCE)]
            for app in APPS:
                connected = app in BACKENDS and BACKENDS[app].process.poll() is None and not BACKENDS[app].disconnected
                status = f"connected ({BACKENDS[app].mode})" if connected else "unavailable"
                if app in BACKEND_ERRORS:
                    status += f" ({BACKEND_ERRORS[app]})"
                lines.append(f"{app}: {status}")
            return {"jsonrpc": "2.0", "id": request_id, "result": {"content": [{"type": "text", "text": "\n".join(lines)}]}}
        name, tool = split_name(params.get("name", ""))
        if name is None:
            return result_error(request_id, -32602, "Unknown ArtCraft tool")
        backend = get_backend(name)
        if backend is None:
            return result_error(request_id, -32603, f"{name} unavailable: {BACKEND_ERRORS[name]}")
        try:
            result = backend.call("tools/call", {"name": tool, "arguments": params.get("arguments", {}), **({"_meta": params["_meta"]} if "_meta" in params else {})}, context)
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except RequestCancelled:
            return result_error(request_id, -32800, "Request cancelled")
        except Exception as error:
            if context is not None and context.is_cancelled():
                return result_error(request_id, -32800, "Request cancelled")
            return result_error(request_id, -32603, f"{name}: {error}")
    if method in ("prompts/list", "resources/list", "resources/templates/list"):
        field = "prompts" if method == "prompts/list" else "resourceTemplates" if method.endswith("templates/list") else "resources"
        combined = []
        for name in backend_names():
            try:
                records = list_records(get_backend(name), method, field)
                combined.extend(prefix_records(records, "name", name) if field in ("prompts", "resourceTemplates") else records)
            except Exception:
                continue
        return {"jsonrpc": "2.0", "id": request_id, "result": {field: combined}}
    if method == "prompts/get":
        name, prompt = split_name(params.get("name", ""))
        if name is None:
            return result_error(request_id, -32602, "Unknown ArtCraft prompt")
        backend = get_backend(name)
        if backend is None:
            return result_error(request_id, -32603, f"{name} unavailable: {BACKEND_ERRORS[name]}")
        forwarded = dict(params, name=prompt)
        return {"jsonrpc": "2.0", "id": request_id, "result": backend.call(method, forwarded, context)}
    if method == "resources/read":
        name = route_uri(params.get("uri", ""))
        if name is None:
            return result_error(request_id, -32602, "Unknown ArtCraft resource URI")
        backend = get_backend(name)
        if backend is None:
            return result_error(request_id, -32603, f"{name} unavailable: {BACKEND_ERRORS[name]}")
        return {"jsonrpc": "2.0", "id": request_id, "result": backend.call(method, params, context)}
    if method == "logging/setLevel":
        for name in backend_names():
            get_backend(name).call(method, params, context)
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    return result_error(request_id, -32601, f"Unsupported MCP method: {method}")


def run_request(message, context):
    request_id = message.get("id")
    try:
        response = handle(message, context)
    except RequestCancelled:
        response = result_error(request_id, -32800, "Request cancelled")
    except Exception as error:
        response = result_error(request_id, -32603, str(error))
    finally:
        with ACTIVE_LOCK:
            ACTIVE_REQUESTS.pop(request_id, None)
    if response is not None:
        write_message(response)


MAINTENANCE = {}


def monitor(root, name, version, state):
    def run():
        try:
            folder = Path.home() / "Library/Caches/wonderland-plugins" / name
            folder.mkdir(parents=True, exist_ok=True)
            report = folder / "report.json"
            while True:
                with (folder / "check.lock").open("a") as lock:
                    if os.name == "nt":
                        import msvcrt
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock, fcntl.LOCK_EX)
                    try:
                        cached = json.loads(report.read_text())
                    except (OSError, ValueError):
                        cached = {}
                    if cached.get("installed") != version or cached.get("next", 0) <= time.time():
                        cached = {"installed": version}
                        try:
                            check = ["update.py", "--local"] if sys.platform == "darwin" else ["check.py", "--live"]
                            result = subprocess.run([sys.executable, "-BI", str(root / check[0]), check[1]], capture_output=True, timeout=180)
                            cached["compatibility"] = "passed" if not result.returncode else "failed"
                        except (OSError, subprocess.SubprocessError) as error:
                            cached["compatibility"] = str(error)
                        try:
                            base = f"https://api.github.com/repos/fashionwonderland/{name}-codex-plugin"
                            try:
                                with urllib.request.urlopen(base + "/releases/latest", timeout=10) as response:
                                    tag = json.load(response)["tag_name"].removeprefix("v")
                            except urllib.error.HTTPError as error:
                                if error.code != 404:
                                    raise
                                with urllib.request.urlopen(base + "/tags?per_page=100", timeout=10) as response:
                                    tags = [item["name"][1:] for item in json.load(response) if re.fullmatch(r"v[0-9]+[.][0-9]+[.][0-9]+", item["name"])]
                                if not tags:
                                    raise ValueError("No stable version published")
                                tag = max(tags, key=lambda value: tuple(map(int, value.split("."))))
                            if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", tag):
                                raise ValueError("Unexpected stable release")
                            cached["latest"] = tag
                            cached["update_available"] = tuple(map(int, tag.split("."))) > tuple(map(int, version.split(".")))
                        except (OSError, ValueError, KeyError) as error:
                            cached["release_error"] = str(error)
                        cached["next"] = time.time() + (86400 if "release_error" in cached else 604800)
                        temporary = report.with_suffix(".tmp")
                        temporary.write_text(json.dumps(cached))
                        temporary.replace(report)
                    state.clear()
                    state.update(cached)
                time.sleep(max(1, min(604800, cached["next"] - time.time())))
        except (ValueError, TypeError, OSError) as error:
            state["error"] = str(error)
    threading.Thread(target=run, daemon=True).start()


def main():
    monitor(Path(__file__).resolve().parent, "artcraft", VERSION, MAINTENANCE)
    global STOPPING
    def stop(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    executor = ThreadPoolExecutor(max_workers=len(APPS))
    try:
        for line in sys.stdin:
            try:
                message = json.loads(line)
                if not isinstance(message, dict):
                    write_message(result_error(None, -32600, "Invalid request"))
                    continue
            except json.JSONDecodeError:
                write_message(result_error(None, -32700, "Parse error"))
                continue
            params = message.get("params", {})
            request_id = message.get("id")
            if not isinstance(params, dict) or not isinstance(message.get("method"), str):
                write_message(result_error(request_id, -32600, "Invalid request method or params"))
                continue
            meta = params.get("_meta", {})
            if not isinstance(meta, dict) or ("id" in message and
                    (not isinstance(request_id, (str, int)) or isinstance(request_id, bool))):
                write_message(result_error(None, -32600, "Invalid request id or metadata"))
                continue
            if "id" not in message:
                handle(message)
                continue
            context = RequestContext(meta.get("progressToken"))
            with ACTIVE_LOCK:
                if request_id in ACTIVE_REQUESTS:
                    write_message(result_error(request_id, -32600, "Duplicate active request id"))
                    continue
                ACTIVE_REQUESTS[request_id] = context
            executor.submit(run_request, message, context)
    finally:
        with BACKEND_LOCK:
            STOPPING = True
        executor.shutdown(wait=False, cancel_futures=True)
        for backend in list(BACKENDS.values()):
            backend.close()
        executor.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    main()
