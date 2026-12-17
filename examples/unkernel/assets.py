"""Load the upstream browser runtime and guest image into memory, with pinned hashes."""

import hashlib
import io
from pathlib import Path
import tarfile
import urllib.parse
import urllib.request

VERSION = "0.3.0-261211-8c60aa6"
SDK = (
    f"https://registry.npmjs.org/unkernel/-/unkernel-{VERSION}.tgz",
    6588404,
    "8171889657a74a951d824f1bc9ab8b0347b3f124aa313a3cf4f6acd64ec75a74",
)
DEBIAN = (
    f"https://github.com/pithings/unkernel/releases/download/v{VERSION}/debian.erofs",
    77791232,
    "15c80aff5089bf6cbcd82964bcecafa1bea5086aa526170bcbd4974b947cdf78",
)
HERE = Path(__file__).resolve().parent


class OnlyReleaseHosts(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != "https" or parsed.netloc not in {
            "github.com",
            "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
        }:
            raise RuntimeError("Unexpected asset redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def asset(spec, cached=None):
    url, size, digest = spec
    opener = urllib.request.build_opener(OnlyReleaseHosts(), urllib.request.ProxyHandler({}))
    with cached.open("rb") if cached else opener.open(url, timeout=90) as stream:
        data = stream.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise RuntimeError("Unexpected archive size or SHA-256")
    return data


def load(directory=None):
    # No node_modules, install scripts, disk extraction or host directory sharing.
    sdk = asset(SDK, directory / "unkernel.tgz" if directory else None)
    files = {
        "/": ("text/html; charset=utf-8", (HERE / "index.html").read_bytes()),
        "/tab.mjs": ("text/javascript", (HERE / "tab.mjs").read_bytes()),
        "/tab.css": ("text/css", (HERE / "tab.css").read_bytes()),
    }
    with tarfile.open(fileobj=io.BytesIO(sdk), mode="r:gz") as archive:
        for path in ("web.mjs", "_chunks/core.mjs", "unkernel.wasm"):
            member = archive.getmember("package/dist/" + path)
            if not member.isfile() or member.size > 16 * 1024 * 1024:
                raise RuntimeError("Invalid SDK asset")
            mime = "application/wasm" if path.endswith(".wasm") else "text/javascript"
            files["/sdk/" + path] = (mime, archive.extractfile(member).read())
    files["/debian.erofs"] = (
        "application/octet-stream",
        asset(DEBIAN, directory / "debian.erofs" if directory else None),
    )
    return files
