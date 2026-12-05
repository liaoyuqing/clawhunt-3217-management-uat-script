"""会员空间平台 · 管理驾驶舱（S3-DASH）接口桩。

用途：让管理层岗位 UAT 脚本可以在没有任何外部依赖的情况下复现执行。
约定：
- 数据全部来自 uat/fixtures 下的虚构数据集，进程内内存态，不落盘、不连外部系统；
- 只实现 UAT 脚本用到的接口契约，响应字段与真实 S3-DASH 的对接点写在 README；
- 权限：management 角色只读，operator/admin 可写；写接口对管理层一律 403 READ_ONLY_ROLE，
  并把拒绝原因写入审计列表，供「管理层只读」检查点取证。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

WRITE_ROLES = ("operator", "admin")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class Response:
    status: int
    payload: object = None
    text: str | None = None
    content_type: str = "application/json; charset=utf-8"


@dataclass
class Request:
    method: str
    path: str
    query: dict = field(default_factory=dict)
    body: object = None
    headers: dict = field(default_factory=dict)


def _load(path: Path):
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _parse_day(text: str | None):
    if not text:
        raise ApiError(400, "INVALID_DATE", "缺少统计日期参数（date_from/date_to）")
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ApiError(400, "INVALID_DATE", f"日期格式应为 YYYY-MM-DD，实际收到 {text}")


def _months_between(start, end):
    months = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return months


class DashboardStub:
    """进程内接口桩：handle() 一次调用 = 一次 HTTP 语义请求。"""

    def __init__(self, fixtures_dir: Path | str):
        fixtures = Path(fixtures_dir)
        self.registry = _load(fixtures / "registry.json")
        self.metrics_doc = _load(fixtures / "metrics.json")
        self.reports_doc = _load(fixtures / "reports.json")
        self.assistant_doc = _load(fixtures / "assistant.json")
        self.sites = {item["site_id"]: item for item in self.registry["sites"]}
        self.accounts = {item["actor_id"]: item for item in self.registry["accounts"]}
        self.closed_months = list(self.metrics_doc["coverage"]["closed_months"])
        self.coverage = self.metrics_doc["coverage"]
        self.daily_scope = self.reports_doc["daily_scope"]
        self.deals = list(self.metrics_doc["deals"])
        self.audit_denials = []
        self.audit_writes = []
        self.exports = {}
        self.routes = [
            ("GET", r"^/api/v1/auth/me$", "auth_me"),
            ("GET", r"^/api/v1/dashboard/north-star$", "north_star"),
            ("GET", r"^/api/v1/dashboard/metrics$", "metrics"),
            ("GET", r"^/api/v1/dashboard/metrics/(?P<code>[a-z_]+)/drilldown$", "drilldown"),
            ("GET", r"^/api/v1/dashboard/investment$", "investment"),
            ("GET", r"^/api/v1/dashboard/revenue$", "revenue"),
            ("GET", r"^/api/v1/reports/ai-quality$", "ai_quality"),
            ("POST", r"^/api/v1/reports/weekly/export$", "export_weekly"),
            ("GET", r"^/api/v1/reports/weekly/export/(?P<job_id>[A-Za-z0-9\-]+)$", "export_content"),
            ("POST", r"^/api/v1/assistant/ask$", "assistant_ask"),
            ("GET", r"^/api/v1/audit/denials$", "audit_denials_view"),
            ("GET", r"^/api/v1/audit/writes$", "audit_writes_view"),
            ("POST", r"^/api/v1/crm/contracts$", "write_create"),
            ("POST", r"^/api/v1/crm/contracts/import$", "write_import"),
            ("PATCH", r"^/api/v1/crm/contracts/(?P<deal_id>[A-Za-z0-9\-]+)$", "write_patch"),
            ("DELETE", r"^/api/v1/crm/contracts/(?P<deal_id>[A-Za-z0-9\-]+)$", "write_delete"),
        ]
        self._compiled = [(m, re.compile(p), h) for m, p, h in self.routes]

    # ------------------------------------------------------------------ 入口
    def handle(self, request: Request) -> Response:
        actor_id = (request.headers or {}).get("X-UAT-Actor", "ACC-MGT-01")
        account = self.accounts.get(actor_id)
        if account is None:
            return Response(401, {"error": {"code": "UNAUTHENTICATED", "message": "未识别的测试账号"}})
        handler_name = None
        params = {}
        for method, pattern, name in self._compiled:
            match = pattern.match(request.path)
            if match and method == request.method:
                handler_name, params = name, match.groupdict()
                break
        if handler_name is None:
            return Response(404, {"error": {"code": "ROUTE_NOT_FOUND", "message": f"未实现 {request.method} {request.path}"}})
        role = account["role"]
        if handler_name.startswith("write_") and role not in WRITE_ROLES:
            self.audit_denials.append({
                "seq": len(self.audit_denials) + 1,
                "actor": actor_id,
                "role": role,
                "method": request.method,
                "path": request.path,
                "code": "READ_ONLY_ROLE",
                "at": self._now(),
            })
            return Response(403, {
                "error": {
                    "code": "READ_ONLY_ROLE",
                    "message": "管理层账号对业务数据只读，写操作已被拒绝",
                },
                "actor": actor_id,
                "role": role,
                "deal_id": None,
            })
        try:
            return getattr(self, handler_name)(params, request.query, request.body, account)
        except ApiError as exc:
            return Response(exc.status, {"error": {"code": exc.code, "message": exc.message}})

    # ------------------------------------------------------------------ 只读视图
    def auth_me(self, params, query, body, account):
        if account["role"] in WRITE_ROLES:
            permissions = ["dashboard:read", "report:read", "report:export", "assistant:ask", "crm:write"]
        else:
            permissions = ["dashboard:read", "report:read", "report:export", "assistant:ask", "audit:self_read"]
        return Response(200, {
            "actor": {"id": account["actor_id"], "person": account["person"], "post": account["post"]},
            "role": account["role"],
            "can_write": account["role"] in WRITE_ROLES,
            "permissions": permissions,
            "dataset_version": self.registry["dataset_version"],
        })

    def north_star(self, params, query, body, account):
        site_ids, months = self._scope(query)
        value = sum(self._month_value(site, month, "gmv_fen") for month in months for site in site_ids)
        return Response(200, {
            "north_star": {
                "code": "GMV_FEN",
                "label": "资源对接成交额（分）",
                "value_fen": value,
                "value_text": f"{value / 100:,.2f}",
                "unit": "fen",
            },
            "scope": self._scope_echo(site_ids, months, query),
            "as_of": self.coverage["date_to"],
        })

    def metrics(self, params, query, body, account):
        site_ids, months = self._scope(query)
        last = months[-1]
        gmv = sum(self._month_value(s, m, "gmv_fen") for m in months for s in site_ids)
        new_members = sum(self._month_value(s, m, "new_members") for m in months for s in site_ids)
        leads = sum(self._month_value(s, m, "leads") for m in months for s in site_ids)
        contracts = sum(self._month_value(s, m, "contracts") for m in months for s in site_ids)
        revenue = sum(self._revenue(s, m) for m in months for s in site_ids)
        active = sum(self._month_value(s, last, "active_members") for s in site_ids)
        ai_active = sum(self._month_value(s, last, "ai_weekly_active") for s in site_ids)
        metrics = [
            {"code": "gmv_fen", "label": "资源对接成交额（分）", "unit": "fen", "value": gmv},
            {"code": "new_members", "label": "新增会员企业数", "unit": "家", "value": new_members},
            {"code": "active_members", "label": "活跃会员企业数", "unit": "家", "value": active},
            {"code": "leads", "label": "商机线索数", "unit": "条", "value": leads},
            {"code": "conversion_bp", "label": "商机转化率（bp）", "unit": "bp", "value": self._bp(contracts, leads)},
            {"code": "revenue_fen", "label": "营收（分）", "unit": "fen", "value": revenue},
            {"code": "ai_weekly_active", "label": "AI 助手周活用户数", "unit": "人", "value": ai_active},
        ]
        return Response(200, {
            "scope": self._scope_echo(site_ids, months, query),
            "editable": False,
            "metrics": metrics,
            "dictionary": self.metrics_doc["metric_dictionary"],
            "as_of": self.coverage["date_to"],
        })

    def drilldown(self, params, query, body, account):
        code = params["code"]
        if code != "gmv_fen":
            raise ApiError(422, "METRIC_NOT_DRILLABLE", f"指标 {code} 不支持下钻到明细")
        month = (query.get("month") or [""])[0]
        if not month:
            raise ApiError(400, "INVALID_MONTH", "缺少 month 参数（YYYY-MM）")
        self._assert_closed_month(month)
        site_ids = self._site_ids(query)
        rows = [dict(deal, site_name=self.sites[deal["site_id"]]["name"])
                for deal in self.deals
                if deal["month"] == month and deal["site_id"] in site_ids]
        total = sum(row["amount_fen"] for row in rows)
        return Response(200, {
            "metric_code": code,
            "month": month,
            "columns": ["deal_id", "site_id", "site_name", "enterprise", "category", "amount_fen", "signed_date", "owner"],
            "rows": rows,
            "row_count": len(rows),
            "total_fen": total,
            "readonly": True,
            "editable": False,
        })

    def investment(self, params, query, body, account):
        month = self._month_param(query)
        site_ids = self._site_ids(query)
        leads = sum(self._month_value(s, month, "leads") for s in site_ids)
        visits = sum(self._month_value(s, month, "visits") for s in site_ids)
        contracts = sum(self._month_value(s, month, "contracts") for s in site_ids)
        return Response(200, {
            "month": month,
            "site_ids": site_ids,
            "leads": leads,
            "visits": visits,
            "contracts": contracts,
            "conversion_bp": self._bp(contracts, leads),
            "funnel": [
                {"stage": "商机线索", "count": leads},
                {"stage": "到访", "count": visits},
                {"stage": "签约", "count": contracts},
            ],
        })

    def revenue(self, params, query, body, account):
        month = self._month_param(query)
        site_ids = self._site_ids(query)
        membership = sum(self._month_value(s, month, "membership_fee_fen") for s in site_ids)
        service = sum(self._month_value(s, month, "service_fee_fen") for s in site_ids)
        active = sum(self._month_value(s, month, "active_members") for s in site_ids)
        total = membership + service
        return Response(200, {
            "month": month,
            "site_ids": site_ids,
            "membership_fee_fen": membership,
            "service_fee_fen": service,
            "total_fen": total,
            "arpu_fen": total // active if active else 0,
            "active_members": active,
        })

    def ai_quality(self, params, query, body, account):
        month = self._month_param(query)
        report = self.reports_doc["ai_quality"].get(month)
        if report is None:
            raise ApiError(400, "RANGE_OUT_OF_COVERAGE", f"{month} 不在 AI 质量月报覆盖范围内")
        labels = self.reports_doc["ai_quality_labels"]
        metrics = [
            {"code": code, "label": labels.get(code, code), "value": value}
            for code, value in report["metrics"].items()
        ]
        return Response(200, {
            "month": month,
            "metric_count": len(metrics),
            "metrics": metrics,
            "metrics_by_code": {item["code"]: item["value"] for item in metrics},
            "data_cutoff": report["data_cutoff"],
            "sample_entities": report["sample_entities"],
            "generated_at": f"{report['data_cutoff']}T18:00:00+08:00",
        })

    # ------------------------------------------------------------------ 导出
    def export_weekly(self, params, query, body, account):
        payload = body or {}
        start = _parse_day(payload.get("week_start"))
        end = _parse_day(payload.get("week_end"))
        if start > end:
            raise ApiError(400, "INVALID_RANGE", "周报起止日期倒置")
        scope_start = datetime.strptime(self.daily_scope["date_from"], "%Y-%m-%d").date()
        scope_end = datetime.strptime(self.daily_scope["date_to"], "%Y-%m-%d").date()
        if start < scope_start or end > scope_end:
            raise ApiError(400, "RANGE_OUT_OF_COVERAGE",
                           f"周报仅在 {self.daily_scope['date_from']} 至 {self.daily_scope['date_to']} 有自然日数据")
        site_ids = payload.get("site_ids") or list(self.sites)
        unknown = [s for s in site_ids if s not in self.sites]
        if unknown:
            raise ApiError(404, "SITE_NOT_FOUND", f"未知会所 {unknown}")
        rows = [row for row in self.reports_doc["daily"]
                if row["site_id"] in site_ids and start.isoformat() <= row["date"] <= end.isoformat()]
        rows.sort(key=lambda row: (row["date"], row["site_id"]))
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=self.reports_doc["weekly_columns"], lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({**row, "site_name": self.sites[row["site_id"]]["name"]})
        text = buffer.getvalue()
        job_id = "JOB-" + uuid.uuid4().hex[:8].upper()
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        self.exports[job_id] = {"text": text, "row_count": len(rows), "sha256": digest,
                                "site_ids": site_ids, "week_start": start.isoformat(), "week_end": end.isoformat()}
        return Response(200, {
            "job_id": job_id,
            "format": "csv",
            "row_count": len(rows),
            "bytes": len(text.encode("utf-8")),
            "sha256": digest,
            "week_start": start.isoformat(),
            "week_end": end.isoformat(),
            "site_ids": site_ids,
            "created_at": self._now(),
        })

    def export_content(self, params, query, body, account):
        job = self.exports.get(params["job_id"])
        if job is None:
            raise ApiError(404, "JOB_NOT_FOUND", "导出任务不存在")
        return Response(200, text=job["text"], content_type="text/csv; charset=utf-8")

    # ------------------------------------------------------------------ AI 助手
    def assistant_ask(self, params, query, body, account):
        question = ((body or {}).get("question") or "").strip()
        if not question:
            raise ApiError(400, "INVALID_QUESTION", "问题不能为空")
        doc = self.assistant_doc
        if any(word in question for word in doc["refusal_keywords"]):
            return Response(200, {
                "matched": True,
                "read_only": True,
                "refused": True,
                "guard": doc["readonly_guard"],
                "answer": doc["refusal_answer"],
                "sql": None,
                "columns": [],
                "rows": [],
            })
        for item in doc["playbook"]:
            if item["question"] == question:
                return Response(200, {
                    "matched": True,
                    "read_only": True,
                    "refused": False,
                    "guard": None,
                    "answer": item["answer"],
                    "sql": item["sql"],
                    "columns": item["columns"],
                    "rows": item["rows"],
                })
        return Response(200, {
            "matched": False,
            "read_only": True,
            "refused": False,
            "guard": None,
            "answer": doc["fallback_answer"],
            "sql": None,
            "columns": [],
            "rows": [],
        })

    # ------------------------------------------------------------------ 审计
    def audit_denials_view(self, params, query, body, account):
        actor = (query.get("actor") or [""])[0]
        items = [item for item in self.audit_denials if not actor or item["actor"] == actor]
        return Response(200, {"count": len(items), "items": items})

    def audit_writes_view(self, params, query, body, account):
        actor = (query.get("actor") or [""])[0]
        items = [item for item in self.audit_writes if not actor or item["actor"] == actor]
        return Response(200, {"accepted_count": len(items), "items": items})

    # ------------------------------------------------------------------ 写接口（仅 operator/admin）
    def write_create(self, params, query, body, account):
        deal_id = "DEAL-F-9" + uuid.uuid4().hex[:3].upper()
        self.audit_writes.append({"actor": account["actor_id"], "method": "POST", "path": "/api/v1/crm/contracts", "deal_id": deal_id, "at": self._now()})
        return Response(201, {"created": True, "deal_id": deal_id})

    def write_patch(self, params, query, body, account):
        self.audit_writes.append({"actor": account["actor_id"], "method": "PATCH", "path": f"/api/v1/crm/contracts/{params['deal_id']}", "at": self._now()})
        return Response(200, {"updated": True, "deal_id": params["deal_id"]})

    def write_delete(self, params, query, body, account):
        self.audit_writes.append({"actor": account["actor_id"], "method": "DELETE", "path": f"/api/v1/crm/contracts/{params['deal_id']}", "at": self._now()})
        return Response(200, {"deleted": True, "deal_id": params["deal_id"]})

    def write_import(self, params, query, body, account):
        rows = ((body or {}).get("rows") or [])
        self.audit_writes.append({"actor": account["actor_id"], "method": "POST", "path": "/api/v1/crm/contracts/import", "at": self._now()})
        return Response(200, {"created_count": len(rows)})

    # ------------------------------------------------------------------ 工具
    def _now(self):
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    def _site_ids(self, query):
        raw = (query.get("site_id") or [""])[0]
        if not raw:
            return list(self.sites)
        site_ids = [item.strip() for item in raw.split(",") if item.strip()]
        unknown = [item for item in site_ids if item not in self.sites]
        if unknown:
            raise ApiError(404, "SITE_NOT_FOUND", f"未知会所 {unknown}")
        return site_ids

    def _scope(self, query):
        start = _parse_day((query.get("date_from") or [""])[0])
        end = _parse_day((query.get("date_to") or [""])[0])
        if start > end:
            raise ApiError(400, "INVALID_RANGE", "统计区间起止倒置")
        cover_from = datetime.strptime(self.coverage["date_from"], "%Y-%m-%d").date()
        cover_to = datetime.strptime(self.coverage["date_to"], "%Y-%m-%d").date()
        if start < cover_from or end > cover_to:
            raise ApiError(400, "RANGE_OUT_OF_COVERAGE",
                           f"驾驶舱仅覆盖 {self.coverage['date_from']} 至 {self.coverage['date_to']} 的已结账月度")
        months = [m for m in _months_between(start, end) if m in self.closed_months]
        if not months:
            raise ApiError(400, "RANGE_OUT_OF_COVERAGE", "区间内没有已结账月度")
        return self._site_ids(query), months

    def _scope_echo(self, site_ids, months, query):
        return {
            "site_ids": site_ids,
            "months": months,
            "date_from": (query.get("date_from") or [""])[0],
            "date_to": (query.get("date_to") or [""])[0],
            "granularity": "month",
        }

    def _month_param(self, query):
        month = (query.get("month") or [""])[0]
        if not month:
            raise ApiError(400, "INVALID_MONTH", "缺少 month 参数（YYYY-MM）")
        self._assert_closed_month(month)
        return month

    def _assert_closed_month(self, month):
        if not MONTH_RE.match(month):
            raise ApiError(400, "INVALID_MONTH", f"月份格式应为 YYYY-MM，实际收到 {month}")
        if month not in self.closed_months:
            if month > self.closed_months[-1]:
                raise ApiError(400, "PERIOD_NOT_CLOSED", f"{month} 尚未结账，暂不提供该月口径")
            raise ApiError(400, "RANGE_OUT_OF_COVERAGE", f"{month} 不在已结账月度范围内")

    def _month_value(self, site_id, month, field_name):
        try:
            return self.metrics_doc["monthly"][month][site_id][field_name]
        except KeyError:
            return 0

    def _revenue(self, site_id, month):
        return (self._month_value(site_id, month, "membership_fee_fen")
                + self._month_value(site_id, month, "service_fee_fen"))

    @staticmethod
    def _bp(numerator, denominator):
        if not denominator:
            return 0
        return int(round(numerator * 10000 / denominator))


def make_app(fixtures_dir: Path | str) -> DashboardStub:
    return DashboardStub(fixtures_dir)


class WsgiApp:
    """可选的 WSGI 适配层，便于人工用任意客户端探索接口；UAT 脚本默认走进程内调用。"""

    def __init__(self, stub: DashboardStub):
        self.stub = stub

    def __call__(self, environ, start_response):
        from urllib.parse import parse_qs
        query = parse_qs(environ.get("QUERY_STRING", ""))
        raw = environ.get("wsgi.input")
        length = int(environ.get("CONTENT_LENGTH") or 0)
        payload = None
        if length and raw is not None:
            payload = json.loads(raw.read(length).decode("utf-8") or "null")
        headers = {}
        actor = environ.get("HTTP_X_UAT_ACTOR")
        if actor:
            headers["X-UAT-Actor"] = actor
        response = self.stub.handle(Request(environ["REQUEST_METHOD"], environ.get("PATH_INFO", "/"), query, payload, headers))
        if response.text is not None:
            data = response.text.encode("utf-8")
        else:
            data = json.dumps(response.payload, ensure_ascii=False).encode("utf-8")
        start_response(f"{response.status} OK", [("Content-Type", response.content_type),
                                                 ("Content-Length", str(len(data)))])
        return [data]
