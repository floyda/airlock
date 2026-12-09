"""Extra certificate trust for the image build, on real small images and with no special network: a throwaway
certificate authority signs a local HTTPS server run inside a build step, and each fetch succeeds only when that
authority is in images/extra-ca/. The fetch is made while the image is built, as the real build's downloads are, and
what it said is read from the image afterwards. Run with `uv run pytest -m docker`; the default run leaves these out."""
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
NODE = os.environ.get("AIRLOCK_TEST_NODE_IMAGE", "node:22")
DOCKERFILE = (paths.HERE / "Dockerfile").read_text()
UV_IMAGE = re.search(r"^ARG UV_IMAGE=(\S+)$", DOCKERFILE, re.M).group(1)
TRUST_RUN = re.search(r"^RUN /usr/local/sbin/airlock-extra-ca .*$", DOCKERFILE, re.M).group(0)
TRUST_ARGS = re.findall(r"^ARG (?:SSL_CERT_FILE|NODE_EXTRA_CA_CERTS)=\S+$", DOCKERFILE, re.M)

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
# npm runs as a child the server does not wait on: a blocking call would stop this process answering it.
NODE_SERVER = """\
const https = require("https"), fs = require("fs"), { execFile } = require("child_process");
const server = https.createServer({ cert: fs.readFileSync("/srv/server.crt"), key: fs.readFileSync("/srv/server.key") },
  (req, res) => { res.writeHead(404, { "Content-Type": "application/json" }); res.end('{"error": "not found"}'); });
server.listen(8443, "127.0.0.1", () => {
  execFile("npm", ["view", "demo", "--registry", "https://localhost:8443/", "--fetch-retries", "0"], { timeout: 120000 },
           (failed, stdout, stderr) => {
    process.stdout.write(stdout + stderr);
    if (failed) process.exitCode = 1;
    server.close();
  });
});
"""


def present(name: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", name], capture_output=True, timeout=60).returncode == 0


@pytest.fixture(scope="module")
def docker_ready():
    if shutil.which("docker") is None or shutil.which("openssl") is None:
        pytest.skip("docker or openssl is not installed")
    asked = subprocess.run(["docker", "info"], capture_output=True, timeout=60)
    if asked.returncode != 0:
        pytest.skip("Docker cannot be asked: " + asked.stderr.decode(errors="replace").strip()[:200])


@pytest.fixture(scope="module")
def authority(tmp_path_factory, docker_ready) -> Path:
    """A throwaway certificate authority, and a certificate it signed for localhost."""
    where = tmp_path_factory.mktemp("ca")

    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=where, check=True, capture_output=True, timeout=60)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=airlock test authority",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", "ca.key", "-out", "ca.crt")
    openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost", "-keyout", "server.key", "-out", "server.csr")
    # Python checks a chain strictly: a certificate with no authority key identifier is refused whoever signed it.
    (where / "san.ext").write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\n"
                                   "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
    openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-days", "1",
            "-extfile", "san.ext", "-out", "server.crt")
    return where


@pytest.fixture
def images():
    made: list[str] = []
    yield made
    for name in made:
        subprocess.run(["docker", "image", "rm", "-f", name], capture_output=True, timeout=60)


def build_small(tmp: Path, authority: Path, images: list[str], *, trusted: bool, base: str, program: str, script: str,
                uv: bool = False) -> str:
    """A small image that takes the extra-certificate step exactly as the real Dockerfile does, then runs `script`
    with `program` in a build step of its own. What the step printed and its exit status are kept in /srv."""
    context = tmp / uuid.uuid4().hex[:8]
    (context / "extra-ca").mkdir(parents=True)
    (context / "extra-ca" / ".gitkeep").write_text("")
    if trusted:
        shutil.copy(authority / "ca.crt", context / "extra-ca" / "test-authority.pem")   # .pem, to check it is taken
    shutil.copy(paths.HERE / "extra-ca.sh", context / "extra-ca.sh")
    for name in ("server.crt", "server.key"):
        shutil.copy(authority / name, context / name)
    (context / "script").write_text(script)
    lines = [f"FROM {UV_IMAGE} AS uv"] if uv else []
    lines += [f"FROM {base}", "USER root",
              "COPY extra-ca/ /tmp/extra-ca/", "COPY extra-ca.sh /usr/local/sbin/airlock-extra-ca",
              TRUST_RUN, *TRUST_ARGS,
              "COPY server.crt server.key script /srv/"]
    if uv:
        lines.append("COPY --from=uv /uv /usr/local/bin/uv")
    # The step never fails the build: what it said is the thing under test.
    lines.append(f"RUN {program} /srv/script > /srv/said 2>&1; echo $? > /srv/status")
    (context / "Dockerfile").write_text("\n".join(lines) + "\n")
    name = f"airlock-ca-test:{uuid.uuid4().hex[:12]}"
    subprocess.run(["docker", "build", "-q", "-t", name, str(context)], check=True, capture_output=True, timeout=600)
    images.append(name)
    return name


