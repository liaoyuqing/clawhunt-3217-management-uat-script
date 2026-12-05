"""生成交付用 Excel：封面说明 + 场景用例 + 只读检查点 + 虚构数据 + 执行记录 + 指标口径。"""
from __future__ import annotations

import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

TITLE_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FILL = PatternFill("solid", fgColor="2F5597")
BAND_FILL = PatternFill("solid", fgColor="EDF2FA")
PASS_FILL = PatternFill("solid", fgColor="E2EFDA")
FAIL_FILL = PatternFill("solid", fgColor="FCE4E4")
THIN = Side(style="thin", color="B4C6E7")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical="top")
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _title(ws, text, span):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=span)
    cell = ws.cell(row=1, column=1, value=text)
    cell.fill = TITLE_FILL
    cell.font = Font(size=14, bold=True, color="FFFFFF")
    cell.alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 28


def _header(ws, row, values):
    for index, value in enumerate(values, start=1):
        cell = ws.cell(row=row, column=index, value=value)
        cell.fill = HEADER_FILL
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = CENTER
        cell.border = BORDER
    ws.row_dimensions[row].height = 26


def _body(ws, row, values, band=False):
    for index, value in enumerate(values, start=1):
        cell = ws.cell(row=row, column=index, value=value)
        cell.alignment = WRAP
        cell.border = BORDER
        if band:
            cell.fill = BAND_FILL


def _widths(ws, widths):
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width


def _cover_sheet(ws, bundle, meta):
    log = bundle["log"]["meta"]
    _title(ws, "会员空间平台 · 管理层岗位 UAT 脚本（虚构数据）", 4)
    rows = [
        ("工单编号", "3217 · S4-UAT-007 · Stage iv 用户验收与兼容性测试"),
        ("脚本名称", "管理层岗位 UAT 脚本"),
        ("脚本版本", log["suite_version"]),
        ("覆盖岗位", "管理层（集团总经理、运营总监）；另用运营账号做只读反向对照"),
        ("目标系统", log["target"]),
        ("数据集", log["dataset"]),
        ("场景数", str(log["scenario_count"])),
        ("步骤数", str(log["step_count"])),
        ("执行人", log["executor"]),
        ("执行日期", log["executed_on"]),
        ("测试环境版本号", log["env_version"]),
        ("执行结果", "通过 " + str(log["passed_scenarios"]) + "/" + str(log["scenario_count"]) + " 个场景，"
                     + str(log["passed_steps"]) + "/" + str(log["step_count"]) + " 个步骤；失败 "
                     + str(log["failed_steps"]) + " 步"),
        ("数据合规", "全部为虚构数据：企业名、人名、会所名统一带「（虚构）」标识，无真实个人信息与企业信息"),
        ("证据入口", "evidence/uat-execution-log.json 与 evidence/explain/ 下逐场景原始请求响应"),
    ]
    start = 3
    for index, (key, value) in enumerate(rows):
        row = start + index
        ws.cell(row=row, column=1, value=key).font = Font(bold=True)
        ws.cell(row=row, column=1).alignment = WRAP
        ws.cell(row=row, column=1).border = BORDER
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=4)
        cell = ws.cell(row=row, column=2, value=value)
        cell.alignment = WRAP
        cell.border = BORDER
    guide_row = start + len(rows) + 1
    ws.cell(row=guide_row, column=1, value="执行说明").font = Font(bold=True, size=12)
    guide = [
        "1. 本脚本按场景 → 步骤两級组织：每条步骤给出操作与输入、预期结果、实际结果、失败长相与证据文件。",
        "2. 实际结果由 run_uat.py 逐步骤真实调用接口桩后回填，不是人工估计值；证据文件保存原始响应。",
        "3. 判据：步骤内每一项检查全部通过才算该步骤通过；场景内全部步骤通过才算该场景通过。",
        "4. 边界值同时覆盖接口层的 400/404/422 与「未结账月度」「覆盖之外」「写意图」等业务边界。",
        "5. 「管理层只读，不能修改业务数据」检查点单列在「03-只读检查点」页，并附运营账号反向对照。",
        "6. 换成被测环境联调时，设置环境变量 UAT_BASE_URL 指向已部署的驾驶舱服务，脚本按同一套场景复跑。",
        "7. 每轮执行须重新登记执行人、执行日期与测试环境版本号；本页与「05-执行记录」页保持一致。",
    ]
    for index, text in enumerate(guide):
        row = guide_row + 1 + index
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
        cell = ws.cell(row=row, column=1, value=text)
        cell.alignment = WRAP
    _widths(ws, [18, 46, 30, 30])


