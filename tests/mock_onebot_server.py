"""假 OneBot11 HTTP 服务器:打印收到的完整请求,返回可配置结果(见 03 文档验证方案)。

用法:
  uv run python tests/mock_onebot_server.py              # ok 模式
  uv run python tests/mock_onebot_server.py --fail       # 始终返回失败
  uv run python tests/mock_onebot_server.py --token abc  # 校验 Authorization 头
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    fail = False
    expected_token = ""

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        print(f"=== POST {self.path} ===", flush=True)
        print(f"Authorization: {self.headers.get('Authorization', '<none>')}", flush=True)
        print(body.decode("utf-8"), flush=True)

        if self.expected_token and self.headers.get(
            "Authorization"
        ) != f"Bearer {self.expected_token}":
            self._reply(403, {"status": "failed", "retcode": 403, "data": None})
            return
        if self.fail:
            self._reply(200, {"status": "failed", "retcode": 100, "data": None})
        else:
            self._reply(200, {"status": "ok", "retcode": 0, "data": {"message_id": 1}})

    def _reply(self, code: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        pass  # 静默默认访问日志,请求内容用 print 输出


def main() -> None:
    parser = argparse.ArgumentParser(description="假 OneBot11 HTTP 服务器")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5700)
    parser.add_argument("--fail", action="store_true", help="始终返回失败")
    parser.add_argument(
        "--token", default="", help="期望的 access_token,校验 Authorization 头"
    )
    args = parser.parse_args()
    Handler.fail = args.fail
    Handler.expected_token = args.token
    server = HTTPServer((args.host, args.port), Handler)
    print(
        f"mock OneBot listening on http://{args.host}:{args.port} (fail={args.fail})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
