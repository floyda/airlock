"""Extra certificate trust for the image build, on real small images and with no special network: a throwaway
certificate authority signs a local HTTPS server run inside the container, and each fetch succeeds only when that
authority is in images/extra-ca/. Run with `uv run pytest -m docker`; the default run leaves these out."""
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from airlock_sandbox import paths

pytestmark = pytest.mark.docker

SMALL = os.environ.get("AIRLOCK_TEST_SMALL_IMAGE", "python:3.14-slim")
NODE = os.environ.get("AIRLOCK_TEST_NODE_IMAGE", "node:22-slim")
DOCKERFILE = (paths.HERE / "Dockerfile").read_text()
UV_IMAGE = re.search(r"^ARG UV_IMAGE=(\S+)$", DOCKERFILE, re.M).group(1)
TRUST_ENV = re.search(r"^ENV SSL_CERT_FILE=.*$", DOCKERFILE, re.M).group(0)

# A server on 127.0.0.1 inside the container that answers every request with 404, using the throwaway certificate.
SERVER = """\
import http.server, ssl, sys, threading
class Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(404); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b'{"error": "not found"}')
    do_HEAD = do_GET
    def log_message(self, *args): pass
server = http.server.ThreadingHTTPServer(("127.0.0.1", 8443), Answer)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/srv/server.crt", "/srv/server.key")
server.socket = context.wrap_socket(server.socket, server_side=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
"""
FETCH = SERVER + """\
import urllib.request, urllib.error
try:
    urllib.request.urlopen("https://localhost:8443/")
except urllib.error.HTTPError as answered:
    print("answered", answered.code)
"""
NODE_SERVER = """\
const https = require("https"), fs = require("fs"), { execFileSync } = require("child_process");
const server = https.createServer({ cert: fs.readFileSync("/srv/server.crt"), key: fs.readFileSync("/srv/server.key") },
  (req, res) => { res.writeHead(404, { "Content-Type": "application/json" }); res.end('{"error": "not found"}'); });
server.listen(8443, "127.0.0.1", () => {
  try { execFileSync("npm", ["view", "demo", "--registry", "https://localhost:8443/", "--fetch-retries", "0"],
                     { stdio: "inherit" }); }
  catch (failed) { process.exitCode = 1; }
  server.close();
});
"""


def present(name: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", name], capture_output=True).returncode == 0


@pytest.fixture(scope="module")
def docker_ready():
    if shutil.which("docker") is None or shutil.which("openssl") is None:
        pytest.skip("docker or openssl is not installed")
    asked = subprocess.run(["docker", "info"], capture_output=True)
    if asked.returncode != 0:
        pytest.skip("Docker cannot be asked: " + asked.stderr.decode(errors="replace").strip()[:200])


@pytest.fixture(scope="module")
def authority(tmp_path_factory, docker_ready) -> Path:
    """A throwaway certificate authority, and a certificate it signed for localhost."""
    where = tmp_path_factory.mktemp("ca")

    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=where, check=True, capture_output=True)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=airlock test authority",
            "-keyout", "ca.key", "-out", "ca.crt")
    openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost", "-keyout", "server.key", "-out", "server.csr")
    (where / "san.ext").write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\n")
    openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-days", "1",
            "-extfile", "san.ext", "-out", "server.crt")
    return where


@pytest.fixture
def images():
    made: list[str] = []
    yield made
    for name in made:
        subprocess.run(["docker", "image", "rm", "-f", name], capture_output=True)