def _scenario_sheet(ws, bundle):
    _title(ws, "02 场景用例（场景 9 个，逐步骤记录预期/实际/证据）", 11)
    _header(ws, 2, ["场景ID", "场景名称", "模块", "前置条件", "步骤", "操作与输入", "预期结果", "实际结果", "失败长相", "证据", "结论"])
    results = {item["id"]: item for item in bundle["log"]["scenarios"]}
    row = 3
    band = False
    for scenario in bundle["scenarios_doc"]["scenarios"]:
        result = results[scenario["id"]]
        first_row = row
        for step in result["steps"]:
            values = [
                scenario["id"], scenario["title"], scenario["module"], scenario["preconditions"],
                step["no"], step["action"], step["expected"], step["actual"], step["failure_look"],
                "evidence/execution/" + scenario["id"] + ".json#step-" + str(step["no"]),
                "通过" if step["ok"] else "不通过",
            ]
            _body(ws, row, values, band=band)
            ws.cell(row=row, column=11).fill = PASS_FILL if step["ok"] else FAIL_FILL
            ws.cell(row=row, column=11).alignment = CENTER
            for column in (1, 2, 3, 4, 5):
                ws.cell(row=row, column=column).alignment = WRAP
            row += 1
        last_row = row - 1
        for column in (1, 2, 3, 4):
            if last_row > first_row:
                ws.merge_cells(start_row=first_row, start_column=column, end_row=last_row, end_column=column)
        band = not band
    _widths(ws, [9, 22, 14, 30, 6, 40, 40, 44, 34, 24, 8])
    ws.freeze_panes = "A3"


def _readonly_sheet(ws, bundle):
    _title(ws, "03 只读检查点：管理层只读，不能修改业务数据", 8)
    _header(ws, 2, ["检查点ID", "检查项", "角色", "场景/步骤", "期望结果", "实测结果", "证据", "结论"])
    scenario = next(item for item in bundle["scenarios_doc"]["scenarios"] if item.get("readonly_checkpoint"))
    result = next(item for item in bundle["log"]["scenarios"] if item["id"] == scenario["id"])
    steps = {step["no"]: step for step in result["steps"]}
    row = 3
    for checkpoint in scenario["checkpoints"]:
        step = steps[checkpoint["step"]]
        _body(ws, row, [
            checkpoint["id"], checkpoint["item"], "管理层 ACC-MGT-01" if checkpoint["id"] != "READONLY-08" else "运营 ACC-OPS-01",
            scenario["id"] + " / 步骤 " + str(checkpoint["step"]), checkpoint["expected"], step["actual"],
            "evidence/execution/" + scenario["id"] + ".json#step-" + str(checkpoint["step"]),
            "通过" if step["ok"] else "不通过",
        ])
        ws.cell(row=row, column=8).fill = PASS_FILL if step["ok"] else FAIL_FILL
        ws.cell(row=row, column=8).alignment = CENTER
        row += 1
    note_row = row + 1
    ws.merge_cells(start_row=note_row, start_column=1, end_row=note_row, end_column=8)
    ws.cell(row=note_row, column=1, value=(
        "结论：管理层账号对业务数据只读——权限声明无写权限、新建/修改/删除/批量导入四类写接口全部 403 READ_ONLY_ROLE、"
        "明细页 editable=false、拒绝记录可审计；同一条 PATCH 用运营账号执行返回 200，证明 403 由角色决定而非接口不可用。")).alignment = WRAP
    _widths(ws, [12, 30, 18, 14, 40, 52, 30, 8])
    ws.freeze_panes = "A3"


