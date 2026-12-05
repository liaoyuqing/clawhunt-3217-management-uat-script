"""一键校验：只读已有产物，重跑全部 AC 断言与交付卫生检查。

用法：
    python scripts/validate_uat.py
退出码：0 全部通过；4 存在失败项。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from uat_kit import validate  # noqa: E402

WORKBOOK = REPO_ROOT / "deliverables" / "management-uat-script-v1.0.xlsx"


def main() -> int:
    if not WORKBOOK.exists():
        print("缺少 Excel 产物，请先运行 python scripts/run_uat.py")
        return 4
    checks = validate.run_all(REPO_ROOT, WORKBOOK)
    print(validate.render(checks))
    failed = [item for item in checks if not item.ok]
    if failed:
        print("\n失败项：")
        for item in failed:
            print("  " + item.cid + " " + item.name + "：期望 " + item.expected + "，实测 " + item.actual)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
