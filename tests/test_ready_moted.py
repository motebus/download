"""Exercise the public runtime and its two fixed APT inputs without a signing key."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_ready_moted as ready


class ReadyMoted(unittest.TestCase):
    def test_runtime(self):
        path = ready.BATCH / ready.SCRIPT
        self.assertEqual(ready.file_digest(path), ready.NEW)
        output = subprocess.check_output(["bash", path, "--help"], text=True)
        self.assertIn("moted=3.6.6-1", output)
        self.assertIn("agpc-core=0.1.0~core.20261223.1", output)
        for value in ready.ASSETS.values():
            self.assertIn(value, path.read_text())
        self.assertEqual(ready.file_digest(ready.BATCH / "SHA256SUMS"), ready.SUMS)

    def test_preserve_older_packages_and_page(self):
        def fixture(url, dest, checksum):
            self.assertEqual(ready.ASSETS[dest.name], checksum)
            self.assertTrue(url.endswith("/" + ready.TAG + "/" + dest.name))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("fixture")

        with tempfile.TemporaryDirectory() as directory, patch.object(ready, "SITE", Path(directory)), \
                patch.object(ready, "fetch", fixture), patch.object(ready, "update_index") as index:
            site = ready.SITE
            (site / ready.RECEIPT).write_text(json.dumps({"sha256": ready.OLD}))
            html = site / "index.html"
            html.write_text("Core 20261222.1 and Mesh 3.0.0-7 " + ready.OLD)
            ready.prepare()
            index.assert_called_once_with()
            self.assertIn(ready.NEW, html.read_text())
            self.assertEqual(json.loads((site / ready.RECEIPT).read_text())["packages"], ready.ASSETS)
            self.assertTrue((site / "pool/main/m/moted/moted_3.6.6-1_amd64.deb").exists())
            with self.assertRaises(ValueError):
                ready.prepare()
