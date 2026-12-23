from pathlib import Path
import html
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import publish_ready_backend as ready


class ReadyBackendTests(unittest.TestCase):
    def test_exact_recovery_inventory_and_runtime(self):
        old = ready.inventory()
        self.assertEqual(len(ready.CHANGED), 10)
        self.assertFalse({ready.pool_path(n) for n in ready.ASSETS} & old.keys())
        runtime = ready.BATCH / 'agpc-ready.sh'
        self.assertEqual(ready.file_digest(runtime), ready.RUNTIME)
        for sha in ready.ASSETS.values():
            self.assertIn(sha, runtime.read_text())
        self.assertNotEqual(old['agpc-ready.sh'], ready.RUNTIME)
        help_text = subprocess.check_output(['bash', runtime, '--help'], text=True)
        self.assertIn('amd64 backend only', help_text)
        self.assertIn('agpc-core=0.1.0~core.20261222.1 agpc-mesh=3.0.0-7', help_text)

    def test_one_liner_checks_runtime_before_sudo(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ready, 'SITE', Path(tmp)):
            page = Path(tmp) / 'index.html'
            page.write_text('Choose Core with the AGPC View GUI or the full system with applications.\n'
                            '<td>Core with AGPC View GUI</td>\n'
                            '<pre>curl -fL ' + ready.URL + 'agpc-ready.sh -o agpc-ready.sh\n'
                            'sudo bash ./agpc-ready.sh</pre>')
            ready.update_html()
            line = html.unescape(re.search('<pre>([^<]+)</pre>', page.read_text())[1])
            self.assertNotIn('\n', line)
            self.assertIn(ready.RUNTIME, line)
            self.assertLess(line.index('sha256sum -c'), line.index('sudo bash'))
            subprocess.run(['bash', '-n', '-c', line], check=True)
            with self.assertRaises(ValueError):
                ready.update_html()
