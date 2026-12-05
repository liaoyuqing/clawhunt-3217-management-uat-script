"""验收标准（AC）与交付卫生的机器校验：每条 AC 都有可复跑的断言。"""
from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook

from . import hygiene

MARK = "（虚构）"
READONLY_PHRASE = "管理层只读，不能修改业务数据"
COMPANY_SUFFIX_TPL = r"[\u4e00-\u9fa5]{2,12}(?:__SUFFIXES__)"


@dataclass
class Check:
    cid: str
    name: str
    expected: str
    actual: str
    ok: bool
    evidence: str


def _xlsx_sheet_rows(path, sheet_title):
    workbook = load_workbook(filename=path, read_only=True, data_only=True)
    if sheet_title not in workbook.sheetnames:
        workbook.close()
        return []
    sheet = workbook[sheet_title]
    rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    workbook.close()
    return rows


def _xlsx_scenario_ids(path):
    rows = _xlsx_sheet_rows(path, "02-场景用例")
    ids = []
    for row in rows[2:]:
        value = row[0] if row else None
        if value and value not in ids:
            ids.append(value)
    return ids


def count_scenarios(doc) -> int:
    return len(doc.get("scenarios", []))


def readonly_scenario(doc):
    for scenario in doc.get("scenarios", []):
        if scenario.get("readonly_checkpoint"):
            return scenario
    return None


def marker_missing(registry) -> list:
    missing = []
    for group in ("sites", "enterprises", "people"):
        for item in registry.get(group, []):
            name = item.get("name", "")
            if not name.endswith(MARK):
                missing.append(group + ":" + name)
    return missing


def bare_name_hits(names, texts) -> list:
    hits = []
    for name in names:
        base = name[: -len(MARK)] if name.endswith(MARK) else name
        pattern = re.compile(re.escape(base) + "(?!" + re.escape(MARK) + ")")
        for where, text in texts:
            if pattern.search(text):
                hits.append(name + " @" + where)
                break
    return hits


def company_suffixes(repo_root) -> list:
    rules = json.loads((Path(repo_root) / "uat" / "hygiene-rules.json").read_text(encoding="utf-8"))
    return rules["real_company_suffixes"]


def real_company_tokens(texts, allow, suffixes) -> list:
    pattern = re.compile(COMPANY_SUFFIX_TPL.replace("__SUFFIXES__", "|".join(suffixes)))
    hits = []
    for where, text in texts:
        for match in pattern.finditer(text):
            token = match.group(0)
            if token not in allow:
                hits.append(token + " @" + where)
    return hits


def check_ac1(doc, workbook_path) -> list:
    total = count_scenarios(doc)
    ids = _xlsx_scenario_ids(workbook_path)
    return [
        Check("AC1-a", "场景数不少于 7 个（scenarios.json）", ">= 7", str(total), total >= 7, "uat/scenarios.json"),
        Check("AC1-b", "Excel 场景用例页场景数一致", "= " + str(total) + " 且 >= 7",
              str(len(ids)), len(ids) == total and len(ids) >= 7, "deliverables/management-uat-script-v1.0.xlsx#02-场景用例"),
    ]


def check_ac2(doc, log, workbook_texts) -> list:
    scenario = readonly_scenario(doc)
    checks = []
    checks.append(Check("AC2-a", "存在「管理层只读」专用场景", READONLY_PHRASE,
                        scenario["title"] if scenario else "缺失",
                        bool(scenario) and READONLY_PHRASE in scenario.get("title", ""), "uat/scenarios.json"))
    checkpoints = scenario.get("checkpoints", []) if scenario else []
    write_points = [item for item in checkpoints if item["id"] != "READONLY-01" and item["id"] != "READONLY-07"
                    and item["id"] != "READONLY-08"]
    checks.append(Check("AC2-b", "写接口拒绝检查点数量", ">= 4", str(len(write_points)),
                        len(write_points) >= 4, "uat/scenarios.json#SC-09.checkpoints"))
    result = next((item for item in log["scenarios"] if item["id"] == (scenario["id"] if scenario else "")), None)
    denied = [step for step in (result["steps"] if result else []) if step["status"] == 403]
    checks.append(Check("AC2-c", "实测 403 拒绝步骤数", ">= 4", str(len(denied)),
                        len(denied) >= 4, "evidence/execution/" + (scenario["id"] if scenario else "SC-09") + ".json"))
    checks.append(Check("AC2-d", "只读检查点全部实测通过", "全部通过",
                        "通过" if result and result["ok"] else "存在失败步骤",
                        bool(result and result["ok"]), "evidence/uat-execution-log.json"))
    audit_ok = any(check.get("label") == "拒绝记录数" and check.get("ok")
                   for step in (result["steps"] if result else []) for check in step["checks"])
    checks.append(Check("AC2-e", "越权尝试留痕可审计（≥4 条拒绝记录）", "审计 count >= 4",
                        "有" if audit_ok else "无", audit_ok, "evidence/execution/SC-09.json#step-6"))
    checks.append(Check("AC2-f", "Excel 中出现只读检查点字样", READONLY_PHRASE, "命中" if any(
        READONLY_PHRASE in text for text in workbook_texts) else "未命中",
        any(READONLY_PHRASE in text for text in workbook_texts), "deliverables/management-uat-script-v1.0.xlsx"))
    return checks


