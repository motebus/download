#!/usr/bin/env python3
"""Publish signed AGPC installer entrypoints on Pages."""
import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess

import publish_native as native

MAC_READY = "agpc-ready-mac.sh"
MAC_READY_RECORD = "agpc-ready-mac.source.json"
MAC_READY_TAG = "agpc-ready-v0.1.0-preview.4"
MAC_READY_SHA256 = "132c4e5038d3ff5256f6c4e5b368407b7f1b983af37451b8ee761adb3ded1c06"
MAC_READY_FILES = {MAC_READY, MAC_READY_RECORD}


def verify_signature(keyring, site, name):
    subprocess.run(
        ["gpgv", "--keyring", str(keyring.resolve()), str(site / (name + ".asc")), str(site / name)],
        check=True,
    )


def ready_platform_aliases(site, keyring, before):
    verify_signature(keyring, site, "agpc-mac.sh")
    checksums = (site / "agpc-native-SHA256SUMS").read_text().splitlines()
    native.require(
        f'{before["agpc.exe"]}  agpc.exe' in checksums,
        "Windows executable differs from the signed checksum",
    )
    aliases = {"agpc-ready-win.exe": "agpc.exe"}
    if MAC_READY_RECORD in before:
        verify_signature(keyring, site, MAC_READY)
        verify_signature(keyring, site, MAC_READY_RECORD)
        record = json.loads((site / MAC_READY_RECORD).read_text())
        native.require(record["asset"] == MAC_READY and record["sha256"] == before[MAC_READY],
                       "Mac Ready source record does not match the deployed script")
    else:
        aliases.update({MAC_READY: "agpc-mac.sh", MAC_READY + ".asc": "agpc-mac.sh.asc"})
    return aliases


