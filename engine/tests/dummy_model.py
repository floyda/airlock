"""A fake model API on the host, for spend tests. It answers every POST to /v1/messages with a streamed reply
whose token counts cost a known amount at the price table's rates, and remembers every request it was sent."""
import http.server
import json
import threading
import time

MODEL = "claude-haiku-5-5"
INPUT_PRICE = 0.50          # dollars a million input tokens, as engine/src/airlock_engine/prices.json has it


class DummyModel:
    def __init__(self, port: int, usd_a_call: float = 0.05, searches_a_call: int = 0) -> None:
        self.hits: list[tuple[float, str, str]] = []        # when, method, path
        self.usd_a_call = usd_a_call
        self.searches_a_call = searches_a_call              # web searches each reply says it made, a cent each
        self.uncountable = 0        # the next this many replies are sent whole, which the meter is not handed
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _any(self) -> None:
                self.rfile.read(int(self.headers.get("content-length") or 0))
                owner.hits.append((time.monotonic(), self.command, self.path))
                tokens = int(owner.usd_a_call / INPUT_PRICE * 1_000_000)
                start = {"type": "message_start", "message": {"model": MODEL, "usage": {"input_tokens": tokens, "output_tokens": 0}}}
                delta = {"type": "message_delta", "usage": {"output_tokens": 0}}
                if owner.searches_a_call:
                    delta["usage"]["server_tool_use"] = {"web_search_requests": owner.searches_a_call}
                body = (f"event: message_start\ndata: {json.dumps(start)}\n\n"
                        f"event: message_delta\ndata: {json.dumps(delta)}\n\n"
                        'event: message_stop\ndata: {"type": "message_stop"}\n\n').encode()
                if owner.uncountable:
                    # Whole, with its length, over HTTP/1.0: the gateway cannot tell its end from a cut
                    # connection, so it offers the meter no way to read it (checks file, check 4).
                    owner.uncountable -= 1
                    self.protocol_version, self.close_connection = "HTTP/1.0", True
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
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body))

            do_POST = do_GET = do_HEAD = _any

            def log_message(self, *args: object) -> None:
                pass

        self._server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self.port = self._server.server_address[1]          # the one it was given, or the one picked for 0

    def calls(self) -> int:
        return sum(1 for _, method, path in self.hits if (method, path) == ("POST", "/v1/messages"))

    def __enter__(self) -> "DummyModel":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
