#!/usr/bin/env python3
"""Publish pinned native entrypoints while preserving the existing APT site."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile

REPOSITORY = "motebus/download"
LIMIT = 64 * 1024 * 1024
SITE_LIMIT = 1000000000
NATIVE_FILES = {"agpc", "agpc.sh", "agpc-apps.sh", "agpc.exe", "agpc-arm64.exe", "agpc.source.json", "agpc-native-SHA256SUMS"}
RETIRED_PROFILE_FILES = {
    "agent-sphere-apps.sh", "agent-sphere-apps.sh.asc",
    "agent-sphere-apps.source.json", "agent-sphere-apps.source.json.asc",
}
CHANGED_PATHS = NATIVE_FILES | {name + ".asc" for name in NATIVE_FILES} | RETIRED_PROFILE_FILES | {"index.html"}
LINUX_BACKEND = {"agpc_linux.py", "codex_health.py", "native_rpc.py", "mcp_catalog.py", "native_install.py", "native_apps.py", "desktop_preferences.py", "rdp_client.py", "browser_cli.py", "browser_install.py", "browser/browser.cjs", "browser/package.json", "browser/package-lock.json"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def gh_json(path):
    return json.loads(subprocess.run(["gh", "api", path], capture_output=True, check=True).stdout)


def snapshot(site):
    result = {}
    for path in site.rglob("*"):
        require(not path.is_symlink(), "site symlinks are forbidden")
        if path.is_file():
            result[path.relative_to(site).as_posix()] = file_digest(path)
    return result


def verify_preservation(before, after, allowed=CHANGED_PATHS):
    require({k: v for k, v in before.items() if k not in allowed}
            == {k: v for k, v in after.items() if k not in allowed},
            "publication changed an unrelated site file")


def current_pages():
    deployments = gh_json(f"repos/{REPOSITORY}/deployments?environment=github-pages&per_page=10")
    for deployment in deployments:
        statuses = gh_json(deployment["statuses_url"])
        if not statuses or statuses[0]["state"] != "success":
            continue
        match = re.fullmatch(r"https://github.com/motebus/download/actions/runs/(\d+)/job/\d+", statuses[0]["target_url"])
        require(match is not None, "current Pages deployment has no approved Actions run")
        run_id = int(match[1])
        run = gh_json(f"repos/{REPOSITORY}/actions/runs/{run_id}")
        require(run["conclusion"] == "success" and run["head_branch"] == "main", "Pages base must come from successful main CI")
        artifacts = gh_json(f"repos/{REPOSITORY}/actions/runs/{run_id}/artifacts")["artifacts"]
        matches = [a for a in artifacts if a["name"] == "github-pages" and not a["expired"]]
        require(len(matches) == 1, "current Pages artifact missing or expired; republish the approved site first")
        artifact = matches[0]
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", artifact.get("digest", "")) is not None, "Pages artifact digest unavailable")
        require(0 < artifact["size_in_bytes"] < SITE_LIMIT, "Pages artifact size invalid")
        return {"deployment_id": deployment["id"], "run_id": run_id,
                "artifact_id": artifact["id"], "artifact_sha256": artifact["digest"][7:]}
    raise ValueError("no current successful Pages deployment")


def extract_site(archive_path, destination):
    require(not destination.exists(), "Pages restore destination must not exist")
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        require(len(entries) == 1 and entries[0].filename == "artifact.tar"
                and entries[0].file_size < SITE_LIMIT, "unexpected Pages artifact archive")
        with archive.open(entries[0]) as stream, tarfile.open(fileobj=stream, mode="r|*") as tar:
            destination.mkdir(parents=True)
            seen = set()
            size = 0
            for member in tar:
                path = PurePosixPath(member.name)
                require(not path.is_absolute() and ".." not in path.parts, "unsafe Pages path")
                require(member.isdir() or member.isfile(), "Pages links and special files are forbidden")
                if member.isdir():
                    continue
                name = path.as_posix()
                require(name not in seen, "duplicate Pages file")
                seen.add(name)
                size += member.size
                require(size < SITE_LIMIT, "expanded Pages artifact exceeds limit")
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)


def restore_current(site):
    record = current_pages()
    with tempfile.TemporaryDirectory(prefix="agpc-pages-base-") as folder:
        archive = Path(folder) / "site.zip"
        with archive.open("wb") as output:
            subprocess.run(["gh", "api", f"repos/{REPOSITORY}/actions/artifacts/{record['artifact_id']}/zip"], stdout=output, check=True)
        require(file_digest(archive) == record["artifact_sha256"], "Pages base archive digest mismatch")
        extract_site(archive, site)
    require(current_pages() == record, "Pages deployment changed during restore")
    return record


def fetch_release(tag, name, expected_hash):
    require(re.fullmatch(r"(?:agpc-native-v\d+\.\d+\.\d+-preview\.\d+|agpc-windows-v\d+\.\d+\.\d+-host-access-preview\.\d+)", tag) is not None, "exact preview tag required")
    require(re.fullmatch(r"[A-Za-z0-9_.-]+", name) is not None, "invalid release asset")
    url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{name}"
    with urllib.request.urlopen(url, timeout=120) as response:
        require(response.url.startswith("https://"), "release download must use HTTPS")
        data = response.read(LIMIT + 1)
    require(len(data) <= LIMIT and digest(data) == expected_hash, "native release asset digest mismatch")
    return data


def linux_sources(data, hashes):
    expected = {"agpc-linux/README.txt"} | {"agpc-linux/" + name for name in hashes}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        entries = archive.getmembers()
        require(len(entries) == len(expected) and {m.name for m in entries} == expected, "Linux asset inventory mismatch")
        require(all(m.isfile() for m in entries) and sum(m.size for m in entries) < LIMIT, "unsafe Linux asset")
        files = {m.name.removeprefix("agpc-linux/"): archive.extractfile(m).read() for m in entries}
    for name, expected_hash in hashes.items():
        require(digest(files[name]) == expected_hash, "Linux runtime payload changed")
    return {name.removeprefix("src/"): data for name, data in files.items() if name.startswith("src/")}


def standalone_linux(files, entrypoint="agpc.sh"):
    require(entrypoint in ("agpc.sh", "agpc-apps.sh"), "unapproved Linux entrypoint")
    module = "agpc_linux.py" if entrypoint == "agpc.sh" else "native_apps.py"
    require(set(files) == LINUX_BACKEND, "unexpected Linux backend modules")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(files.items()):
            item = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            item.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(item, data)
    payload = output.getvalue()
    # A heredoc works both as a downloaded script and with bash reading a pipe.
    # The allowlisted runtime files are extracted verbatim into a private
    # temporary directory; normal return, errors and SystemExit all clean it up.
    return f'''#!/usr/bin/env bash
set -euo pipefail
# AGPC Native. No arguments select Ubuntu x86-64 installation.
# Requires native Linux, Bash and Python 3.10+; use explicit status for diagnostics.
exec python3 - "$@" <<'PY_AGPC_NATIVE'
import base64, hashlib, io, pathlib, runpy, sys, tempfile, zipfile
if sys.version_info < (3, 10):
    raise SystemExit("AGPC Native requires Python 3.10 or newer")
payload = base64.b64decode({base64.b64encode(payload).decode()!r}, validate=True)
if hashlib.sha256(payload).hexdigest() != {digest(payload)!r}:
    raise SystemExit("AGPC Native embedded payload checksum mismatch")
with tempfile.TemporaryDirectory(prefix="agpc-native-") as directory:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        if len(archive.namelist()) != {len(files)} or set(archive.namelist()) != set({sorted(files)!r}):
            raise SystemExit("AGPC Native embedded file inventory mismatch")
        for name in archive.namelist():
            pathlib.Path(directory, name).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(directory, name).write_bytes(archive.read(name))
    sys.dont_write_bytecode = True
    sys.path.insert(0, directory)
    sys.argv[0] = {entrypoint!r}
    runpy.run_path(str(pathlib.Path(directory, {module!r})), run_name="__main__")
PY_AGPC_NATIVE
'''.encode()


def windows_executable(data, expected_hash, machine):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        require(len(entries) == 2 and {m.filename for m in entries} == {"agpc.exe", "README.txt"}, "Windows asset inventory mismatch")
        require(all(not stat.S_ISLNK(m.external_attr >> 16) for m in entries)
                and sum(m.file_size for m in entries) < LIMIT, "unsafe Windows archive")
        executable = archive.read("agpc.exe")
    return validate_windows_executable(executable, expected_hash, machine)


def validate_windows_executable(executable, expected_hash, machine):
    require(digest(executable) == expected_hash and executable[:2] == b"MZ" and len(executable) > 96, "Windows executable digest/header mismatch")
    offset = struct.unpack_from("<I", executable, 60)[0]
    require(offset < len(executable) - 96 and executable[offset:offset + 4] == b"PE\0\0"
            and struct.unpack_from("<H", executable, offset + 4)[0] == machine,
            "Windows executable CPU mismatch")
    return executable


def macos_executable(data, expected_hash):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        entries = archive.getmembers()
        require(len(entries) == 2 and {m.name for m in entries} == {"agpc", "README.txt"}, "macOS asset inventory mismatch")
        require(all(m.isfile() for m in entries) and sum(m.size for m in entries) < LIMIT, "unsafe macOS archive")
        require(archive.getmember("agpc").mode == 0o755, "macOS executable mode mismatch")
        executable = archive.extractfile("agpc").read()
    require(digest(executable) == expected_hash, "macOS executable digest mismatch")
    require(len(executable) >= 32 and executable[:4] == b"\xcf\xfa\xed\xfe", "Mach-O 64-bit executable required")
    cpu, subtype, kind, commands, command_bytes = struct.unpack_from("<IIIII", executable, 4)
    require(cpu == 0x0100000C and kind == 2, "native ARM64 Mach-O executable required")
    require(commands > 0 and commands * 8 <= command_bytes <= len(executable) - 32, "invalid Mach-O load commands")
    return executable


def windows_host_preview(pin):
    require(set(pin) == {"tag", "manifest_sha256", "sha256", "bytes"}, "invalid Windows preview pin")
    require(re.fullmatch(r"agpc-windows-v\d+\.\d+\.\d+-host-access-preview\.\d+", pin["tag"]) is not None, "invalid Windows host tag")
    manifest = json.loads(fetch_release(pin["tag"], "MANIFEST.json", pin["manifest_sha256"]))
    standard_manifest = (manifest.get("schema") == "agpc.windows-public-preview/v1"
                         and manifest.get("platform") == "windows"
                         and manifest.get("architecture") == "x86_64"
                         and manifest.get("artifact") == {"name": "agpc.exe", "bytes": pin["bytes"],
                                                          "sha256": pin["sha256"]})
    local_build_manifest = (manifest.get("schema") == "agpc.windows-local-release/v1"
                            and manifest.get("file") == "agpc.exe"
                            and manifest.get("architecture") == "x86_64"
                            and manifest.get("bytes") == pin["bytes"]
                            and manifest.get("sha256") == pin["sha256"]
                            and manifest.get("build_origin") == "user-authorized-local-build"
                            and manifest.get("ci_artifact") is False
                            and re.fullmatch(r"[0-9a-f]{40}", manifest.get("source_commit", "")) is not None
                            and manifest.get("authenticode_signed") is False
                            and manifest.get("full_runtime_ready") is False
                            and manifest.get("embedded_components") == ["sphered", "mote-proxy", "mote-mcp-ultra"]
                            and manifest.get("cdp") == {"scope": "local-only", "local_alias": "local.mote",
                                                        "remote_support": "retired"})
    require(pin["tag"] == "agpc-windows-v" + manifest.get("version", "")
            and (standard_manifest or local_build_manifest), "Windows host manifest mismatch")
    executable = fetch_release(pin["tag"], "agpc.exe", pin["sha256"])
    require(len(executable) == pin["bytes"], "Windows host size mismatch")
    return validate_windows_executable(executable, pin["sha256"], 0x8664), manifest


def assemble_private(root):
    """Original manifest names for signing and isolated native acceptance only."""
    pins = json.loads((root / "scripts/native-pages.json").read_text())
    require(pins["schema"] == "agpc.native-pages-inputs/v1" and pins["repository"] == REPOSITORY, "unapproved native Pages source")
    manifest_bytes = fetch_release(pins["tag"], "MANIFEST.json", pins["manifest_sha256"])
    manifest = json.loads(manifest_bytes)
    require(manifest["tag"] == pins["tag"] and manifest["prerelease"] is True
            and manifest["assets"] == pins["assets"] and manifest["payload_sha256"] == pins["payload_sha256"], "native release provenance mismatch")
    version = manifest["version"]
    archives = {name: fetch_release(pins["tag"], name, item["sha256"]) for name, item in pins["assets"].items()}
    linux = linux_sources(archives[f"agpc-linux-{version}.tar.gz"], pins["payload_sha256"]["linux"])
    files = {name: standalone_linux(linux, name) for name in ("agpc.sh", "agpc-apps.sh")}
    for cpu, machine, name in [("x86_64", 0x8664, "agpc.exe"), ("arm64", 0xAA64, "agpc-arm64.exe")]:
        files[name] = windows_executable(archives[f"agpc-win-{cpu}-{version}.zip"], pins["payload_sha256"]["windows"][cpu], machine)
    files["agpc"] = macos_executable(archives[f"agpc-mac-arm64-{version}.tar.gz"], pins["payload_sha256"]["macos"]["arm64"])
    windows_host = None
    if "windows_x86_64" in pins:
        files["agpc.exe"], windows_host = windows_host_preview(pins["windows_x86_64"])
    record = {"schema": "agpc.native-pages/v1", "version": version,
              "release": f"https://github.com/{REPOSITORY}/releases/tag/{pins['tag']}",
              "manifest_sha256": pins["manifest_sha256"], "windows_authenticode_signed": False,
              "macos_developer_id_signed": False, "macos_notarized": False, "macos_runtime_ready": False,
              "linux_backend_sha256": pins["payload_sha256"]["linux"],
              "files": {name: {"sha256": digest(data), "bytes": len(data), "cpu": "arm64,x86_64" if name == "agpc.sh" else "arm64" if name in ("agpc", "agpc-arm64.exe") else "x86_64"} for name, data in files.items()}}
    if windows_host is not None:
        record["windows_x86_64"] = {"release": f"https://github.com/{REPOSITORY}/releases/tag/{pins['windows_x86_64']['tag']}",
                                    "manifest_sha256": pins["windows_x86_64"]["manifest_sha256"], "manifest": windows_host}
    files["agpc.source.json"] = (json.dumps(record, indent=2) + "\n").encode()
    files["agpc-native-SHA256SUMS"] = "".join(f"{digest(data)}  {name}\n" for name, data in sorted(files.items())).encode()
    return pins, record, files


def sign_files(root, site, names=NATIVE_FILES):
    passphrase = os.environ.get("MEDGE_APT_SIGNING_PASSPHRASE")
    require(bool(passphrase), "archive signing passphrase unavailable")
    fingerprint = (root / "medge-archive-keyring.fingerprint").read_text().strip()
    # The tracked fingerprint includes the same whitespace accepted by GPG.
    fingerprint = "".join(fingerprint.split())
    require(re.fullmatch(r"[A-F0-9]{40}", fingerprint) is not None, "invalid archive key fingerprint")
    for name in sorted(names):
        subprocess.run(["gpg", "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase-fd", "0",
                        "--local-user", fingerprint, "--digest-algo", "SHA256", "--armor", "--detach-sign",
                        "--output", str(site / (name + ".asc")), str(site / name)], input=passphrase + "\n", text=True, check=True)
        subprocess.run(["gpgv", "--keyring", str((root / "medge-archive-keyring.gpg").resolve()),
                        str(site / (name + ".asc")), str(site / name)], check=True)


def _stage_signed(root, site, evidence_path=None, *, profile_site=None):
    """Build private signing inputs. Resolve cohort checks against the actual APT site."""
    before = snapshot(site)
    pins, record, files = assemble_private(root)
    import agpc_profiles
    names = NATIVE_FILES
    changed = CHANGED_PATHS - RETIRED_PROFILE_FILES
    if agpc_profiles.enabled(root):
        profiles, profile_files = agpc_profiles.activated_files(root, profile_site or site)
        files.update(profile_files)
        record = {**record, "schema": "agpc.native-pages/v2", "linux_profiles": profiles}
        record["legacy_preview_backend_sha256"] = record.pop("linux_backend_sha256")
        record["files"] = {name: {"sha256": digest(data), "bytes": len(data)}
                           for name, data in files.items() if name != "agpc-native-SHA256SUMS"}
        files["agpc-native.source.json"] = (json.dumps(record, indent=2) + "\n").encode()
        files["agpc-native-SHA256SUMS"] = "".join(
            f"{digest(data)}  {name}\n" for name, data in sorted(files.items())
            if name != "agpc-native-SHA256SUMS").encode()
        names = set(files)
        changed = names | {name + ".asc" for name in names} | RETIRED_PROFILE_FILES | {"index.html"}
    else:
        require(before.get("agent-sphere-apps.sh") == pins["debian_installer_sha256"], "existing Debian installer differs from reviewed baseline")
    retired = (set(RETIRED_PROFILE_FILES) - (set(files) | {name + ".asc" for name in files})
               if agpc_profiles.enabled(root) else set())
    if agpc_profiles.enabled(root):
        # Only the obsolete current alias is removed. Versioned assets and pool files stay immutable.
        inactive = (agpc_profiles.CORE_PROFILE_FILES | agpc_profiles.MESH_PROFILE_FILES) - set(files)
        retired |= inactive | {name + ".asc" for name in inactive}
        changed |= retired
    for name in retired:
        (site / name).unlink(missing_ok=True)
    for name, data in files.items():
        (site / name).write_bytes(data)
        (site / name).chmod(0o755 if name == "agpc" or name.endswith((".sh", ".exe")) else 0o644)
    (site / "index.html").write_bytes(agpc_profiles.index_html(root))
    if names == NATIVE_FILES:
        sign_files(root, site)
    else:
        sign_files(root, site, names)
    after = snapshot(site)
    verify_preservation(before, after, changed)
    if evidence_path is not None:
        write_evidence(evidence_path, None, record, before, after, changed)
    return record, retired


def write_evidence(evidence_path, base, record, before, after, changed):
    result = {"schema": "agpc.native-pages-evidence/v1", "base": base,
              "native": record, "changed_paths": sorted(k for k in after if before.get(k) != after[k]),
              "retired_paths": sorted(before.keys() - after.keys()),
              "preserved_files": len(set(before) - changed),
              "preserved_inventory_sha256": digest(json.dumps({k: v for k, v in before.items() if k not in changed}, sort_keys=True).encode()),
              "published_sha256": {name: after[name] for name in sorted(changed) if name in after}}
    evidence_path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"native": record["version"], "preserved_files": result["preserved_files"], "changed_paths": result["changed_paths"]}, indent=2))


def overlay(root, site, evidence_path, base=None):
    """Project the signed Standard pair to Ready before returning a Pages tree."""
    from publish_agpc_full import READY, verify_ready, verify_standard_inventory
    # Do not stage a legacy preview over an approved Ready installation.
    source = json.loads((root / "agpc.source.json").read_text())
    require(source.get("schema") == "agpc-installer-source/v4",
            "a reviewed Standard producer is required for Ready publication")
    before = snapshot(site)
    with tempfile.TemporaryDirectory(prefix="native-signed-") as tmp:
        private = Path(tmp) / "signed"
        private.mkdir()
        record, retired = _stage_signed(root, private, profile_site=site)
        signed = snapshot(private)
        verify_ready(root, private, signed, standard=True)
        verify_standard_inventory(root, private, signed, standard=True)
        require(signed.keys().isdisjoint(READY.values()), "conflicting Ready producer")
        html = (private / "index.html").read_bytes()
        require(b"agpc-ready.sh" in html and b"agpc.sh" not in html
                and b"agpc.source.json" not in html, "unexpected Linux entrypoint")
        published = {READY.get(name, name): sha for name, sha in signed.items()}
        for name in signed:
            shutil.copy2(private / name, site / READY.get(name, name))
        retired = retired | set(READY)
        for name in retired:
            (site / name).unlink(missing_ok=True)
    after = snapshot(site)
    require(after.keys().isdisjoint(retired)
            and all(after.get(name) == sha for name, sha in published.items()),
            "Ready projection differs from signed inputs")
    changed = set(published) | retired
    verify_preservation(before, after, changed)
    write_evidence(evidence_path, base, record, before, after, changed)


def inventory_file(site, name):
    """Resolve the two Standard keys in the immutable signed inventory."""
    path = site / name
    if name in ("agpc.sh", "agpc.source.json") and not path.exists() and not path.is_symlink():
        return site / name.replace("agpc.", "agpc-ready.", 1)
    return path


def overlay_windows(root, site, evidence_path, base=None):
    """Advance only the pinned Windows host preview on an existing signed site."""
    before = snapshot(site)
    key = str((root / "medge-archive-keyring.gpg").resolve())
    for name in ("agpc-native.source.json", "agpc-native-SHA256SUMS", "agpc.exe",
                 "agent-computer-apt-overlay.json"):
        subprocess.run(["gpgv", "--keyring", key, str(site / (name + ".asc")),
                        str(site / name)], check=True)
    record = json.loads((site / "agpc-native.source.json").read_text())
    require(record.get("schema") == "agpc.native-pages/v2"
            and isinstance(record.get("files"), dict)
            and isinstance(record.get("linux_profiles"), dict),
            "existing signed native profile metadata required")
    cohort = json.loads((site / "agent-computer-apt-overlay.json").read_text())
    require(record["linux_profiles"].get("aggregate_tag") == cohort.get("release", {}).get("tag"),
            "existing native profile cohort differs from signed site")
    for name, item in record["files"].items():
        path = inventory_file(site, name)
        require(re.fullmatch(r"[A-Za-z0-9_.-]+", name) is not None
                and path.is_file() and not path.is_symlink()
                and path.stat().st_size == item["bytes"]
                and file_digest(path) == item["sha256"],
                "existing native file differs from signed metadata")
    prior_sums = {name: item["sha256"] for name, item in record["files"].items()}
    prior_sums["agpc-native.source.json"] = file_digest(site / "agpc-native.source.json")
    expected_sums = "".join(f"{sha}  {name}\n"
                            for name, sha in sorted(prior_sums.items())).encode()
    require((site / "agpc-native-SHA256SUMS").read_bytes() == expected_sums,
            "existing native checksum inventory differs from signed metadata")
    pin = json.loads((root / "scripts/native-pages.json").read_text())["windows_x86_64"]
    executable, manifest = windows_host_preview(pin)
    record["files"]["agpc.exe"] = {"sha256": digest(executable), "bytes": len(executable)}
    record["windows_x86_64"] = {
        "release": f"https://github.com/{REPOSITORY}/releases/tag/{pin['tag']}",
        "manifest_sha256": pin["manifest_sha256"], "manifest": manifest}
    changed_names = {"agpc.exe", "agpc-native.source.json", "agpc-native-SHA256SUMS"}
    (site / "agpc.exe").write_bytes(executable)
    (site / "agpc.exe").chmod(0o755)
    (site / "agpc-native.source.json").write_text(json.dumps(record, indent=2) + "\n")
    updated_sums = {name: item["sha256"] for name, item in record["files"].items()}
    updated_sums["agpc-native.source.json"] = file_digest(site / "agpc-native.source.json")
    (site / "agpc-native-SHA256SUMS").write_bytes(
        "".join(f"{sha}  {name}\n" for name, sha in sorted(updated_sums.items())).encode())
    sign_files(root, site, changed_names)
    after = snapshot(site)
    allowed = changed_names | {name + ".asc" for name in changed_names}
    verify_preservation(before, after, allowed)
    evidence_path.write_text(json.dumps({
        "schema": "agpc.windows-pages-evidence/v1", "base": base,
        "release": pin["tag"], "published_sha256": after["agpc.exe"],
        "changed_paths": sorted(name for name in allowed if before.get(name) != after.get(name)),
        "preserved_files": len(set(before) - allowed)}, indent=2) + "\n")


def overlay_mac_installer(root, site, evidence_path, base=None):
    """Update the installer files on the deployed site and preserve its controller."""
    from publish_apt import MAC_INSTALLER_FILES, archive_fingerprint, validate_mac_installer

    before = snapshot(site)
    record = validate_mac_installer(root)
    require(record["signing_key_fingerprint"] == archive_fingerprint(root)
            and record["keyring_sha256"] == file_digest(root / "medge-archive-keyring.gpg"),
            "Mac installer archive key mismatch")
    require(before.get("agpc") == record["controller_sha256"],
            "deployed Mac controller differs from the installer preview")
    tag = record["release"].rsplit("/", 1)[1]
    manifest = json.loads(fetch_release(tag, "MANIFEST.json", record["manifest_sha256"]))
    source = manifest["sources"]["macos"]
    require(manifest["tag"] == tag and manifest["prerelease"] is True
            and all(source.get(key) == value for key, value in record["source"].items())
            and manifest["payload_sha256"]["macos"]["arm64"] == record["controller_sha256"]
            and manifest["assets"][record["archive"]["name"]]["sha256"] == record["archive"]["sha256"],
            "Mac installer source record differs from the release manifest")
    names = set(MAC_INSTALLER_FILES)
    for name in names:
        path = site / name
        path.write_bytes((root / name).read_bytes())
        path.chmod(0o755 if name == "agpc-mac.sh" else 0o644)
    sign_files(root, site, names)
    after = snapshot(site)
    allowed = names | {name + ".asc" for name in names}
    verify_preservation(before, after, allowed)
    evidence_path.write_text(json.dumps({
        "schema": "agpc.mac-installer-pages-evidence/v1", "base": base,
        "release": record["release"], "controller_sha256": after["agpc"],
        "published_sha256": {name: after[name] for name in sorted(allowed)},
        "changed_paths": sorted(name for name in allowed if before.get(name) != after[name]),
    }, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["restore-and-overlay", "overlay",
                                            "restore-and-overlay-windows", "overlay-windows",
                                            "restore-and-overlay-mac-installer", "overlay-mac-installer"])
    parser.add_argument("root", type=Path)
    parser.add_argument("site", type=Path)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    base = restore_current(args.site) if args.command.startswith("restore-and-") else None
    if args.command.endswith("-mac-installer"):
        overlay_mac_installer(args.root, args.site, args.evidence, base)
    elif args.command.endswith("-windows"):
        overlay_windows(args.root, args.site, args.evidence, base)
    else:
        overlay(args.root, args.site, args.evidence, base)
    if base:
        require(current_pages() == base, "Pages deployment changed before promotion")


if __name__ == "__main__":
    main()
