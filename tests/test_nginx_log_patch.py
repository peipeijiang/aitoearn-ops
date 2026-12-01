import hashlib
import importlib.util
from pathlib import Path
import re
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('nginx_patch', Path(__file__).parents[1] / 'deploy/log-redaction/build_nginx.py')
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


class NginxLogPatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'nginx.conf'
        self.original = (patch.OLD_ERROR + b'\nhttp {\n' + patch.OLD + b'\n    access_log /logs/access.log main;\n'
                         b'    server { location = /_nhealth { access_log off; }\n'
                         + patch.API_LOCATION + b'\n    }\n}\n')
        self.source.write_bytes(self.original)
        self.digest = hashlib.sha256(self.original).hexdigest()

    def test_stages_exact_rollback_and_only_changes_log_format(self):
        out = self.root / 'stage'
        patch.stage(self.source, out, self.digest)
        self.assertEqual((out / 'nginx.conf.original').read_bytes(), self.original)
        self.assertEqual((out / 'nginx.conf.patched').read_bytes(), self.original.replace(patch.OLD, patch.NEW, 1).replace(patch.API_LOCATION, patch.CALLBACK_LOCATIONS + patch.API_LOCATION, 1))
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertEqual((out / 'nginx.conf.original').stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            patch.stage(self.source, out, self.digest)
        self.assertEqual((out / 'nginx.conf.original').read_bytes(), self.original)

    def test_unknown_or_ambiguous_versions_leave_no_output(self):
        out = self.root / 'stage'
        with self.assertRaisesRegex(ValueError, 'unknown'):
            patch.stage(self.source, out, '0' * 64)
        self.assertFalse(out.exists())
        self.source.write_bytes(self.original + patch.OLD)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            patch.stage(self.source, out, hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertFalse(out.exists())

    def test_missing_error_directive_rejected(self):
        out = self.root / 'stage'
        changed = self.original.replace(patch.OLD_ERROR, b'error_log /different warn;', 1)
        self.source.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, 'error log'):
            patch.stage(self.source, out, hashlib.sha256(changed).hexdigest())
        self.assertFalse(out.exists())

    def test_synthetic_request_fields_cannot_enter_selected_format(self):
        # Simulate the only variables included by the generated format; this is not an Nginx runtime test.
        values = {'time_iso8601': '2026-12-02T00:00:00+00:00', 'status': '200',
                  'body_bytes_sent': '42', 'request_time': '0.001',
                  'request': 'GET /callback?ticket=SYNTHETIC_TICKET HTTP/1.1',
                  'http_referer': 'https://example.test/?token=SYNTHETIC_TOKEN',
                  'http_user_agent': 'SYNTHETIC_PASSWORD', 'http_x_forwarded_for': 'SYNTHETIC_HEADER'}
        names = re.findall(rb'\$([a-z_][a-z_0-9]*)', patch.NEW)
        self.assertEqual(names, [b'time_iso8601', b'status', b'body_bytes_sent', b'request_time'])
        simulated = re.sub(r'\$([a-z_][a-z_0-9]*)', lambda m: values[m.group(1)], patch.NEW.decode())
        for marker in ('SYNTHETIC_TICKET', 'SYNTHETIC_TOKEN', 'SYNTHETIC_PASSWORD', 'SYNTHETIC_HEADER'):
            self.assertNotIn(marker, simulated)

class NginxRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(__import__('os').environ.get('NGINX_BINARY'), 'set NGINX_BINARY for isolated runtime test')
    def test_synthetic_request_is_not_logged(self):
        import os
        import socket
        import subprocess
        import time
        import urllib.request

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'callback').write_text('ok')
            (root / '_nhealth').write_text('ok')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            config = root / 'nginx.conf'
            config.write_text(f'''worker_processes 1;
pid {root}/nginx.pid;
error_log {root}/error.log warn;
events {{ worker_connections 64; }}
http {{
{patch.NEW.decode()}
access_log {root}/access.log main;
server {{ listen 127.0.0.1:{port}; root {root};
location = /_nhealth {{ access_log off; }}
}}
}}
''')
            nginx = os.environ['NGINX_BINARY']
            subprocess.run([nginx, '-t', '-p', tmp, '-c', str(config)], check=True, capture_output=True)
            process = subprocess.Popen([nginx, '-p', tmp, '-c', str(config), '-g', 'daemon off;'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    try:
                        req = urllib.request.Request(f'http://127.0.0.1:{port}/callback?ticket=SYNTHETIC_TICKET', headers={
                            'Referer': 'https://example.test/?token=SYNTHETIC_TOKEN',
                            'User-Agent': 'SYNTHETIC_PASSWORD', 'X-Forwarded-For': 'SYNTHETIC_HEADER'})
                        with urllib.request.urlopen(req, timeout=1) as response:
                            self.assertEqual(response.read(), b'ok')
                        break
                    except OSError:
                        time.sleep(0.05)
                else:
                    self.fail('isolated nginx did not start')
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/_nhealth', timeout=1) as response:
                    self.assertEqual(response.status, 200)
            finally:
                process.terminate()
                process.wait(timeout=5)
            lines = (root / 'access.log').read_text().splitlines()
            self.assertEqual(len(lines), 1)
            for marker in ('SYNTHETIC_TICKET', 'SYNTHETIC_TOKEN', 'SYNTHETIC_PASSWORD', 'SYNTHETIC_HEADER'):
                self.assertNotIn(marker, lines[0])


if __name__ == '__main__':
    unittest.main()
