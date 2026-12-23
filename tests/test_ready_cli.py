import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_ready_cli as ready


class ReadyCLI(unittest.TestCase):
    def test_overlay(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(ready, "SITE", Path(directory)):
            html = ready.SITE / "index.html"
            receipt = ready.SITE / ready.RECEIPT
            receipt.write_text(json.dumps({"sha256": ready.OLD, "packages": {"core": "unchanged"}}))
            html.write_text("Mesh 3.0.0-7 · amd64 " + ready.OLD)
            ready.prepare()
            self.assertEqual(ready.file_digest(ready.SITE / ready.SCRIPT), ready.NEW)
            self.assertIn(ready.NEW, html.read_text())
            self.assertEqual(json.loads(receipt.read_text())["packages"], {"core": "unchanged"})
            with self.assertRaises(ValueError):
                ready.prepare()