def stage_mac_ready(root, site, revision):
    before = native.snapshot(site)
    script = root / "scripts" / MAC_READY
    native.require(script.is_file() and not script.is_symlink(), "Mac Ready script missing")
    native.require(native.file_digest(script) == MAC_READY_SHA256, "Mac Ready script digest mismatch")
    shutil.copy2(script, site / MAC_READY)
    record = {
        "schema": "agpc.mac-ready-installer/v1",
        "repository": native.REPOSITORY,
        "tag": MAC_READY_TAG,
        "source_commit": revision,
        "asset": MAC_READY,
        "sha256": MAC_READY_SHA256,
        "scope": "clean-install-preview-for-apple-silicon-macs",
        "validation": {
            "existing_m4": "Strict SSH passed over LAN and B-channel.",
            "clean_mac": "Full installation with default upstreams, restart, automatic startup "
                         "of Sphere and the proxy, and strict SSH on both routes are pending.",
        },
        "controller_tag": "agpc-native-v0.1.0-preview.21",
    }
    (site / MAC_READY_RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    native.sign_files(root, site, MAC_READY_FILES)
    native.verify_preservation(before, native.snapshot(site),
                               MAC_READY_FILES | {name + ".asc" for name in MAC_READY_FILES})


def publish_mac_ready_release(root, site, dist, revision):
    assets = sorted(MAC_READY_FILES | {name + ".asc" for name in MAC_READY_FILES})
    dist.mkdir()
    for name in assets:
        shutil.copy2(site / name, dist / name)
    (dist / "SHA256SUMS").write_text(
        "".join(f"{native.file_digest(dist / name)}  {name}\n" for name in assets),
        encoding="utf-8",
    )
    native.sign_files(root, dist, {"SHA256SUMS"})
    assets += ["SHA256SUMS", "SHA256SUMS.asc"]
    notes = (
        "Preview 4 adds LAN-first SSH routing for `ssh NAME.ultra` on Apple Silicon. "
        "It tries `NAME.local`, then selects `NAME.mote` over B-channel if LAN is unreachable. "
        "Host keys are checked strictly on both routes. On a fresh installation, "
        "`/bin/bash agpc-ready-mac.sh --install` defaults to "
        "`r1.ypcloud.com;r2.ypcloud.com;r3.ypcloud.com`. "
        "The installer uses the existing preview.21 controller and an ad hoc signed "
        "development build of the native proxy.\n\n"
        "On an existing M4, strict SSH returned the expected hostname and exited 0 on both routes. "
        "Clean Mac validation of these installer bytes is pending for the full install with default "
        "upstreams, a restart and login, automatic startup of Sphere and the B-channel proxy, "
        "and strict SSH over LAN and B-channel. Verify downloads with the signed SHA256SUMS "
        "and the MEdge archive key."
    )
    gh_release = ["gh", "release"]
    releases = native.gh_json(f"repos/{native.REPOSITORY}/releases?per_page=100")
    native.require(all(item["tag_name"] != MAC_READY_TAG for item in releases),
                   "Mac Ready release already exists")
    tag = subprocess.run(["gh", "api", f"repos/{native.REPOSITORY}/git/ref/tags/{MAC_READY_TAG}"],
                         capture_output=True, text=True)
    native.require(tag.returncode != 0 and "HTTP 404" in tag.stderr,
                   "Mac Ready tag exists or could not be checked")
    subprocess.run([*gh_release, "create", MAC_READY_TAG, "--target", revision,
                    "--title", "AGPC Ready for macOS v0.1.0 Preview 4",
                    "--notes", notes, "--draft", "--prerelease", "--latest=false",
                    *(str(dist / name) for name in assets)], check=True)
    readback = dist / "readback"
    subprocess.run([*gh_release, "download", MAC_READY_TAG, "--pattern", "*",
                    "--dir", str(readback)], check=True)
    native.require({p.name for p in readback.iterdir()} == set(assets), "Unexpected release assets")
    for name in assets:
        native.require(native.file_digest(readback / name) == native.file_digest(dist / name),
                       f"Release readback digest mismatch for {name}")
    subprocess.run([*gh_release, "edit", MAC_READY_TAG, "--draft=false", "--latest=false"], check=True)


def update_ready_index(site):
    index = site / "index.html"
    updated = index.read_bytes()
    for old, new in (
        (b"agpc.sh", b"agpc-ready.sh"),
        (b"agpc.source.json", b"agpc-ready.source.json"),
        (b"agpc-all.sh", b"agpc-full.sh"),
        (b"agpc-all.source.json", b"agpc-full.source.json"),
        (b"<td>Standard</td>", b"<td>Ready (Ubuntu)</td>"),
        (b"The same Core system and AGPC View GUI", b"Core with AGPC View GUI"),
        (b"Standard installation", b"Ready installation"),
        (b"Standard preserves", b"Ready preserves"),
        (b"<br>Standard:", b"<br>Ready:"),
        (b"agpc.exe", b"agpc-ready-win.exe"),
    ):
        updated = updated.replace(old, new)
    if b'<td>Ready (Windows)</td>' not in updated:
        rows = (
            b'<tr><td>Ready (Windows)</td><td><a href="agpc-ready-win.exe">agpc-ready-win.exe</a></td>'
            b'<td>x86-64 outbound-access preview</td></tr>\n'
            b'<tr><td>Ready (macOS)</td><td><a href="agpc-ready-mac.sh">agpc-ready-mac.sh</a></td>'
            b'<td>Apple Silicon controller preview</td></tr>\n'
        )
        updated = updated.replace(b"</table>", rows + b"</table>", 1)
    native.require(all(f'href="{name}"'.encode() in updated
                       for name in ("agpc-ready.sh", "agpc-ready-win.exe", "agpc-ready-mac.sh")),
                   "Ready platform links missing from download page")
    native.require((site / "agpc-full.sh").is_file(), "Full installer missing from download site")
    native.require(b"agpc.sh" not in updated and b"agpc.source.json" not in updated,
                   "retired Linux links remain")
    if updated != index.read_bytes():
        index.write_bytes(updated)


STANDARD = ("agpc.sh", "agpc.source.json")
READY = {name: name.replace("agpc.", "agpc-ready.", 1)
         for asset in STANDARD for name in (asset, asset + ".asc")}


def verify_ready(root, site, inventory, *, standard=False):
    """Check both original signatures and the exact reviewed Standard producer."""
    keyring = root / "medge-archive-keyring.gpg"
    record = json.loads((root / "scripts/agpc-core-profile-publication.json").read_text())
    native.require(record["schema"] == "agpc-core-profile.publication-inputs/v1"
                   and record["source_project"] == 1341 and record["source_ref"] == "main"
                   and re.fullmatch(r"[a-f0-9]{40}", record["source_commit"])
                   and re.fullmatch(r"v[0-9]+[.][0-9]+[.][0-9]+-[0-9]+", record["installer_tag"]),
                   "unexpected Standard producer")
    for asset in STANDARD:
        name = asset if standard else READY[asset]
        native.require(name in inventory and name + ".asc" in inventory,
                       "missing signed installer or receipt")
        verify_signature(keyring, site, name)
        actual = {"sha256": inventory[name], "bytes": (site / name).stat().st_size}
        native.require(record["assets"][asset] == actual,
                       "Standard asset differs from the approved producer")
    source = json.loads((site / (STANDARD[1] if standard else READY[STANDARD[1]])).read_text())
    native.require(source == {
        "schema": "agpc-installer-source/v4", "repository": native.REPOSITORY,
        "tag": record["installer_tag"], "source_commit": record["source_commit"],
        "asset": STANDARD[0], "profile": "standard",
        "sha256": record["assets"][STANDARD[0]]["sha256"],
    }, "Ready source binding mismatch")


def verify_standard_inventory(root, site, inventory, *, standard=False):
    verify_signature(root / "medge-archive-keyring.gpg", site, "agpc-native-SHA256SUMS")
    sums = (site / "agpc-native-SHA256SUMS").read_text().splitlines()
    for name in STANDARD:
        expected = inventory[name if standard else READY[name]]
        native.require([line for line in sums if line.endswith("  " + name)]
                       == [f"{expected}  {name}"], "Ready differs from signed native inventory")


def stage_ready(root, site):
    """The restored site must already contain the approved Ready quartet."""
    before = native.snapshot(site)
    verify_ready(root, site, before)
    verify_standard_inventory(root, site, before)
    aliases = ready_platform_aliases(site, root / "medge-archive-keyring.gpg", before)
    native.require(all(before.get(alias) == before[original] for alias, original in aliases.items()),
                   "platform aliases must already match the signed site")
    # Never remove a different, partially staged or unrecognised installer.
    if not before.keys().isdisjoint(READY):
        verify_ready(root, site, before, standard=True)
    update_ready_index(site)
    for name in READY:
        (site / name).unlink(missing_ok=True)
    after = native.snapshot(site)
    native.verify_preservation(before, after, set(READY) | {"index.html"})
    native.require(not set(READY).intersection(after), "retired files remain")


def prepare_ready(root, signed, site, dist):
    """Offline export from a private signed site. Neither output may exist."""
    paths = (signed.resolve(), site.resolve(), dist.resolve())
    native.require(len(set(paths)) == 3 and not any(a in b.parents for a in paths for b in paths)
                   and not site.exists() and not dist.exists(), "use disjoint new output directories")
    native.require(signed.is_dir() and not signed.is_symlink(), "expected signed site directory")
    inventory = native.snapshot(signed)
    verify_ready(root, signed, inventory, standard=True)
    shutil.copytree(signed, site, symlinks=True)
    native.require(native.snapshot(site) == inventory, "staged site changed while copying")
    for original, name in READY.items():
        native.require(not (site / name).is_dir(), "unexpected directory at Ready path")
        shutil.copy2(site / original, site / name)
    stage_ready(root, site)
    native.verify_preservation(inventory, native.snapshot(site), set(READY) | set(READY.values()) | {"index.html"})
    dist.mkdir()
    for name in READY.values():
        shutil.copy2(site / name, dist / name)
    expected = {name: inventory[original] for original, name in READY.items()}
    native.require(native.snapshot(dist) == expected, "Ready release export differs")
    verify_ready(root, dist, expected)


def stage_alias(root, site, entrypoint):
    if entrypoint == "ready":
        return stage_ready(root, site)
    native.require(entrypoint == "full", "unknown entrypoint")
    stem, profile = "agpc-all", "full"
    installer = stem + ".sh"
    receipt = stem + ".source.json"
    aliases = {
        f"agpc-{entrypoint}{suffix}": stem + suffix
        for suffix in (".sh", ".sh.asc", ".source.json", ".source.json.asc")
    }
    before = native.snapshot(site)
    keyring = root / "medge-archive-keyring.gpg"
    for name in (installer, receipt):
        verify_signature(keyring, site, name)

    source = json.loads((site / receipt).read_text())
    native.require(
        source["repository"] == native.REPOSITORY
        and source["profile"] == profile
        and source["asset"] == installer
        and source["sha256"] == before[installer],
        "the signed source record must describe the selected deployed installer",
    )

    for alias, canonical in aliases.items():
        shutil.copy2(site / canonical, site / alias)
    changed = set(aliases)
    after = native.snapshot(site)
    native.verify_preservation(before, after, changed)
    native.require(
        all(after[alias] == before[canonical] for alias, canonical in aliases.items()),
        "installer alias differs from the signed original",
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("site", type=Path)
    parser.add_argument("--entrypoint", choices=("full", "ready", "mac-ready"), default="full")
    parser.add_argument("--release-dist", type=Path)
    parser.add_argument("--signed-standard", type=Path,
                        help="offline Ready export from a freshly signed private site")
    args = parser.parse_args()
    if args.signed_standard is not None:
        if args.entrypoint != "ready" or args.release_dist is None:
            parser.error("--signed-standard requires --entrypoint ready and --release-dist")
        return prepare_ready(args.root, args.signed_standard, args.site, args.release_dist)
    if (args.entrypoint == "mac-ready") != (args.release_dist is not None):
        parser.error("--release-dist requires mac-ready or offline Ready export")
    base = native.restore_current(args.site)
    if args.entrypoint == "mac-ready":
        revision = os.environ["GITHUB_SHA"]
        stage_mac_ready(args.root, args.site, revision)
    else:
        stage_alias(args.root, args.site, args.entrypoint)
    native.require(native.current_pages() == base, "Pages deployment changed before promotion")
    if args.entrypoint == "mac-ready":
        publish_mac_ready_release(args.root, args.site, args.release_dist, revision)


if __name__ == "__main__":
    main()
