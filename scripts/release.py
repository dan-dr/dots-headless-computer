"""Fetch the pinned Codex Linux package. Never run an archive's installer."""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import platform
import stat
import tarfile
import tempfile
import urllib.parse
import urllib.request

from connector import checksum, require

VERSION = "0.178.0"
RELEASE = f"https://github.com/openai/codex/releases/download/rust-v{VERSION}"
HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}


@dataclass(frozen=True)
class Package:
    size: int
    digest: str
    members: dict


PACKAGES = {
    "x86_64": Package(
        195735218,
        "493626d618ba486c9322d273f475d28ab55d45301c4827f148b702a39377a84d",
        {
            "bin/codex": (308552632, "fd1a66f8a2b9da897fab5da8918ed8fa34c821e16ab15c1ecf3dc82dce89d3f4"),
            "codex-package.json": (246, "2e93772f38a756811cce68a102e28e897cca45b4091fceaaa747d82449b069f2"),
            "codex-path/rg": (5220648, "a60f4ad2206cb0234c077d9789231fd8a0f9895ff2e2dbbb3d2c944dc14b2613"),
            "codex-resources/bwrap": (
                492984,
                "512b7d47b27de10e13e86525a03d43c1a85422021b013bb15dc6384ae51f6425",
            ),
        },
    ),
    "aarch64": Package(
        197392908,
        "bff839b7a3e92e73b3258f3edf5c518ce2c14d25541430f1e74f8bbb2fcaeb5c",
        {
            "bin/codex": (303571488, "fc56ff3620a5b77ec2514f989311e9fcfd5ecef297d2bd8586fa88fa39ee3511"),
            "codex-package.json": (247, "42dfd7ea6daa510bd7ba0f71e1b904869debbfbdcfc9af7bef080515a2421467"),
            "codex-path/rg": (4400648, "f27e3e91d65cb9c31bbc607444a9d315ad5657ac4f2794991832d5d1f9e8b2f7"),
            "codex-resources/bwrap": (
                529304,
                "0d784834f1674ff02aee25b42f2cbcfd27c5305863806cd6475d0eac8e33c378",
            ),
        },
    ),
}


def machine():
    require(platform.system() == "Linux", "Run on the target Linux computer")
    arch = platform.machine()
    require(arch in PACKAGES, "Supported Linux architectures are x86_64 and aarch64")
    return arch


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urllib.parse.urlsplit(newurl)
        require(url.scheme == "https" and url.netloc in HOSTS, "Unexpected release redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def copy_checked(source, target, size, digest, *, progress=False):
    total = 0
    milestone = 25
    hashed = hashlib.sha256()
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        total += len(chunk)
        require(total <= size, "Download exceeds pinned size")
        hashed.update(chunk)
        target.write(chunk)
        if progress and total * 100 >= size * milestone:
            print(f"Downloaded {milestone}%.", flush=True)
            milestone += 25
    require(total == size and hashed.hexdigest() == digest, "Pinned size or SHA-256 mismatch")


def verify(directory, package):
    owner = os.getuid()
    files = {directory / name for name in package.members}
    directories = {directory, *(file.parent for file in files)}
    for parent in directories:
        require(
            parent.is_dir()
            and not parent.is_symlink()
            and parent.resolve() == parent.absolute()
            and parent.stat().st_uid == owner
            and not parent.stat().st_mode & 0o022,
            "Untrusted Codex package directory",
        )
        require(
            all(path in files or path in directories for path in parent.iterdir()),
            "Unexpected entry in the Codex package",
        )
    for name, (size, digest) in package.members.items():
        path = directory / name
        require(
            not path.is_symlink()
            and path.resolve() == path.absolute()
            and path.is_file()
            and path.stat().st_size == size
            and checksum(path) == digest,
            "Installed Codex package differs from the release pin",
        )
        mode = 0o644 if name.endswith(".json") else 0o755
        require(
            stat.S_IMODE(path.stat().st_mode) == mode and path.stat().st_uid == owner,
            "Insecure Codex file permissions",
        )


def unpack(stream, directory, package):
    remaining = set(package.members)
    with tarfile.open(fileobj=stream, mode="r|gz", bufsize=1024 * 1024) as archive:
        for member in archive:
            if member.name not in package.members:
                continue
            size, digest = package.members[member.name]
            require(
                member.name in remaining and member.isfile() and member.size == size,
                "Unexpected Codex archive layout",
            )
            path = directory / member.name
            path.parent.mkdir(mode=0o755, exist_ok=True)
            path.parent.chmod(0o755)
            with archive.extractfile(member) as source, path.open("xb") as target:
                copy_checked(source, target, size, digest)
            path.chmod(0o644 if member.name.endswith(".json") else 0o755)
            remaining.remove(member.name)
    require(not remaining, "Codex package is missing required files")


def provide(directory, archive=None):
    """Populate an empty trusted staging directory or verify a previous installation."""
    arch = machine()
    package = PACKAGES[arch]
    if directory.exists():
        require(directory.is_dir() and not directory.is_symlink(), "Invalid package directory")
        verify(directory, package)
        return
    url = f"{RELEASE}/codex-package-{arch}-unknown-linux-musl.tar.gz"
    print(f"Checking Codex {VERSION} for Linux {arch} (about 190 MiB).", flush=True)
    with tempfile.TemporaryDirectory(dir=directory.parent) as tmp:
        staged = Path(tmp) / "package"
        staged.mkdir()
        with tempfile.TemporaryFile(dir=tmp) as file:
            if archive is None:
                opener = urllib.request.build_opener(ReleaseRedirect(), urllib.request.ProxyHandler({}))
                source = opener.open(url, timeout=90)
            else:
                require(archive.is_file() and not archive.is_symlink(), "Use a regular package file")
                source = archive.open("rb")
            with source:
                copy_checked(source, file, package.size, package.digest, progress=archive is None)
            file.seek(0)
            unpack(file, staged, package)
        staged.chmod(0o755)
        verify(staged, package)
        staged.rename(directory)
