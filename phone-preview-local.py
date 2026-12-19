"""Read-only LAN preview of the visitor page. Close the console to stop."""
import json
import mimetypes
import shutil
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parent
import argparse
import socket
import ipaddress
import hashlib
from server import APP_VERSION

def find_backend(explicit):
    opener = build_opener(ProxyHandler({}))
    workspace = hashlib.sha256(str(ROOT.resolve()).lower().encode("utf8")).hexdigest()
    for port in ([explicit] if explicit else range(4174,4191)):
        url = f"http://127.0.0.1:{port}/api/"
        try:
            with opener.open(url + "health", timeout=1) as response:
                info = json.load(response)
            if (isinstance(info, dict) and info.get("ok") and info.get("workspaceId")==workspace
                    and info.get("appVersion")==APP_VERSION):
                with opener.open(url+"visitor/stores",timeout=90) as response:
                    return response.read()
        except (OSError, ValueError):
            continue
    raise SystemExit("找不到此项目的新版地图服务，请先启动探店地图。")


def local_address(value):
    def private(ip):
        addr = ipaddress.IPv4Address(ip)
        return addr.is_loopback or any(addr in ipaddress.ip_network(net) for net in
            ("10.0.0.0/8","192.168.0.0/16","172.16.0.0/12"))
    if value:
        if not private(value):
            raise SystemExit("仅允许本地私有网络地址")
        return value
    options = []
    try:
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # 路由查询，不发送数据
            options.append(probe.getsockname()[0])
    except OSError:
        pass
    options.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    for ip in dict.fromkeys(options):
        if private(ip) and not ip.startswith("127."):
            try:
                with socket.socket() as probe:
                    probe.bind((ip,0))
                return ip
            except OSError:
                continue
    raise SystemExit("未找到可用局域网地址，请检查 Wi-Fi")

parser=argparse.ArgumentParser()
parser.add_argument("host",nargs="?")
parser.add_argument("--backend",type=int)
parser.add_argument("--port",type=int)
args=parser.parse_args()
host=local_address(args.host)
payload=find_backend(args.backend)
stores = json.loads(payload)["stores"]
allowed = set("index.html css/visitor.css js/visitor.js js/visitor-map.js js/price-review.js vendor/vue.js vendor/leaflet.js vendor/leaflet.css assets/images/sample-shaokao.svg".split())
for store in stores:
    for image in [store.get("coverImage"), *(dish.get("image") for dish in store["dishes"])]:
        if not image:
            continue
        path = unquote(urlsplit(image).path).removeprefix("./")
        if path.startswith(("assets/images/",)) and Path(path).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            allowed.add(path)

class Preview(BaseHTTPRequestHandler):
    def do_GET(self):
        path = unquote(urlsplit(self.path).path).removeprefix("/") or "index.html"
        if path == "api/visitor/stores":
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(payload)
            return
        file = (ROOT / path).resolve()
        if path not in allowed or not file.is_relative_to(ROOT) or (path.startswith("assets/") and not file.is_relative_to(ROOT / "assets/images")) or not file.is_file():
            self.send_error(404)
            return
        with file.open("rb") as stream:
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(file.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(file.stat().st_size))
            self.end_headers()
            shutil.copyfileobj(stream, self.wfile)

for port in ([args.port] if args.port else range(4175,4192)):
    try:
        httpd=ThreadingHTTPServer((host,port),Preview)
        break
    except OSError:
        continue
else:
    raise SystemExit("预览端口不可用，请检查地址或端口占用。")
with httpd:
    print(f"手机预览 http://{host}:{port}/ （{len(stores)} 家，关闭窗口停止共享）",flush=True)
    httpd.serve_forever()
