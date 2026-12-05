"""一键执行：跑完 9 个场景 → 写证据 → 生成 Excel → 自检并输出结果。

用法：
    python scripts/run_uat.py                # 进程内接口桩，离线可复跑
    python scripts/run_uat.py --out 路径.xlsx
    UAT_BASE_URL 指向已部署环境时改为真实 HTTP 联调
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import openpyxl  # noqa: E402

from uat_kit import __version__, excel, runner, validate  # noqa: E402

WORKBOOK = "deliverables/management-uat-script-v1.0.xlsx"
EXECUTOR = "AsterCode 自动化执行（run_uat.py，扮演管理层账号 ACC-MGT-01 陆承宇（虚构））"


def build_meta() -> dict:
    return {
        "executor": EXECUTOR,
        "executed_on": datetime.now().strftime("%Y-%m-%d"),
        "env_version": ("uat-kit " + __version__ + " / Python " + platform.python_version()
                        + " / openpyxl " + openpyxl.__version__ + " / 平台契约 v1.0（S3-DASH 接口桩）"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="管理层岗位 UAT 一键执行")
    parser.add_argument("--out", default=WORKBOOK, help="Excel 输出路径（相对仓库根目录）")
    args = parser.parse_args()

    bundle = runner.run_suite(REPO_ROOT, build_meta())
    log = runner.write_evidence(REPO_ROOT, bundle)
    workbook_path = REPO_ROOT / args.out
    excel.build_workbook(bundle, workbook_path, REPO_ROOT)

    lines = []
    meta = log["meta"]
    lines.append("场景执行结果")
    lines.append("=" * 78)
    for scenario in log["scenarios"]:
        lines.append("{:<7} {:<9} 步骤 {}/{}  {}{}".format(
            scenario["id"], "PASS" if scenario["ok"] else "FAIL",
            scenario["passed_steps"], scenario["total_steps"],
            scenario["title"], ""))
    lines.append("-" * 78)
    lines.append("场景 {} 个，步骤 {} 个，通过 {} 步，失败 {} 步，耗时 {} ms".format(
        meta["scenario_count"], meta["step_count"], meta["passed_steps"], meta["failed_steps"], meta["duration_ms"]))
    lines.append("执行人：" + meta["executor"])
    lines.append("执行日期：" + meta["executed_on"])
    lines.append("测试环境版本号：" + meta["env_version"])
    lines.append("Excel：" + args.out)
    lines.append("")

    checks = validate.run_all(REPO_ROOT, workbook_path)
    table = validate.render(checks)
    lines.append("验收标准与交付卫生校验")
    lines.append("=" * 78)
    lines.append(table)
    output = "\n".join(lines)
    print(output)

    (REPO_ROOT / "evidence" / "run-output.txt").write_text(output + "\n", encoding="utf-8")
    log_rows = ["AC | 状态项 | 期望值 | 实测值 | 证据文件"]
    ac_map = {"AC1": "场景不少于 7 个", "AC2": "管理层只读检查点", "AC3": "全部虚构数据"}
    for item in checks:
        ac = item.cid.split("-")[0]
        if ac in ("NEG",):
            ac = "自检"
        elif ac == "REC":
            ac = "执行记录"
        elif ac == "SUITE":
            ac = "执行结果"
        elif ac == "HYG":
            ac = "交付卫生"
        log_rows.append(" | ".join([ac, item.cid + " " + item.name, item.expected, item.actual, item.evidence]))
    (REPO_ROOT / "evidence" / "ac-check.log").write_text("\n".join(log_rows) + "\n", encoding="utf-8")

    failed = [item for item in checks if not item.ok]
    if failed:
        print("\n失败项：")
        for item in failed:
            print("  " + item.cid + " " + item.name + "：期望 " + item.expected + "，实测 " + item.actual)
        return 4
    print("\n全部检查通过：AC1/AC2/AC3 与交付卫生、反向对照均为 PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
