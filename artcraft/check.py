import importlib.util
import json
from pathlib import Path
import sys
import threading


spec = importlib.util.spec_from_file_location("artcraft_server", Path(__file__).with_name("server.py"))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
MOCK = """
import json,sys
active = None
for line in sys.stdin:
    message = json.loads(line)
    if message.get("method") == "notifications/cancelled" and active is not None:
        print(json.dumps({"jsonrpc":"2.0", "id":active, "error":{"code":-32800,"message":"cancelled"}}), flush=True)
    elif "id" in message:
        if message["method"] == "tools/call":
            active = message["id"]
            token = message["params"]["_meta"]["progressToken"]
            print(json.dumps({"jsonrpc":"2.0", "method":"notifications/progress", "params":{"progressToken":token,"progress":1}}), flush=True)
        else:
            result = {"protocolVersion":"2024-11-05"} if message["method"] == "initialize" else {}
            print(json.dumps({"jsonrpc":"2.0", "id":message["id"], "result":result}), flush=True)
"""


def regressions():
    progress = threading.Event()
    messages = []
    original = server.write_message

    def capture(message):
        messages.append(message)
        progress.set()

    server.write_message = capture
    backend = server.Backend("figcraft", [sys.executable, "-u", "-c", MOCK])
    context = server.RequestContext("outer-token")
    errors = []

    def run():
        try:
            backend.call("tools/call", {"name": "slow"}, context)
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=run)
    try:
        worker.start()
        assert progress.wait(3), "Missing progress notification"
        assert messages[0]["params"]["progressToken"] == "outer-token"
        server.BACKENDS["figcraft"] = backend
        busy = server.handle({"id": 8, "method": "tools/call", "params": {
            "name": "artcraft__session", "arguments": {
                "app": "figcraft", "mode": "headless", "confirm_discard": True}}})
        assert "busy" in busy["error"]["message"], busy
        server.BACKENDS.clear()
        context.cancel("Regression check")
        worker.join(timeout=3)
        assert not worker.is_alive(), "Cancellation did not reach the busy backend"
        assert errors and isinstance(errors[0], server.RequestCancelled), errors
        assert backend.call("ping") == {}, "Cancellation destroyed the document session"
        server.BACKENDS["figcraft"] = backend
        refused = server.handle({"id": 9, "method": "tools/call", "params": {
            "name": "artcraft__session", "arguments": {"app": "figcraft", "mode": "headless"}}})
        assert "confirm_discard" in refused["error"]["message"], refused
        assert backend.process.poll() is None
        server.BACKENDS.clear()
    finally:
        backend.close()
        worker.join(timeout=3)
        server.write_message = original
    server.BACKENDS["figcraft"] = backend
    try:
        assert server.get_backend("figcraft") is None, "Dead session restarted automatically"
    finally:
        server.BACKENDS.clear()
        server.BACKEND_ERRORS.clear()

    class Pages:
        name = "pages"

        def call(self, method, params):
            if not params:
                return {"tools": [{"name": "first"}], "nextCursor": "second"}
            assert params == {"cursor": "second"}
            return {"tools": [{"name": "last"}]}

    assert len(server.list_records(Pages(), "tools/list", "tools")) == 2
    class RepeatedCursor:
        name = "repeated"

        def call(self, method, params):
            return {"tools": [], "nextCursor": "same"}

    try:
        server.list_records(RepeatedCursor(), "tools/list", "tools")
    except RuntimeError:
        pass
    else:
        raise AssertionError("Repeated pagination cursor was accepted")

    mutation = """
import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if "id" not in message: continue
    if message["method"] == "tools/call": sys.exit(0)
    print(json.dumps({"jsonrpc":"2.0","id":message["id"],"result":{"protocolVersion":"2024-11-05"}}),flush=True)
"""
    backend = server.Backend("figcraft", [sys.executable, "-u", "-c", mutation])
    try:
        try:
            backend.call("tools/call", {"name": "write"})
        except RuntimeError as error:
            assert "may have run" in str(error), error
        else:
            raise AssertionError("A lost mutation reply was reported as success")
        assert backend.next_id == 2, "Mutation was replayed"
    finally:
        backend.close()
    assert server.route_uri("investigation://state") == "craft-anything"
    print("Cancellation, progress, session survival, safe replacement, no replay/restart, and pagination: OK", flush=True)


def backends():
    try:
        result = server.handle({"id": 1, "method": "tools/list"})
        assert "error" not in result, result
        tools = result["result"]["tools"]
        assert len(tools) == len({tool["name"] for tool in tools}), "Duplicate tool names"
        assert all(len(tool["name"]) <= 64 for tool in tools), "Tool name exceeds 64 characters"
        assert set(server.BACKENDS) == set(server.APPS), server.BACKEND_ERRORS
        assert not server.BACKEND_ERRORS, server.BACKEND_ERRORS
        for name in server.APPS:
            assert any(t["name"].startswith(name + "__") for t in tools), name
        resources = server.handle({"id": 2, "method": "resources/list"})["result"]["resources"]
        for resource in resources:
            assert server.route_uri(resource["uri"]) is not None, resource["uri"]
        command = server.backend_command("pdfcraft")
        full = server.Backend("pdfcraft", [arg for arg in command if arg != "--compact"])
        try:
            catalog = server.list_records(full, "tools/list", "tools")
            compact = server.BACKENDS["pdfcraft"]
            for tool in catalog:
                result = compact.call("tools/call", {"name": "tool_search", "arguments": {"name": tool["name"]}})
                assert not result.get("isError"), result
                data = result.get("structuredContent")
                if data is None:
                    data = json.loads(result["content"][0]["text"])
                assert data["tool"]["name"] == tool["name"]
                assert data["tool"]["input_schema"] == tool["inputSchema"]
            print(f"PdfCraft compact mode exposes all {len(catalog)} tool schemas: OK", flush=True)
        finally:
            full.close()
        print(f"{len(server.APPS)} backends, {len(tools)} unique tools, {len(resources)} resources: OK", flush=True)
    finally:
        for backend in server.BACKENDS.values():
            backend.close()


if __name__ == "__main__":
    regressions()
    if "--live" in sys.argv:
        backends()
