"""Exercise the Windows launcher with isolated stub services, never production data."""
import base64
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from server import APP_VERSION


STUB = '''import hashlib, json, os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(dict(ok=True, appVersion="__APP_VERSION__", analysisApi=True, workspaceId=hashlib.sha256(str(Path.cwd()).lower().encode()).hexdigest())).encode())
server = HTTPServer(("127.0.0.1", int(os.environ["FOOD_MAP_PORT"])), Handler)
Path("test-pid.json").write_text(json.dumps(os.getpid()))
server.serve_forever()
'''.replace('__APP_VERSION__', APP_VERSION)


@unittest.skipUnless(os.name == 'nt' and shutil.which('powershell.exe'), 'Windows PowerShell required')
class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='food-map launcher ')
        self.root = Path(self.temp.name)
        shutil.copyfile(Path(__file__).with_name('start-food-map.ps1'), self.root / 'start-food-map.ps1')
        (self.root / 'server.py').write_text(STUB, encoding='utf-8')
        self.ports = []
        for _ in range(2):
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                self.ports.append(sock.getsockname()[1])

    def tearDown(self):
        pid_file = self.root / 'test-pid.json'
        if pid_file.exists():
            subprocess.run(['taskkill', '/PID', str(json.loads(pid_file.read_text())), '/F'], capture_output=True)
        # Windows can retain a terminated child's working directory briefly.
        for attempt in range(30):
            try:
                self.temp.cleanup()
                break
            except PermissionError:
                if attempt == 29:
                    raise
                time.sleep(0.1)

    def command(self):
        path = str(self.root / 'start-food-map.ps1').replace("'", "''")
        expression = f"& '{path}' -NoBrowser -Ports @({','.join(map(str, self.ports))})"
        encoded = base64.b64encode(expression.encode('utf-16-le')).decode()
        return ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded]

    def launch(self):
        # Detached Windows descendants can retain pipe handles after PowerShell exits.
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            result = subprocess.run(self.command(), stdout=out, stderr=err, timeout=35)
            out.seek(0)
            err.seek(0)
            return subprocess.CompletedProcess(result.args, result.returncode, out.read(), err.read())

    def test_cold_start_and_reuse(self):
        first = self.launch()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        pid = (self.root / 'test-pid.json').read_text()
        second = self.launch()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual((self.root / 'test-pid.json').read_text(), pid)
        self.assertNotIn(b'Starting food map', second.stdout)

    def test_busy_port_is_not_killed(self):
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', self.ports[0]))
            occupied.listen()
            result = self.launch()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(f':{self.ports[1]}/'.encode(), result.stdout)

    def test_double_click_starts_only_one_process(self):
        with tempfile.TemporaryFile() as out1, tempfile.TemporaryFile() as out2:
            first = subprocess.Popen(self.command(), stdout=out1, stderr=out1)
            second = subprocess.Popen(self.command(), stdout=out2, stderr=out2)
            first.wait(timeout=35)
            second.wait(timeout=35)
            out1.seek(0)
            out2.seek(0)
            outputs = [out1.read(), out2.read()]
            self.assertEqual((first.returncode, second.returncode), (0, 0), outputs)
            self.assertEqual(sum(b'Starting food map' in out for out in outputs), 1)

    def test_other_checkout_uses_its_own_port(self):
        self.assertEqual(self.launch().returncode, 0)
        other = LauncherTests()
        other.setUp()
        self.addCleanup(other.tearDown)
        other.ports = self.ports
        self.assertEqual(other.launch().returncode, 0)
        first_pid = (self.root / "test-pid.json").read_text()
        self.assertNotEqual(first_pid, (other.root / "test-pid.json").read_text())

    def test_failure_returns_error_and_log_path(self):
        (self.root / 'server.py').write_text("raise RuntimeError('fixture startup failure')", encoding='utf-8')
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'START FAILED', result.stdout)
        self.assertIn(b'fixture startup failure', result.stdout)
        self.assertIn(b'.err.log', result.stdout)


if __name__ == '__main__':
    unittest.main()
