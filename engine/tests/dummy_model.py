"""A fake model API on the host, for spend tests. It answers every POST to /v1/messages with a streamed reply
whose token counts cost a known amount at the price table's rates, and remembers every request it was sent.
Every reply closes its connection, so a connection the gateway pooled never outlives the dummy that took it."""
import http.server
import json
import threading
import time

MODEL = "claude-haiku-5-5"
INPUT_PRICE = 0.50          # dollars a million input tokens, as engine/src/airlock_engine/prices.json has it


SILENT = "drop this call"   # the message of a call the dummy drops while `silent` is above 0


def _content(asked: object) -> object:
    messages = asked.get("messages") if isinstance(asked, dict) else None
    return messages[0].get("content") if isinstance(messages, list) and messages and isinstance(messages[0], dict) else None


class _Cut(Exception):
    """A request's connection ended before its body did."""


class DummyModel:
    def __init__(self, port: int, usd_a_call: float = 0.05, searches_a_call: int = 0, host: str = "0.0.0.0") -> None:
        self.hits: list[tuple[float, str, str]] = []        # when, method, path
        self.asked: list[object] = []                       # each request's body, as JSON; None when it was not
        # Requests whose headers came and whose body never did: the connection ended first. Never a call.
        self.aborted: list[tuple[float, str, str]] = []
        self.usd_a_call = usd_a_call
        self.searches_a_call = searches_a_call              # web searches a reply to a call with web search made, a cent each
        self.uncountable = 0        # the next this many replies are sent whole, which the meter is not handed
        # The next this many calls whose one message is SILENT are taken whole and the connection closed with no
        # reply. Other calls are answered as ever, so a stand-in can interleave dropped calls and answered ones.
        self.silent = 0
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _body(self) -> bytes:
                """The request's body. Raises _Cut when the connection ended before all of it came."""
                if "chunked" not in (self.headers.get("transfer-encoding") or "").lower():
                    wanted = int(self.headers.get("content-length") or 0)
                    data = self.rfile.read(wanted)
                    if len(data) < wanted:
                        raise _Cut()
                    return data
                data = b""      # the gateway may pass a body on in chunks
                while True:
                    line = self.rfile.readline()
                    if not line.strip():
                        raise _Cut()
                    if not (size := int(line.split(b";")[0], 16)):
                        break
                    data += self.rfile.read(size)
                    self.rfile.readline()
                while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                    pass        # trailers
                return data

            def _any(self) -> None:
                try:
                    raw = self._body()
                except _Cut:
                    owner.aborted.append((time.monotonic(), self.command, self.path))
                    self.close_connection = True
                    return
                try:
                    asked = json.loads(raw)
                except ValueError:
                    asked = None
                owner.hits.append((time.monotonic(), self.command, self.path))
                owner.asked.append(asked)
                if owner.silent and _content(asked) == SILENT:
                    # As an upstream that drops the call: the request was read, and nothing at all is answered.
                    owner.silent -= 1
                    self.close_connection = True
                    return
                tools = asked.get("tools") if isinstance(asked, dict) and isinstance(asked.get("tools"), list) else []
                searching = any(isinstance(each, dict) and str(each.get("type")).startswith("web_search") for each in tools)
                self.close_connection = True
                tokens = int(owner.usd_a_call / INPUT_PRICE * 1_000_000)
                start = {"type": "message_start", "message": {"model": MODEL, "usage": {"input_tokens": tokens, "output_tokens": 0}}}
                delta = {"type": "message_delta", "usage": {"output_tokens": 0}}
                if owner.searches_a_call and searching:
                    delta["usage"]["server_tool_use"] = {"web_search_requests": owner.searches_a_call}
                body = (f"event: message_start\ndata: {json.dumps(start)}\n\n"
                        f"event: message_delta\ndata: {json.dumps(delta)}\n\n"
                        'event: message_stop\ndata: {"type": "message_stop"}\n\n').encode()
                if owner.uncountable:
                    # Whole, with its length, over HTTP/1.0: the gateway cannot tell its end from a cut
                    # connection, so it offers the meter no way to read it (checks file, check 4).
                    owner.uncountable -= 1
                    self.protocol_version = "HTTP/1.0"
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("content-length", str(len(body)))
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(body)
                    return
                # Chunked, as the real API streams: the gateway does not hand the meter a reply
                # whose end it could not tell from a cut connection (checks file, check 4).
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("transfer-encoding", "chunked")
                self.send_header("connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body))

            do_POST = do_GET = do_HEAD = _any

            def log_message(self, *args: object) -> None:
                pass

        self._server = http.server.ThreadingHTTPServer((host, port), Handler)
        self.port = self._server.server_address[1]          # the one it was given, or the one picked for 0

    def calls(self) -> int:
        return sum(1 for _, method, path in self.hits if (method, path) == ("POST", "/v1/messages"))

    def __enter__(self) -> "DummyModel":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
