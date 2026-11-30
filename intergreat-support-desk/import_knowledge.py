"""Import sanitized product listings and knowledge using the local workbench database."""

import argparse
import json
from pathlib import Path

from store import Store, StoreError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="Target workbench SQLite database path.")
    parser.add_argument("snapshots", nargs="+", type=Path, help="Validated product and knowledge JSON files.")
    args = parser.parse_args()
    snapshot = {"products": [], "entries": []}
    try:
        for path in args.snapshots:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise StoreError("导入文件须包含商品和知识条目列表。")
            for field in snapshot:
                rows = data.get(field, [])
                if not isinstance(rows, list):
                    raise StoreError("导入文件须包含商品和知识条目列表。")
                snapshot[field].extend(rows)
        result = Store(args.db).import_knowledge(snapshot)
    except (OSError, UnicodeError, json.JSONDecodeError):
        parser.exit(1, "无法读取知识快照或工作台数据库。\n")
    except StoreError as error:
        parser.exit(1, f"导入失败。{error}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
