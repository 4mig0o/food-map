"""Send reviewed submissions or public upload inventory to the local Food Map."""

import argparse
import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def send(port, path, body):
    request = Request(f"http://127.0.0.1:{port}{path}",
                      data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        with error:
            message = json.load(error)
        raise SystemExit(f"HTTP {error.code} {json.dumps(message, ensure_ascii=False)}") from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4174)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("import-discovered", "publish"):
        commands.add_parser(name).add_argument("input", type=Path)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    data = json.loads(args.input.read_text(encoding="utf-8-sig"))
    if args.command == "import-discovered":
        rows = data.get("videos") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            parser.error("import input must contain a video list")
        total, imported = None, 0
        for offset in range(0, len(rows), 100):
            response = send(args.port, "/api/import-discovered", {"videos": rows[offset:offset + 100]})
            imported += response["imported"]
            total = response["total"]
        result = {"imported": imported, "total": total}
    else:
        if not isinstance(data, dict):
            parser.error("publish input must contain a reviewed confirmation object")
        result = send(args.port, "/api/confirm", data)
    json.dump(result, sys.stdout, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main()
