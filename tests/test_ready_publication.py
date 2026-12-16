"""Tests for Linux Ready publication. No service, signing key or deployment."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_agpc_full as pub
import publish_native as native


class ReadyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = root = Path(folder.name)
        self.input = src = root / "signed"
        self.site = root / "out"
        self.dist = root / "assets"
        src.mkdir()
        (root / "scripts").mkdir()
        self.pin = root / "scripts/agpc-core-profile-publication.json"
        data = b"#!/bin/sh\nexit 0\n"
        self.source = dict(schema="agpc-installer-source/v4", repository="motebus/download",
                           tag="v0.3.0-97", source_commit="a" * 40, asset="agpc.sh",
                           profile="standard", sha256=native.digest(data))
        (src / "agpc.sh").write_bytes(data)
        self.repin()
        for key in ("agpc.exe", "agpc-ready-win.exe", "agpc-mac.sh", "agpc-ready-mac.sh",
                    "agpc-full.sh", "agpc-all.sh", "agpc-mesh.sh", "other"):
            (src / key).write_bytes(b"preserved")
        (src / "agpc-native-SHA256SUMS").write_text("".join(
            native.file_digest(src / name) + "  " + name + "\n"
            for name in (*pub.STANDARD, "agpc.exe")))
        for name in (*pub.STANDARD, "agpc-native-SHA256SUMS", "agpc-mac.sh", "agpc-ready-mac.sh"):
            (src / (name + ".asc")).write_bytes(b"fixture")
        (src / "index.html").write_text('<table><a href="agpc.sh">agpc.sh</a></table>')
        verifier = patch.object(pub, "verify_signature")
        self.verify = verifier.start()
        self.addCleanup(verifier.stop)

    def repin(self):
        (self.input / "agpc.source.json").write_text(json.dumps(self.source))
        assets = {n: dict(bytes=(self.input / n).stat().st_size,
                          sha256=native.file_digest(self.input / n)) for n in pub.STANDARD}
        self.pin.write_text(json.dumps(dict(
            schema="agpc-core-profile.publication-inputs/v1", source_project=1341, source_ref="main",
            source_commit="a" * 40, installer_tag="v0.3.0-97", assets=assets)))

    def export(self):
        pub.prepare_ready(self.root, self.input, self.site, self.dist)

    def test_offline_cli_and_repeat_without_legacy(self):
        before = native.snapshot(self.input)
        args = ["publish_agpc_full.py", str(self.root), str(self.site), "--entrypoint", "ready",
                "--signed-standard", str(self.input), "--release-dist", str(self.dist)]
        with patch.object(sys, "argv", args), patch.object(native, "restore_current",
                                                           side_effect=AssertionError):
            pub.main()
        self.assertEqual(before, native.snapshot(self.input))
        out = native.snapshot(self.site)
        self.assertFalse(set(pub.READY).intersection(out))
        self.assertEqual(native.snapshot(self.dist), {v: before[k] for k, v in pub.READY.items()})
        self.assertTrue(all(out[v] == before[k] for k, v in pub.READY.items()))
        self.assertIn("agpc-ready.sh", (self.site / "index.html").read_text())
        for n in before.keys() - pub.READY.keys() - {"index.html"}:
            self.assertEqual(out[n], before[n])
        self.verify.reset_mock()
        pub.stage_alias(self.root, self.site, "ready")
        self.assertEqual(out, native.snapshot(self.site))
        calls = {c.args[2] for c in self.verify.call_args_list}
        self.assertTrue({"agpc-ready.sh", "agpc-ready.source.json"} <= calls)
        self.assertTrue(set(pub.STANDARD).isdisjoint(calls))
        for name in pub.STANDARD:
            self.assertEqual(native.file_digest(native.inventory_file(self.site, name)), before[name])

    def test_mismatched_source_even_if_digest_rebound(self):
        for k, v in (("profile", "full"), ("source_commit", "b"*40), ("repository", "other/repo"),
                     ("tag", "v0.3.0-98"), ("asset", "other.sh"), ("sha256", "0"*64)):
            with self.subTest(k=k):
                prev = self.source[k]
                self.source[k] = v
                self.repin()
                with self.assertRaisesRegex(ValueError, "source binding"):
                    self.export()
                self.source[k] = prev
                self.assertFalse(self.site.exists())

    def test_invalid_signature(self):
        self.verify.side_effect = subprocess.CalledProcessError(1, "gpgv")
        with self.assertRaises(subprocess.CalledProcessError):
            self.export()
        self.assertFalse(self.dist.exists())

    def test_missing_signature(self):
        (self.input / "agpc.source.json.asc").unlink()
        with self.assertRaisesRegex(ValueError, "missing signed"):
            self.export()

    def test_drift(self):
        (self.input / "agpc.sh").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.export()

    def test_symlink(self):
        (self.input / "agpc-ready.sh").symlink_to("agpc.sh")
        with self.assertRaisesRegex(ValueError, "symlinks"):
            self.export()

    def test_reject_mixed_publication(self):
        self.export()
        (self.site / "agpc.sh").write_bytes(b"foreign")
        before = native.snapshot(self.site)
        with self.assertRaises(ValueError):
            pub.stage_alias(self.root, self.site, "ready")
        self.assertEqual(before, native.snapshot(self.site))

    def test_mixed_platform(self):
        (self.input / "agpc-ready-win.exe").write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "platform aliases"):
            self.export()
        self.assertFalse(self.dist.exists())

    def test_no_overwrite(self):
        self.dist.mkdir()
        with self.assertRaisesRegex(ValueError, "disjoint"):
            self.export()

    def test_no_nested_output(self):
        with self.assertRaisesRegex(ValueError, "disjoint"):
            pub.prepare_ready(self.root, self.input, self.input / "out", self.dist)

    def test_inventory_mismatch(self):
        (self.input / "agpc-native-SHA256SUMS").write_text(
            native.file_digest(self.input / "agpc.exe") + "  agpc.exe\n")
        with self.assertRaisesRegex(ValueError, "native inventory"):
            self.export()
        self.assertFalse(self.dist.exists())

    def test_no_fallback_to_old_site(self):
        before = native.snapshot(self.input)
        with self.assertRaisesRegex(ValueError, "missing signed"):
            pub.stage_alias(self.root, self.input, "ready")
        self.assertEqual(before, native.snapshot(self.input))