def _data_sheet(ws, bundle, repo_root):
    _title(ws, "04 虚构测试数据（企业名与人名统一带「（虚构）」标识）", 7)
    _header(ws, 2, ["类别", "编号", "名称/姓名", "属性一", "属性二", "属性三", "虚构标识"])
    registry = json.loads((Path(repo_root) / "uat" / "fixtures" / "registry.json").read_text(encoding="utf-8"))
    row = 3
    for site in registry["sites"]:
        _body(ws, row, ["会所", site["site_id"], site["name"], site["city"], "开业 " + site["opened"], "", "已标识"])
        row += 1
    for ent in registry["enterprises"]:
        _body(ws, row, ["会员企业", ent["ent_id"], ent["name"], ent["industry"], ent["tier"], "入会 " + ent["joined"], "已标识"])
        row += 1
    for person in registry["people"]:
        _body(ws, row, ["人员", person["person_id"], person["name"], person["post"], person["org"], person["kind"], "已标识"])
        row += 1
    for account in registry["accounts"]:
        _body(ws, row, ["测试账号", account["actor_id"], account["person"], account["post"], "角色 " + account["role"], account["note"], "已标识"])
        row += 1
    _widths(ws, [12, 14, 26, 20, 26, 26, 12])


def _record_sheet(ws, bundle):
    log = bundle["log"]["meta"]
    _title(ws, "05 执行记录（执行人、执行日期、测试环境版本号）", 10)
    _header(ws, 2, ["轮次", "执行人", "执行日期", "测试环境版本号", "场景数", "步骤数", "通过步骤", "失败步骤", "结论", "证据路径"])
    _body(ws, 3, [1, log["executor"], log["executed_on"], log["env_version"], log["scenario_count"],
                  log["step_count"], log["passed_steps"], log["failed_steps"],
                  "通过" if log["failed_steps"] == 0 else "不通过", "evidence/uat-execution-log.json"])
    ws.cell(row=3, column=9).fill = PASS_FILL if log["failed_steps"] == 0 else FAIL_FILL
    ws.cell(row=3, column=9).alignment = CENTER
    note_row = 5
    ws.merge_cells(start_row=note_row, start_column=1, end_row=note_row, end_column=10)
    ws.cell(row=note_row, column=1, value=(
        "复跑命令：python scripts/run_uat.py  （生成证据与本表）；python scripts/validate_uat.py （校验验收标准与交付卫生）。")).alignment = WRAP
    _widths(ws, [8, 34, 14, 46, 8, 8, 10, 10, 8, 30])


def _dictionary_sheet(ws, bundle, repo_root):
    _title(ws, "06 指标口径（判据依据）", 4)
    _header(ws, 2, ["指标编码", "名称", "单位", "口径说明"])
    metrics = json.loads((Path(repo_root) / "uat" / "fixtures" / "metrics.json").read_text(encoding="utf-8"))
    row = 3
    for item in metrics["metric_dictionary"]:
        _body(ws, row, [item["code"], item["label"], item["unit"], item["desc"]])
        row += 1
    reports = json.loads((Path(repo_root) / "uat" / "fixtures" / "reports.json").read_text(encoding="utf-8"))
    for code, label in reports["ai_quality_labels"].items():
        _body(ws, row, [code, label, "见名称", "AI 质量月报固定 8 项指标之一，数据截止日取当月最后一天"])
        row += 1
    _widths(ws, [26, 30, 10, 70])


def build_workbook(bundle, out_path: Path | str, repo_root: Path | str, sheet_names: dict | None = None) -> Path:
    names = sheet_names or {
        "cover": "01-封面与说明",
        "scenarios": "02-场景用例",
        "readonly": "03-只读检查点",
        "data": "04-虚构测试数据",
        "record": "05-执行记录",
        "dictionary": "06-指标口径",
    }
    workbook = Workbook()
    cover = workbook.active
    cover.title = names["cover"]
    _cover_sheet(cover, bundle, bundle["log"]["meta"])
    _scenario_sheet(workbook.create_sheet(names["scenarios"]), bundle)
    _readonly_sheet(workbook.create_sheet(names["readonly"]), bundle)
    _data_sheet(workbook.create_sheet(names["data"]), bundle, repo_root)
    _record_sheet(workbook.create_sheet(names["record"]), bundle)
    _dictionary_sheet(workbook.create_sheet(names["dictionary"]), bundle, repo_root)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(out_path)
    return out_path
