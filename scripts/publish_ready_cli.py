"""One fixed Ready update with exact Pages artifact rollback."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from publish_native import (current_pages, extract_site, file_digest, gh_json, require,
                            sign_files, snapshot, verify_preservation)

ROOT = Path(__file__).resolve().parents[1]
SITE = Path("apt-site")
BASE = 51257673699
ARTIFACT = 17631481625
ZIP = "b34b4d2c810e20989f23c88325743f966e0165f8f4e715a3a441ec1adc586718"
OLD = "2374b2191016892c2e0c7eab563df092e7af763a128236ecde5d611a71fbf81e"
NEW = "262ba98dfd1e9121bc8617a26966a3de0a364a2a3bd8c227b15c12cc52ace6d1"
SCRIPT = "agpc-ready.sh"
RECEIPT = "agpc-ready.source.json"
CHANGES = {SCRIPT, RECEIPT, SCRIPT+".asc", RECEIPT+".asc", "index.html"}


def restore():
    current = current_pages()
    rollback = os.environ.get("ROLLBACK_RUN")
    if rollback:
        require(str(current["run_id"]) == rollback, "wrong deployment")
        run = gh_json("repos/motebus/download/actions/runs/"+rollback)
        require(run["path"] == ".github/workflows/ready-cli.yml" and
                run["head_sha"] == os.environ["GITHUB_SHA"], "unexpected workflow")
    else:
        require(current["run_id"] == BASE and current["artifact_id"] == ARTIFACT,
                "unexpected Pages deployment")
    archive = Path("base.zip")
    with archive.open("xb") as output:
        subprocess.run(["gh", "api", f"repos/motebus/download/actions/artifacts/{ARTIFACT}/zip"],
                       stdout=output, check=True)
    require(file_digest(archive) == ZIP, "unexpected baseline")
    extract_site(archive, SITE)
    require(file_digest(SITE / SCRIPT) == OLD, "invalid prior installer")
    require(current_pages() == current, "concurrent deployment")
    Path("base.json").write_text(json.dumps(snapshot(SITE)))


def prepare():
    runtime = ROOT / "scripts/ready-cli" / SCRIPT
    require(file_digest(runtime) == NEW, "wrong CI artifact")
    subprocess.run(["bash", "-n", runtime], check=True)
    receipt = json.loads((SITE / RECEIPT).read_text())
    require(receipt["sha256"] == OLD, "wrong receipt")
    receipt.update(sha256=NEW, producer_commit="f78772dd80fbc3949999331569053dfc731fe45f", producer_job=69507,
                   codex_cli="0.180.0")
    html = SITE / "index.html"
    text = html.read_text()
    label = "Mesh 3.0.0-7 · amd64"
    require(text.count(OLD) == text.count(label) == 1, "unexpected Ready page")
    html.write_text(text.replace(OLD, NEW).replace(label, "Mesh 3.0.0-7 · Codex CLI 0.180.0 · amd64"))
    shutil.copyfile(runtime, SITE / SCRIPT)
    (SITE / RECEIPT).write_text(json.dumps(receipt, indent=2)+"\n")


def sign():
    require(file_digest(ROOT / "medge-archive-keyring.gpg") ==
            "756fc2632c307509b8e5ece665ced7f4d1a58636ac935aefc1e017f7dcfcbfbd", "archive key")
    before = json.loads(Path("base.json").read_text())
    require(snapshot(SITE) == before, "changed baseline")
    prepare()
    sign_files(ROOT, SITE, {SCRIPT, RECEIPT})
    after = snapshot(SITE)
    verify_preservation(before, after, CHANGES)
    require(all(before[name] != after[name] for name in CHANGES), "incomplete update")


if __name__ == "__main__":
    {"restore": restore, "sign": sign}[sys.argv[1]]()
