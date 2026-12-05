"""传输层：默认进程内调用接口桩，可切换为已部署环境做联调。"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from .app import DashboardStub, Request


@dataclass
class TransportResult:
    status: int
    json_body: object
    text: str
    headers: dict


def _normalise(raw: bytes, content_type: str):
    text = raw.decode("utf-8")
    if "json" in content_type:
        return json.loads(text) if text.strip() else None, text
    return None, text


class InProcessTransport:
    """默认传输：直接调用接口桩，不监听端口、不依赖网络，结果可复现。"""

    def __init__(self, stub: DashboardStub):
        self.stub = stub

    def request(self, method: str, path: str, query=None, body=None, actor=None) -> TransportResult:
        query = query or {}
        headers = {"X-UAT-Actor": actor} if actor else {}
        response = self.stub.handle(Request(method=method, path=path, query={k: [v] for k, v in query.items()},
                                           body=body, headers=headers))
        if response.text is not None:
            return TransportResult(response.status, None, response.text, {"content-type": response.content_type})
        return TransportResult(response.status, response.payload,
                               json.dumps(response.payload, ensure_ascii=False),
                               {"content-type": response.content_type})


class HttpTransport:
    """联调传输：把同样的场景指向已部署的 S3-DASH（由 UAT_BASE_URL 指定）。"""

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def request(self, method: str, path: str, query=None, body=None, actor=None) -> TransportResult:
        url = self.base_url + path
        if query:
            url += "?" + urlencode(query)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if actor:
            headers["X-UAT-Actor"] = actor
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload, text = _normalise(resp.read(), resp.headers.get("Content-Type", ""))
                return TransportResult(resp.status, payload, text, dict(resp.headers))
        except urllib.error.HTTPError as exc:
            payload, text = _normalise(exc.read(), exc.headers.get("Content-Type", ""))
            return TransportResult(exc.code, payload, text, dict(exc.headers))


def build_transport(fixtures_dir: Path | str):
    base_url = os.environ.get("UAT_BASE_URL")
    if base_url:
        return HttpTransport(base_url), None
    stub = DashboardStub(fixtures_dir)
    return InProcessTransport(stub), stub