def check_ac3(registry, texts, suffixes) -> list:
    missing = marker_missing(registry)
    names = [item["name"] for group in ("sites", "enterprises", "people") for item in registry.get(group, [])]
    hits = bare_name_hits(names, texts)
    marked = sum(1 for _where, text in texts for _match in re.finditer(re.escape(MARK), text))
    allow = {name[: -len(MARK)] for name in names}
    allow.update({"会员空间平台", "会员空间平台 · 管理驾驶舱", "会员空间平台 · 管理驾驶舱（S3-DASH）接口桩"})
    companies = real_company_tokens(texts, allow, suffixes)
    return [
        Check("AC3-a", "虚构主体名全部带（虚构）标识", "0 个漏标",
              "0 个" if not missing else str(len(missing)) + " 个：" + "；".join(missing[:3]),
              not missing, "uat/fixtures/registry.json"),
        Check("AC3-b", "无脱离标识的裸主体名", "0 处", "0 处" if not hits else str(len(hits)) + " 处：" + "；".join(hits[:3]),
              not hits, "全部仓库文本与 Excel 单元格"),
        Check("AC3-c", "Excel 与证据中虚构标识实际出现", ">= 12 处", str(marked), marked >= 12,
              "deliverables/management-uat-script-v1.0.xlsx + evidence/"),
        Check("AC3-d", "无真实企业主体名（公司/集团后缀白名单外 0 命中）", "0 处",
              "0 处" if not companies else str(len(companies)) + " 处：" + "；".join(companies[:3]),
              not companies, "全部仓库文本与 Excel 单元格"),
    ]


def check_record(log, workbook_path) -> list:
    rows = _xlsx_sheet_rows(workbook_path, "05-执行记录")
    row = rows[2] if len(rows) > 2 else []
    filled = len(row) >= 4 and all(row[index] for index in (1, 2, 3))
    meta = log["meta"]
    consistent = filled and row[1] == meta["executor"] and row[2] == meta["executed_on"] and row[3] == meta["env_version"]
    return [
        Check("REC-a", "执行记录含执行人/执行日期/环境版本号", "三项均非空",
              "；".join(str(item) for item in row[1:4]) if filled else "缺失", filled, "deliverables/management-uat-script-v1.0.xlsx#05-执行记录"),
        Check("REC-b", "Excel 执行记录与证据日志一致", "完全一致", "一致" if consistent else "不一致",
              consistent, "evidence/uat-execution-log.json"),
    ]


def check_suite(log) -> list:
    meta = log["meta"]
    scenario_ok = all(item["ok"] for item in log["scenarios"])
    return [
        Check("SUITE-a", "全部场景与步骤实测通过", "0 步失败", str(meta["failed_steps"]) + " 步失败",
              meta["failed_steps"] == 0 and scenario_ok, "evidence/uat-execution-log.json"),
        Check("SUITE-b", "步骤规模", ">= 30 步", str(meta["step_count"]), meta["step_count"] >= 30,
              "evidence/uat-execution-log.json"),
    ]


def check_hygiene(repo_root, workbook_path) -> list:
    findings = hygiene.scan(repo_root, workbook_path)
    return [Check("HYG-a", "密钥/本机地址/占位串/真实身份信息扫描", "0 findings",
                  hygiene.summarise(findings), not findings,
                  "uat/hygiene-rules.json")]