def build_small(tmp: Path, authority: Path, images: list[str], *, trusted: bool, base: str, uv: bool = False) -> str:
    """A small image that takes the extra-certificate step exactly as the real Dockerfile does."""
    context = tmp / uuid.uuid4().hex[:8]
    (context / "extra-ca").mkdir(parents=True)
    (context / "extra-ca" / ".gitkeep").write_text("")
    if trusted:
        shutil.copy(authority / "ca.crt", context / "extra-ca" / "test-authority.pem")   # .pem, to check it is taken
    shutil.copy(paths.HERE / "extra-ca.sh", context / "extra-ca.sh")
    for name in ("server.crt", "server.key"):
        shutil.copy(authority / name, context / name)
    lines = [f"FROM {UV_IMAGE} AS uv"] if uv else []
    lines += [f"FROM {base}", "USER root",
              "COPY extra-ca/ /tmp/extra-ca/", "COPY extra-ca.sh /usr/local/sbin/airlock-extra-ca",
              "RUN /usr/local/sbin/airlock-extra-ca /tmp/extra-ca", TRUST_ENV,
              "COPY server.crt server.key /srv/"]
    if uv:
        lines.append("COPY --from=uv /uv /usr/local/bin/uv")
    (context / "Dockerfile").write_text("\n".join(lines) + "\n")
    name = f"airlock-ca-test:{uuid.uuid4().hex[:12]}"
    subprocess.run(["docker", "build", "-q", "-t", name, str(context)], check=True, capture_output=True)
    images.append(name)
    return name


def run_in(name: str, *argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "run", "--rm", "--network", "none", name, *argv], capture_output=True, timeout=300)


@pytest.fixture
def small(docker_ready):
    if not present(SMALL):
        pytest.skip(f"the small image {SMALL} is not on this machine; pull it, or name another in AIRLOCK_TEST_SMALL_IMAGE")


def test_a_fetch_from_a_server_signed_by_the_extra_authority_succeeds_only_when_it_is_trusted(tmp_path, authority, images, small):
    trusted = build_small(tmp_path, authority, images, trusted=True, base=SMALL)
    plain = build_small(tmp_path, authority, images, trusted=False, base=SMALL)
    ran = run_in(trusted, "python3", "-c", FETCH)
    assert ran.returncode == 0 and ran.stdout.decode().strip() == "answered 404", ran.stderr.decode()[-500:]
    refused = run_in(plain, "python3", "-c", FETCH)
    assert refused.returncode != 0 and b"CERTIFICATE_VERIFY_FAILED" in refused.stderr


def test_uv_trusts_the_extra_authority_through_the_settings_the_dockerfile_gives_it(tmp_path, authority, images, small):
    if not present(UV_IMAGE):
        pytest.skip(f"the uv image {UV_IMAGE} is not on this machine; pull it first")
    script = SERVER + """\
import subprocess, sys
said = subprocess.run(["uv", "pip", "compile", "--no-cache", "--index-url", "https://localhost:8443/simple/", "-"],
                      input=b"demo\\n", capture_output=True)
sys.stdout.buffer.write(said.stderr)
"""
    trusted = run_in(build_small(tmp_path, authority, images, trusted=True, base=SMALL, uv=True), "python3", "-c", script)
    plain = run_in(build_small(tmp_path, authority, images, trusted=False, base=SMALL, uv=True), "python3", "-c", script)
    # Trusted, the index is reached and has no such package; untrusted, the connection itself is refused.
    assert b"certificate" not in trusted.stdout.lower() and b"demo" in trusted.stdout, trusted.stdout.decode()[-500:]
    assert b"certificate" in plain.stdout.lower(), plain.stdout.decode()[-500:]


def test_npm_trusts_the_extra_authority_through_the_settings_the_dockerfile_gives_it(tmp_path, authority, images, docker_ready):
    if not present(NODE):
        pytest.skip(f"the Node image {NODE} is not on this machine; pull it, or name another in AIRLOCK_TEST_NODE_IMAGE")
    if run_in(NODE, "sh", "-c", "command -v update-ca-certificates").returncode != 0:
        pytest.skip(f"{NODE} has no update-ca-certificates; name one that does in AIRLOCK_TEST_NODE_IMAGE")
    trusted = run_in(build_small(tmp_path, authority, images, trusted=True, base=NODE), "node", "-e", NODE_SERVER)
    plain = run_in(build_small(tmp_path, authority, images, trusted=False, base=NODE), "node", "-e", NODE_SERVER)
    said, refused = (trusted.stdout + trusted.stderr).decode(), (plain.stdout + plain.stderr).decode()
    assert "E404" in said and "certificate" not in said.lower(), said[-500:]
    assert "E404" not in refused and re.search(r"certificate|UNABLE_TO_VERIFY|SELF_SIGNED", refused, re.I), refused[-500:]
