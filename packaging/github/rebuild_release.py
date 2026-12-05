"""Recreate the audited Windows release bytes from a small seed and official assets.

Run with the seed's embedded CPython 3.14.3 on a Windows runner. This script does
not publish releases or read account credentials. All payloads and the resulting
ZIP must match the original SHA-256 records before another tool can upload them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile


OLLAMA_URL = "https://github.com/ollama/ollama/releases/download/v0.40.13/ollama-windows-amd64.zip"
MODEL_DIGEST = "85e4a5b7b8ef0e48af0e8658f5aaab9c2324c76c1641493f4d1e25fce54b18b9"
MODEL_URL = "https://registry.ollama.ai/v2/library/qwen3/blobs/sha256:" + MODEL_DIGEST
MODEL_PATH = "models/blobs/sha256-" + MODEL_DIGEST
CHUNK = 1024 * 1024


def report(**values):
    print(json.dumps(values, ensure_ascii=False), flush=True)


def ordinary(path: Path):
    """Reject symlinks/junctions before accessing a workspace or payload path."""
    for candidate in (path, *path.parents):
        if candidate.exists() or candidate.is_symlink():
            info = candidate.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("Workspace and payload paths must not contain reparse points")


def inside(root: Path, relative: str) -> Path:
    parts = PurePosixPath(relative).parts
    if not parts or PurePosixPath(relative).is_absolute() or "\\" in relative:
        raise ValueError("Invalid payload path")
    if any(part in {".", ".."} or ":" in part for part in parts):
        raise ValueError("Invalid payload path")
    path = root.joinpath(*parts)
    if not path.resolve().is_relative_to(root):
        raise ValueError("Payload path escaped the workspace")
    ordinary(path)
    return path


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_file(path: Path, record: dict):
    ordinary(path)
    if not path.is_file() or path.stat().st_size != record["file_size"]:
        raise ValueError("Missing or wrong-sized payload: " + record["filename"])
    if digest(path) != record["sha256"]:
        raise ValueError("Payload SHA-256 mismatch: " + record["filename"])


class StripCrossHostAuthorization(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        redirected = super().redirect_request(request, response, code, message, headers, new_url)
        if redirected is not None and urllib.parse.urlsplit(new_url).hostname != urllib.parse.urlsplit(request.full_url).hostname:
            redirected.remove_header("Authorization")
        return redirected


OPENER = urllib.request.build_opener(StripCrossHostAuthorization())


def anonymous_registry_token(challenge: str) -> str:
    """Handle only a public pull challenge, without a user login or credentials."""
    if not challenge.lower().startswith("bearer "):
        raise RuntimeError("Registry did not offer an anonymous Bearer pull challenge")
    attributes = dict(re.findall(r'([A-Za-z_]+)="([^\"]*)"', challenge))
    realm = attributes.get("realm", "")
    parsed = urllib.parse.urlsplit(realm)
    allowed = {"ollama.com", "auth.ollama.com", "registry.ollama.com", "registry.ollama.ai"}
    if parsed.scheme != "https" or parsed.hostname not in allowed or parsed.username or parsed.password:
        raise RuntimeError("Unexpected registry authentication origin")
    parameters = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    for name in ("service", "scope"):
        if name in attributes:
            parameters.append((name, attributes[name]))
    token_url = urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(parameters)))
    request = urllib.request.Request(token_url, headers={"User-Agent": "cidaren-exact-release-rebuilder"})
    with OPENER.open(request, timeout=60) as response:
        payload = json.loads(response.read(1024 * 1024))
    token = payload.get("token") or payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("Anonymous registry access was unavailable")
    return token


def download(url: str, target: Path, root: Path, expected: dict | None = None, registry=False):
    ordinary(target)
    if target.exists():
        if expected is None:
            raise ValueError("Download cache already exists; use a fresh temporary workspace")
        check_file(target, expected)
        report(download_reused=target.name)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "cidaren-exact-release-rebuilder"}
    token_attempted = False
    for attempt in range(1, 4):
        temporary = inside(root, ".download-" + uuid.uuid4().hex + ".tmp")
        try:
            request = urllib.request.Request(url, headers=headers)
            try:
                response = OPENER.open(request, timeout=90)
            except urllib.error.HTTPError as error:
                if error.code != 401 or not registry or token_attempted:
                    raise
                token_attempted = True
                headers["Authorization"] = "Bearer " + anonymous_registry_token(error.headers.get("WWW-Authenticate", ""))
                response = OPENER.open(urllib.request.Request(url, headers=headers), timeout=90)
            received = 0
            last_report = time.monotonic()
            sha256 = hashlib.sha256()
            with response, temporary.open("xb") as output:
                length = response.headers.get("Content-Length")
                length = int(length) if length else None
                report(download_started=target.name, bytes=length, attempt=attempt)
                while block := response.read(CHUNK):
                    output.write(block)
                    sha256.update(block)
                    received += len(block)
                    if time.monotonic() - last_report >= 30:
                        last_report = time.monotonic()
                        report(download=target.name, received=received, total=length)
            if length is not None and received != length:
                raise RuntimeError("Upstream download ended before its declared length")
            if expected and (received != expected["file_size"] or sha256.hexdigest() != expected["sha256"]):
                raise ValueError("Official asset does not match the audited size/SHA-256: " + target.name)
            if target.exists():
                raise ValueError("Download destination unexpectedly appeared")
            temporary.rename(target)
            report(download_verified=target.name, bytes=received, sha256=sha256.hexdigest())
            return
        except (OSError, RuntimeError, ValueError) as error:
            if temporary.exists():
                ordinary(temporary)
                temporary.unlink()  # Only our explicit uniquely named download, never a directory.
            report(download_retry=target.name, attempt=attempt, error_type=type(error).__name__)
            if attempt == 3 or isinstance(error, ValueError):
                raise
            time.sleep(2 * attempt)


def acquire_assets(root: Path, bundle: str, entries: list[dict]):
    prefix = bundle + "/runtime/ollama/"
    ollama_entries = [record for record in entries if record["filename"].startswith(prefix) and not record["filename"].endswith("/")]
    if len(ollama_entries) != 75:
        raise ValueError("Expected the audited 75-file Ollama runtime")
    missing = []
    for record in ollama_entries:
        target = inside(root, record["filename"])
        if target.exists():
            check_file(target, record)
        else:
            missing.append(record)
    if missing:
        upstream_zip = inside(root, ".ollama-0.40.13-windows-amd64.zip")
        download(OLLAMA_URL, upstream_zip, root)
        with zipfile.ZipFile(upstream_zip) as archive:
            names = [name for name in archive.namelist() if not name.endswith("/")]
            for index, record in enumerate(missing, 1):
                suffix = record["filename"][len(prefix):]
                matches = [name for name in names if name == suffix or name.endswith("/" + suffix)]
                if len(matches) != 1:
                    raise ValueError("Official Ollama archive has no unique match: " + suffix)
                target = inside(root, record["filename"])
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(matches[0]) as source, target.open("xb") as destination:
                    shutil.copyfileobj(source, destination, CHUNK)
                check_file(target, record)
                if index % 10 == 0:
                    report(ollama_files_verified=index, total=len(missing))
        ordinary(upstream_zip)
        upstream_zip.unlink()  # Release the verified upstream cache before the model/ZIP stage.
        report(ollama_runtime_verified=len(ollama_entries))

    model_name = bundle + "/" + MODEL_PATH
    model = next((record for record in entries if record["filename"] == model_name), None)
    if not model or model["sha256"] != MODEL_DIGEST or model["file_size"] != 2497280480:
        raise ValueError("The layout does not describe the pinned Qwen model")
    download(MODEL_URL, inside(root, model_name), root, expected=model, registry=True)


def original_extra(extra: bytes) -> bytes:
    """Strip generated ZIP64 fields; Python must regenerate them at real offsets."""
    fields = []
    offset = 0
    while offset < len(extra):
        if offset + 4 > len(extra):
            raise ValueError("Malformed ZIP extra metadata")
        identifier, size = struct.unpack_from("<HH", extra, offset)
        end = offset + 4 + size
        if end > len(extra):
            raise ValueError("Malformed ZIP extra metadata")
        if identifier != 1:
            fields.append(extra[offset:end])
        offset = end
    return b"".join(fields)


def restore_info(record: dict) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(record["filename"], tuple(record["date_time"]))
    for name in ("compress_type", "create_system", "reserved", "flag_bits", "volume", "internal_attr", "external_attr", "file_size"):
        setattr(info, name, record[name])
    # The audited producer used ZipInfo.from_file/writestr with version 20.
    # Central-directory ZIP64 size/offset fields raise the read-back version to
    # 45. Restore the pre-write version; FileHeader/_write_end_record raise it
    # again only where the original writer did, including small files >2GB in.
    if record["compress_type"] != zipfile.ZIP_DEFLATED or record["create_version"] not in (20, 45) or record["extract_version"] not in (20, 45):
        raise ValueError("Unexpected ZIP producer/version in pinned layout")
    info.create_version = info.extract_version = 20
    info.comment = bytes.fromhex(record["comment_hex"])
    info.extra = original_extra(bytes.fromhex(record["extra_hex"]))
    info.compress_level = 3
    return info


def rebuild(root: Path, output: Path, layout: dict):
    if output.exists():
        raise ValueError("Output already exists; refusing to overwrite it")
    output.parent.mkdir(parents=True, exist_ok=True)
    report(stage="rebuilding_exact_zip", entries=len(layout["entries"]))
    try:
        with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=3, allowZip64=True) as archive:
            archive.comment = bytes.fromhex(layout["comment_hex"])
            for index, record in enumerate(layout["entries"], 1):
                info = restore_info(record)
                with archive.open(info, "w") as destination:
                    if not record["filename"].endswith("/"):
                        with inside(root, record["filename"]).open("rb") as source:
                            # Match the original ZipFile.write copy block size.
                            shutil.copyfileobj(source, destination, 1024 * 8)
                if index % 100 == 0:
                    report(zip_entries_written=index, total=len(layout["entries"]))
        actual_hash = digest(output)
        if output.stat().st_size != layout["zip_bytes"] or actual_hash != layout["zip_sha256"]:
            raise ValueError("Rebuilt ZIP differs from the audited bytes; it must not be uploaded")
        report(result="EXACT_MATCH", zip=str(output), bytes=output.stat().st_size, sha256=actual_hash)
    except BaseException:
        # Keep an unsuccessful ZIP for diagnostics; the caller must not publish it.
        report(result="NOT_VERIFIED", output=str(output))
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Ordinary temporary directory containing the expanded seed")
    parser.add_argument("--output", type=Path, required=True, help="New ZIP path within --root")
    parser.add_argument("--assets-ready", action="store_true", help="Verify existing assets instead of downloading; for local reproduction QA")
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info[:3] != (3, 14, 3):
        raise RuntimeError("Run this pinned rebuild with the seed's Windows CPython 3.14.3")
    ordinary(args.root.absolute())
    root = args.root.resolve(strict=True)
    if not root.is_dir() or root == Path(root.anchor) or len(root.parts) < 3:
        raise ValueError("Use a dedicated ordinary temporary working directory")
    output = args.output.absolute()
    ordinary(output)
    if not output.resolve().is_relative_to(root):
        raise ValueError("Output must be inside the dedicated temporary workspace")
    layout = json.loads(inside(root, "remote-layout.json").read_text(encoding="utf-8"))
    bundle = layout["bundle_name"]
    if bundle != "Cidaren4B-Teacher-Windows-x64":
        raise ValueError("Unexpected bundle name")
    seen = set()
    for record in layout["entries"]:
        name = record["filename"]
        if not name.startswith(bundle + "/") or name in seen:
            raise ValueError("Invalid or duplicate layout entry")
        seen.add(name)
        inside(root, name)
    if not args.assets_ready:
        acquire_assets(root, bundle, layout["entries"])
    report(stage="verifying_all_payloads")
    for record in layout["entries"]:
        if not record["filename"].endswith("/"):
            check_file(inside(root, record["filename"]), record)
    report(payloads_verified=sum(not record["filename"].endswith("/") for record in layout["entries"]))
    rebuild(root, output, layout)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