def self_test(repo_root, doc, registry, log) -> list:
    """反向对照：故意制造缺陷，确认上面的断言真的会变红。"""
    results = []

    broken = json.loads(json.dumps(doc))
    broken["scenarios"] = broken["scenarios"][:6]
    results.append(Check("NEG-1", "反向对照：场景数不足 7 会被判失败", "检出", "检出" if count_scenarios(broken) < 7 else "未检出",
                         count_scenarios(broken) < 7, "内存构造"))

    broken = json.loads(json.dumps(doc))
    for scenario in broken["scenarios"]:
        scenario.pop("readonly_checkpoint", None)
    results.append(Check("NEG-2", "反向对照：缺少只读检查点会被判失败", "检出",
                         "检出" if readonly_scenario(broken) is None else "未检出",
                         readonly_scenario(broken) is None, "内存构造"))

    broken = json.loads(json.dumps(registry))
    broken["enterprises"][0]["name"] = broken["enterprises"][0]["name"][: -len(MARK)]
    results.append(Check("NEG-3", "反向对照：主体名漏标（虚构）会被判失败", "检出",
                         "检出" if marker_missing(broken) else "未检出", bool(marker_missing(broken)), "内存构造"))

    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp)
        (probe / "uat").mkdir()
        (probe / "uat" / "hygiene-rules.json").write_text((Path(repo_root) / "uat" / "hygiene-rules.json").read_text(encoding="utf-8"), encoding="utf-8")
        (probe / "leak.md").write_text("key = " + "cp" + "h_" + "demo\n", encoding="utf-8")
        findings = hygiene.scan(probe)
        results.append(Check("NEG-4", "反向对照：注入密钥串会被扫描器抓到", "检出",
                             "检出" if findings else "未检出", bool(findings), "临时目录"))

    broken_log = json.loads(json.dumps(log))
    broken_log["scenarios"][0]["steps"][0]["ok"] = False
    broken_log["scenarios"][0]["ok"] = False
    broken_log["meta"]["failed_steps"] = 1
    results.append(Check("NEG-5", "反向对照：步骤失败会被判不通过", "检出",
                         "检出" if not all(item["ok"] for item in broken_log["scenarios"]) else "未检出",
                         not all(item["ok"] for item in broken_log["scenarios"]), "内存构造"))
    return results


def run_all(repo_root: Path | str, workbook_path: Path | str) -> list:
    repo_root = Path(repo_root)
    workbook_path = Path(workbook_path)
    doc = json.loads((repo_root / "uat" / "scenarios.json").read_text(encoding="utf-8"))
    registry = json.loads((repo_root / "uat" / "fixtures" / "registry.json").read_text(encoding="utf-8"))
    log = json.loads((repo_root / "evidence" / "uat-execution-log.json").read_text(encoding="utf-8"))
    texts = list(hygiene.iter_repo_texts(repo_root, workbook_path))
    workbook_texts = hygiene.xlsx_texts(workbook_path)
    # 校验器自己生成的报告不算交付内容，避免「报告里引用缺陷样例」造成自我命中
    content_texts = [(where, text) for where, text in texts
                     if where not in {"evidence/run-output.txt", "evidence/ac-check.log"}]
    checks = []
    checks += check_ac1(doc, workbook_path)
    checks += check_ac2(doc, log, workbook_texts)
    checks += check_ac3(registry, content_texts, company_suffixes(repo_root))
    checks += check_record(log, workbook_path)
    checks += check_suite(log)
    checks += check_hygiene(repo_root, workbook_path)
    checks += self_test(repo_root, doc, registry, log)
    return checks


def render(checks) -> str:
    lines = ["检查ID | 判定 | 检查项 | 期望 | 实测 | 证据"]
    lines.append("--- | --- | --- | --- | --- | ---")
    for item in checks:
        lines.append(" | ".join([item.cid, "PASS" if item.ok else "FAIL", item.name, item.expected, item.actual, item.evidence]))
    failed = [item for item in checks if not item.ok]
    lines.append("")
    lines.append("合计 " + str(len(checks)) + " 项，通过 " + str(len(checks) - len(failed)) + " 项，失败 " + str(len(failed)) + " 项")
    return "\n".join(lines)
