"""交付卫生扫描：密钥、本机地址、占位串、疑似真实身份信息。"""
from __future__ import annotations

import json
import re
from pathlib import Path

TEXT_SUFFIXES = {".py", ".md", ".json", ".csv", ".txt", ".toml", ".cfg", ".ini", ".yml", ".yaml"}
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", "node_modules"}
# 词表文件与扫描器自身包含检测词，按路径排除，避免自我命中
SKIP_FILES = {"uat/hygiene-rules.json"}


def load_rules(repo_root: Path | str):
    path = Path(repo_root) / "uat" / "hygiene-rules.json"
    return json.loads(path.read_text(encoding="utf-8"))["banned"]


def xlsx_texts(path: Path | str):
    from openpyxl import load_workbook
    workbook = load_workbook(filename=path, read_only=True, data_only=True)
    out = []
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows(values_only=True):
            for value in row:
                if value is None:
                    continue
                out.append(str(value))
    workbook.close()
    return out


def iter_repo_texts(repo_root: Path | str, workbook_path: Path | str | None = None):
    repo_root = Path(repo_root)
    for path in sorted(repo_root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.relative_to(repo_root).as_posix() in SKIP_FILES:
            continue
        yield path.relative_to(repo_root).as_posix(), path.read_text(encoding="utf-8", errors="replace")
    if workbook_path is not None and Path(workbook_path).exists():
        for index, text in enumerate(xlsx_texts(workbook_path)):
            yield "deliverables/management-uat-script-v1.0.xlsx#cell-" + str(index), text


def scan(repo_root: Path | str, workbook_path: Path | str | None = None, rules=None) -> list:
    rules = rules or load_rules(repo_root)
    compiled = [(rule["id"], re.compile(rule["pattern"]), rule["why"]) for rule in rules]
    findings = []
    for where, text in iter_repo_texts(repo_root, workbook_path):
        for rule_id, pattern, why in compiled:
            for match in pattern.finditer(text):
                findings.append({"rule": rule_id, "why": why, "where": where,
                                 "at": match.start(), "matched_len": len(match.group(0))})
                break
    return findings


def summarise(findings) -> str:
    if not findings:
        return "0 findings"
    counts = {}
    for item in findings:
        counts[item["rule"]] = counts.get(item["rule"], 0) + 1
    return "；".join(rule + " × " + str(count) for rule, count in sorted(counts.items()))