def run_in(name: str, *argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "run", "--rm", "--network", "none", name, *argv], capture_output=True, timeout=300)


def said_in(name: str) -> tuple[int, str]:
    """The exit status of the image's build-time step, and what it printed."""
    status = run_in(name, "cat", "/srv/status").stdout.decode().strip()
    return int(status), run_in(name, "cat", "/srv/said").stdout.decode(errors="replace")


@pytest.fixture
def small(docker_ready):
    if not present(SMALL):
        pytest.skip(f"the small image {SMALL} is not on this machine; pull it, or name another in AIRLOCK_TEST_SMALL_IMAGE")


def test_a_fetch_from_a_server_signed_by_the_extra_authority_succeeds_only_when_it_is_trusted(tmp_path, authority, images, small):
    make = lambda trusted: build_small(tmp_path, authority, images, trusted=trusted, base=SMALL, program="python3", script=FETCH)
    status, said = said_in(make(True))
    assert status == 0 and said.strip() == "answered 404", said[-500:]
    status, said = said_in(make(False))
    assert status != 0 and "CERTIFICATE_VERIFY_FAILED" in said, said[-500:]


def test_the_trust_settings_do_not_stay_in_the_image_s_environment(tmp_path, authority, images, small):
    name = build_small(tmp_path, authority, images, trusted=True, base=SMALL, program="python3", script=FETCH)
    before = set(run_in(SMALL, "env").stdout.decode().split())
    after = set(run_in(name, "env").stdout.decode().split())
    assert {line.split("=")[0] for line in after - before} <= {"HOSTNAME"}
    assert not any(line.startswith(("SSL_CERT_FILE=", "NODE_EXTRA_CA_CERTS=")) for line in after)


def test_uv_trusts_the_extra_authority_through_the_settings_the_dockerfile_gives_it(tmp_path, authority, images, small):
    if not present(UV_IMAGE):
        pytest.skip(f"the uv image {UV_IMAGE} is not on this machine; pull it first")
    script = SERVER + """\
import subprocess, sys
said = subprocess.run(["uv", "pip", "compile", "--no-cache", "--index-url", "https://localhost:8443/simple/", "-"],
                      input=b"demo\\n", capture_output=True)
sys.stdout.buffer.write(said.stderr)
"""
    make = lambda trusted: build_small(tmp_path, authority, images, trusted=trusted, base=SMALL, program="python3",
                                       script=script, uv=True)
    _, trusted = said_in(make(True))
    _, plain = said_in(make(False))
    # Trusted, the index is reached and has no such package; untrusted, the connection itself is refused.
    assert "certificate" not in trusted.lower() and "demo" in trusted, trusted[-500:]
    assert "certificate" in plain.lower(), plain[-500:]


def test_npm_trusts_the_extra_authority_through_the_settings_the_dockerfile_gives_it(tmp_path, authority, images, docker_ready):
    if not present(NODE):
        pytest.skip(f"the Node image {NODE} is not on this machine; pull it, or name another in AIRLOCK_TEST_NODE_IMAGE")
    if run_in(NODE, "sh", "-c", "command -v update-ca-certificates").returncode != 0:
        pytest.skip(f"{NODE} has no update-ca-certificates; name one that does in AIRLOCK_TEST_NODE_IMAGE")
    make = lambda trusted: build_small(tmp_path, authority, images, trusted=trusted, base=NODE, program="node", script=NODE_SERVER)
    _, said = said_in(make(True))
    _, refused = said_in(make(False))
    assert "E404" in said and "certificate" not in said.lower(), said[-500:]
    assert "E404" not in refused and re.search(r"certificate|UNABLE_TO_VERIFY|SELF_SIGNED", refused, re.I), refused[-500:]
