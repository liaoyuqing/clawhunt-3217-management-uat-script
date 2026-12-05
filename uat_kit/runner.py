"""UAT 场景执行器：按 uat/scenarios.json 逐步骤调用接口桩，产出可核对的实测结果。"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .transport import TransportResult, build_transport

FORBIDDEN_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|GRANT|REPLACE)\b", re.IGNORECASE)


@dataclass
class CheckOutcome:
    label: str
    expected: str
    actual: str
    ok: bool


@dataclass
class StepResult:
    no: int
    action: str
    method: str
    path: str
    expected: str
    failure_look: str
    status: int
    elapsed_ms: int
    checks: list = field(default_factory=list)
    follow_checks: list = field(default_factory=list)
    ok: bool = False
    actual: str = ""


@dataclass
class ScenarioResult:
    id: str
    title: str
    module: str
    role: str
    actor: str
    preconditions: str
    purpose: str
    steps: list = field(default_factory=list)
    ok: bool = False
    passed_steps: int = 0
    total_steps: int = 0


def _clip(text: str, limit: int) -> str:
    """截断时避免把「（虚构）」标识切成半个，也避免切在值中间。"""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if text[limit:].startswith("（虚构）"):
        cut += "（虚构）"
    elif cut.rfind("（") > cut.rfind("）"):
        cut = cut[: cut.rfind("（")]
    for mark in ("；", "，"):
        index = cut.rfind(mark)
        if index >= 0 and index > limit - 40:
            cut = cut[:index]
            break
    return cut + "…"


def _short(value, limit: int = 120) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return _clip(text, limit)


def resolve(body, path: str):
    """按 body.a.b、body.rows[*].field、body.items[*] 取値，返回匹配值列表。"""
    expr = path[5:] if path.startswith("body.") else path
    parts = [p for p in expr.split(".") if p] if expr else []

    def walk(current, rest):
        if not rest:
            return [current]
        head, tail = rest[0], rest[1:]
        if head.endswith("[*]"):
            key = head[:-3]
            seq = current if key == "" else (current.get(key) if isinstance(current, dict) else None)
            if not isinstance(seq, list):
                return []
            out = []
            for item in seq:
                out.extend(walk(item, tail))
            return out
        if isinstance(current, dict) and head in current:
            return walk(current[head], tail)
        return []

    return walk(body, parts)


def _one(body, path):
    values = resolve(body, path)
    return values[0] if len(values) == 1 else None


def evaluate(check: dict, resp: TransportResult, prev: TransportResult | None) -> CheckOutcome:
    op = check["op"]
    label = check.get("label", op)
    expected = check.get("expected")
    body = resp.json_body if resp.json_body is not None else {}

    if op == "status":
        ok = resp.status == expected
        return CheckOutcome(label, str(expected), str(resp.status), ok)

    if op == "json_eq":
        values = resolve(body, check["path"])
        actual = values[0] if len(values) == 1 else values
        ok = len(values) == 1 and actual == expected
        return CheckOutcome(label, _short(expected), _short(actual), ok)

    if op == "json_in":
        values = resolve(body, check["path"])
        container = values[0] if len(values) == 1 else []
        missing = [item for item in expected if item not in (container or [])]
        ok = len(values) == 1 and not missing
        return CheckOutcome(label, _short(expected), _short(container), ok)

    if op == "json_not_in":
        values = resolve(body, check["path"])
        container = values[0] if len(values) == 1 else []
        ok = isinstance(container, list) and expected not in container
        return CheckOutcome(label, "不含 " + str(expected), _short(container), ok)

    if op == "json_all_suffix":
        values = resolve(body, check["path"])
        suffix = check["suffix"]
        bad = [value for value in values if not str(value).endswith(suffix)]
        ok = bool(values) and not bad
        return CheckOutcome(label, "全部以 " + suffix + " 结尾", "共 " + str(len(values)) + " 项，异常 " + str(len(bad)) + " 项", ok)

    if op == "json_all_eq":
        values = resolve(body, check["path"])
        bad = [value for value in values if value != expected]
        ok = bool(values) and not bad
        return CheckOutcome(label, "全部=" + str(expected), "共 " + str(len(values)) + " 项，异常 " + str(len(bad)) + " 项", ok)

    if op == "json_len":
        values = resolve(body, check["path"])
        actual = len(values[0]) if len(values) == 1 and hasattr(values[0], "__len__") else None
        return CheckOutcome(label, str(expected), str(actual), actual == expected)

    if op in ("json_ge", "json_le"):
        values = resolve(body, check["path"])
        actual = values[0] if len(values) == 1 else None
        try:
            ok = (actual >= expected) if op == "json_ge" else (actual <= expected)
        except TypeError:
            ok = False
        return CheckOutcome(label, ("≥" if op == "json_ge" else "≤") + str(expected), _short(actual), ok)

    if op == "json_null":
        values = resolve(body, check["path"])
        ok = len(values) == 1 and values[0] is None
        return CheckOutcome(label, "null", _short(values[0] if len(values) == 1 else values), ok)

    if op == "json_find":
        seq = _one(body, check["path"]) or []
        match = check.get("match", {})
        hit = None
        for item in seq:
            if isinstance(item, dict) and all(item.get(k) == v for k, v in match.items()):
                hit = item
                break
        actual = None if hit is None else hit.get(check["field"])
        return CheckOutcome(label, str(expected), _short(actual), actual == expected)

    if op == "text_contains":
        values = resolve(body, check["path"])
        actual = values[0] if len(values) == 1 else ""
        return CheckOutcome(label, "包含 " + str(expected), _short(actual, 160), expected in str(actual))

    if op == "sql_readonly":
        values = resolve(body, check["path"])
        sql = values[0] if len(values) == 1 else None
        head = (sql or "").strip().upper()
        ok = bool(sql) and head.startswith("SELECT") and not FORBIDDEN_SQL.search(sql)
        return CheckOutcome(label, "单条 SELECT，无写关键字", _short(sql, 160), ok)

    if op == "csv_header":
        lines = [line for line in resp.text.splitlines() if line.strip()]
        header = lines[0].split(",") if lines else []
        return CheckOutcome(label, ",".join(expected), ",".join(header), header == expected)

    if op == "csv_rows":
        lines = [line for line in resp.text.splitlines() if line.strip()]
        actual = max(len(lines) - 1, 0)
        return CheckOutcome(label, str(expected), str(actual), actual == expected)

    if op == "sum_equals":
        rows = _one(body, check["path"]) or []
        total = _one(body, check["total_path"])
        actual = sum(row.get(check["field"], 0) for row in rows)
        return CheckOutcome(label, "合计=" + str(total), "逐行求和=" + str(actual), actual == total)

    if op == "sha256_prev":
        prev_body = prev.json_body if prev is not None and prev.json_body is not None else {}
        expected_hash = _one(prev_body, check["prev_path"])
        actual = hashlib.sha256(resp.text.encode("utf-8")).hexdigest()
        return CheckOutcome(label, "与回执一致 " + _short(expected_hash, 16), _short(actual, 16), actual == expected_hash)

    raise ValueError("未实现的检查项：" + op)


def _run_request(transport, method, path, query, body, actor) -> TransportResult:
    return transport.request(method=method, path=path, query=query or {}, body=body, actor=actor)


def run_scenario(transport, scenario: dict) -> tuple[ScenarioResult, list]:
    result = ScenarioResult(
        id=scenario["id"], title=scenario["title"], module=scenario["module"], role=scenario["role"],
        actor=scenario["actor"], preconditions=scenario["preconditions"], purpose=scenario["purpose"],
    )
    evidence = []
    for step in scenario["steps"]:
        actor = step.get("actor", scenario["actor"])
        started = time.perf_counter()
        resp = _run_request(transport, step["method"], step["path"], step.get("query"), step.get("body"), actor)
        elapsed = int((time.perf_counter() - started) * 1000)
        checks = [evaluate(check, resp, None) for check in step["checks"]]
        follow_checks = []
        follow_evidence = None
        follow = step.get("follow_up")
        if follow:
            follow_path = follow["path"].format(job_id=(resp.json_body or {}).get("job_id", ""))
            follow_resp = _run_request(transport, follow.get("method", "GET"), follow_path,
                                       follow.get("query"), follow.get("body"), actor)
            follow_checks = [evaluate(check, follow_resp, resp) for check in follow["checks"]]
            follow_evidence = {
                "request": {"method": follow.get("method", "GET"), "path": follow_path, "actor": actor},
                "response": {"status": follow_resp.status, "body": follow_resp.json_body, "text_preview": _clip(follow_resp.text, 1200)},
                "checks": [asdict(item) for item in follow_checks],
            }
        all_checks = checks + follow_checks
        passed = sum(1 for item in all_checks if item.ok)
        ok = passed == len(all_checks)
        actual = "HTTP " + str(resp.status) + "；" + "；".join(
            item.label + "=" + item.actual for item in all_checks if item.actual)
        actual += "；" + str(passed) + "/" + str(len(all_checks)) + " 项检查通过"
        result.steps.append(StepResult(
            no=step["no"], action=step["action"], method=step["method"], path=step["path"],
            expected=step["expected"], failure_look=step["failure_look"], status=resp.status,
            elapsed_ms=elapsed, checks=[asdict(item) for item in checks],
            follow_checks=[asdict(item) for item in follow_checks], ok=ok, actual=_clip(actual, 600),
        ))
        evidence.append({
            "no": step["no"],
            "actor": actor,
            "request": {"method": step["method"], "path": step["path"], "query": step.get("query"),
                        "body": step.get("body")},
            "response": {"status": resp.status, "body": resp.json_body,
                         "text_preview": None if resp.json_body is not None else resp.text[:1200]},
            "checks": [asdict(item) for item in checks],
            "follow_up": follow_evidence,
            "ok": ok,
        })
    result.total_steps = len(result.steps)
    result.passed_steps = sum(1 for step in result.steps if step.ok)
    result.ok = result.passed_steps == result.total_steps
    return result, evidence


def run_suite(repo_root: Path | str, meta: dict) -> dict:
    repo_root = Path(repo_root)
    scenarios_doc = json.loads((repo_root / "uat" / "scenarios.json").read_text(encoding="utf-8"))
    transport, _stub = build_transport(repo_root / "uat" / "fixtures")
    started_at = datetime.now(timezone.utc).replace(microsecond=0)
    clock_start = time.perf_counter()
    results = []
    evidence_map = {}
    for scenario in scenarios_doc["scenarios"]:
        result, evidence = run_scenario(transport, scenario)
        results.append(result)
        evidence_map[scenario["id"]] = evidence
    duration_ms = int((time.perf_counter() - clock_start) * 1000)
    finished_at = datetime.now(timezone.utc).replace(microsecond=0)
    total_steps = sum(item.total_steps for item in results)
    passed_steps = sum(item.passed_steps for item in results)
    payload = {
        "meta": {
            **meta,
            "suite": scenarios_doc["suite"],
            "suite_version": scenarios_doc["suite_version"],
            "target": scenarios_doc["target"],
            "dataset": scenarios_doc["dataset"],
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "duration_ms": duration_ms,
            "scenario_count": len(results),
            "step_count": total_steps,
            "passed_steps": passed_steps,
            "failed_steps": total_steps - passed_steps,
            "passed_scenarios": sum(1 for item in results if item.ok),
        },
        "scenarios": [asdict(item) for item in results],
    }
    return {"log": payload, "evidence": evidence_map, "scenarios_doc": scenarios_doc}


def write_evidence(repo_root: Path | str, bundle: dict) -> dict:
    repo_root = Path(repo_root)
    execution_dir = repo_root / "evidence" / "execution"
    execution_dir.mkdir(parents=True, exist_ok=True)
    log = bundle["log"]
    log["meta"]["evidence_files"] = {}
    for scenario in bundle["scenarios_doc"]["scenarios"]:
        path = execution_dir / (scenario["id"] + ".json")
        payload = {
            "scenario": scenario["id"],
            "title": scenario["title"],
            "actor": scenario["actor"],
            "executed_at": log["meta"]["finished_at"],
            "env_version": log["meta"]["env_version"],
            "steps": bundle["evidence"][scenario["id"]],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log["meta"]["evidence_files"][scenario["id"]] = "evidence/execution/" + scenario["id"] + ".json"
    log_path = repo_root / "evidence" / "uat-execution-log.json"
    log_path.write_text(json.dumps(log, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return log
