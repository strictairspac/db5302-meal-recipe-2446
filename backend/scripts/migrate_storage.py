"""存法迁移运维脚本（容器内执行，直接连生产 MySQL）。

用法：
    python -m scripts.migrate_storage status      # 查看当前存法与回填覆盖
    python -m scripts.migrate_storage backfill    # 幂等回填全部历史档案，可安全重跑
    python -m scripts.migrate_storage verify      # 两种存法全量核对配方路径与包数
    python -m scripts.migrate_storage switch dual # 进入双写
    python -m scripts.migrate_storage switch new  # 核对一致后停用旧数据
    python -m scripts.migrate_storage switch legacy  # 试切换失败退回旧存法

回填按档案逐个提交，中断后重跑会跳过已入库档案，同一档案不重复入库。
"""

import sys

from src.config.settings import engine
from src.models.tables import schema
from src.services import storage, workflow
from src.services.domain import solve


def print_status():
    with engine.connect() as conn:
        mode = storage.get_mode(conn)
        cover = storage.coverage(conn)
    print(f"存法模式：{mode.value}")
    print(f"档案总数：{cover['total_cases']}，已拆分：{cover['archived_cases']}，"
          f"待回填：{cover['pending_cases']}")


def do_backfill():
    schema.create_all(engine)
    result = workflow.run_backfill('cli')
    print(f"本次新拆 {len(result['migrated'])} 份：{result['migrated']}")
    print(f"跳过已入库 {len(result['skipped'])} 份，累计覆盖 "
          f"{result['after']['archived_cases']}/{result['after']['total_cases']}")


def do_verify():
    outcome = workflow.verify_all('cli', solve)
    print(f"核对档案数：{outcome['checked_cases']}，结果："
          f"{'全部一致' if outcome['matched'] else '存在差异'}")
    for item in outcome['details']:
        flag = '一致' if item['matched'] else '不一致'
        print(f"  档案 {item['case_id']} 《{item['title']}》：{flag}"
              f"（路径 {item['path_count']} 条，原料 {item['pack_count']} 种）")
        for mismatch in item['mismatches']:
            print(f"    差异类型 {mismatch['kind']}: {mismatch}")
    if not outcome['matched']:
        sys.exit(1)


def do_switch(target):
    result = workflow.switch_mode(target, 'cli')
    print(f"存法已切换：{result['previous']} -> {result['current']}")


def main(argv):
    schema.create_all(engine)
    command = argv[0] if argv else 'status'
    if command == 'status':
        print_status()
    elif command == 'backfill':
        do_backfill()
    elif command == 'verify':
        do_verify()
    elif command == 'switch' and len(argv) == 2:
        do_switch(argv[1])
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == '__main__':
    main(sys.argv[1:])
