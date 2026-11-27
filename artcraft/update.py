import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile
import urllib.request
import urllib.error
import zipfile


ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("artcraft_server", ROOT / "server.py")
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


def release(app, tag="latest"):
    suffix = "latest" if tag == "latest" else f"tags/v{tag}"
    request = urllib.request.Request(f"https://api.github.com/repos/storytold/{app}/releases/{suffix}",
                                     headers={"User-Agent": "ArtCraft-maintenance"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise


def cli_version(path):
    result = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=15, check=True)
    match = re.search(r"\b\d+\.\d+\.\d+\b", result.stdout)
    if match is None:
        raise ValueError(f"Unrecognized version from {path}")
    return match.group()


def probe(app, path, flags):
    backend = server.Backend(app, [str(path), "mcp", *flags])
    try:
        if not server.list_records(backend, "tools/list", "tools"):
            raise RuntimeError(f"{app} exposes no tools")
    finally:
        backend.close()


def install(app, version, flags):
    data = release(app, version)
    assets = [a for a in data["assets"] if a["name"] == f"{app}-cli-{version}-macos-universal.zip"]
    if len(assets) != 1:
        raise ValueError(f"No unique official universal CLI archive for {app} {version}")
    asset = assets[0]
    digest = asset.get("digest", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError(f"Missing SHA-256 for {asset['name']}")
    url = asset["browser_download_url"]
    if not url.startswith(f"https://github.com/storytold/{app}/releases/download/"):
        raise ValueError("Unexpected release asset URL")
    with tempfile.TemporaryDirectory(prefix="artcraft-update-") as folder:
        folder = Path(folder)
        chunk_size = 262144

        def download(start):
            end = min(start + chunk_size, asset["size"]) - 1
            path = folder / f"{start}.part"
            completed = 0
            with path.open("wb") as output:
                for attempt in range(4):
                    piece = folder / f"{start}.download"
                    headers = folder / f"{start}.headers"
                    first = start + completed
                    result = subprocess.run(["/usr/bin/curl", "-fsSL", "--connect-timeout", "15", "--max-time", "60",
                                             "--range", f"{first}-{end}", "-D", str(headers),
                                             url, "-o", str(piece)], capture_output=True)
                    expected = f"content-range: bytes {first}-{end}/{asset['size']}"
                    if piece.exists() and expected in headers.read_text().lower():
                        size = piece.stat().st_size
                        if size > end - first + 1:
                            raise ValueError("Incorrect download range size")
                        output.write(piece.read_bytes())
                        completed += size
                    piece.unlink(missing_ok=True)
                    headers.unlink(missing_ok=True)
                    if completed == end - start + 1:
                        return path
                raise RuntimeError(f"Could not download verified range {start}-{end}: curl {result.returncode}")

        with ThreadPoolExecutor(max_workers=24) as pool:
            parts = list(pool.map(download, range(0, asset["size"], chunk_size)))
        archive = folder / "cli.zip"
        hasher = hashlib.sha256()
        with archive.open("wb") as output:
            for part in parts:
                data = part.read_bytes()
                output.write(data)
                hasher.update(data)
                part.unlink()
        if hasher.hexdigest() != digest.split(":")[1]:
            raise ValueError("Release SHA-256 mismatch")
        candidate = folder / f"{app}-cli"
        with zipfile.ZipFile(archive) as package:
            members = [m for m in package.infolist() if Path(m.filename).name == candidate.name]
            if len(members) != 1:
                raise ValueError("Missing unique CLI executable")
            with package.open(members[0]) as source, candidate.open("wb") as output:
                shutil.copyfileobj(source, output)
        candidate.chmod(0o755)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(candidate)], check=True,
                       capture_output=True)
        signature = subprocess.run(["/usr/bin/codesign", "-dv", str(candidate)],
                                   capture_output=True, text=True, check=True)
        if "TeamIdentifier=DJ6XS33FX8" not in signature.stderr:
            raise ValueError("Unexpected CLI signing identity")
        if cli_version(candidate) != version:
            raise ValueError("Downloaded CLI version mismatch")
        probe(app, candidate, flags)
        link = Path.home() / f".local/bin/{app}-cli"
        target = link.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, staged = tempfile.mkstemp(prefix=f".{app}-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as output, candidate.open("rb") as source:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(staged, 0o755)
            os.replace(staged, target)
        finally:
            if os.path.exists(staged):
                os.unlink(staged)


def check_app(app, apps, apply, local):
    bundle_name = {"craft-launcher": "artcraft launcher", "craft-anything": "craft anything"}.get(app, app)
    bundle = apps.get(bundle_name)
    if bundle is None:
        raise FileNotFoundError("Desktop app is not installed")
    version = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())["CFBundleShortVersionString"]
    latest = None if local else release(app)["tag_name"].removeprefix("v")
    if app == "craft-launcher":
        print(f"{app}: app={version} latest={latest or 'not checked'}", flush=True)
        return
    bundled = bundle / f"Contents/MacOS/{app}-cli"
    cli = bundled if bundled.is_file() else Path.home() / f".local/bin/{app}-cli"
    current = cli_version(cli) if cli.exists() else "missing"
    print(f"{app}: app={version} cli={current} latest={latest or 'not checked'}", flush=True)
    if current != version and not bundled.is_file() and apply:
        install(app, version, server.APPS[app][1])
        current = cli_version(cli)
        print(f"{app}: updated CLI to {current}", flush=True)
    if current != version:
        raise RuntimeError("CLI does not match installed app")
    probe(app, cli, server.APPS[app][1])
    if latest is not None and latest != version:
        print(f"{app}: newer desktop app is available through the launcher", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--local", action="store_true")
    args = parser.parse_args()
    apps = {p.stem.lower(): p for p in Path("/Applications").glob("*.app")}
    errors = []
    with open(__file__) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = {app: pool.submit(check_app, app, apps, args.apply, args.local)
                       for app in server.APPS}
            for app, result in pending.items():
                try:
                    result.result()
                except Exception as error:
                    errors.append(f"{app}: {error}")
                    print(errors[-1], flush=True)
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
