"""存法迁移的本地验证（SQLite 内存库，不依赖 MySQL/Redis）。

生产展算（domain.solve 的递归 CTE）是 MySQL 方言，这里用一份等价的纯 Python
展开器作为 solve 替身，重点验证：拆分明细重构出的输入与旧 JSON 算出完全一致的
配方路径和包数；回填幂等；队列按提交时快照展算；模式可回退。
"""

import os
import sys
from copy import deepcopy
from decimal import Decimal, ROUND_CEILING

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
os.environ.setdefault('AUTH_KEY', 'test-key')
# 测试用 SQLite：覆盖 settings 里默认的 PostgreSQL/MySQL 连接参数。
os.environ['DB_DRIVER'] = 'sqlite'
os.environ['DB_HOST'] = ''
os.environ['DB_NAME'] = ':memory:'
os.environ['DB_USER'] = ''
os.environ['DB_PASSWORD'] = ''

from sqlalchemy import create_engine, select  # noqa: E402

from src.constants.workflow import StorageMode  # noqa: E402
from src.models.tables import (cases, menu_archives, menu_lines, recipes,  # noqa: E402
                               ingredients, components, runs, schema)
from src.services import storage, workflow  # noqa: E402
from src.services.domain import SPEC  # noqa: E402


class FakeCache:
    def lpush(self, *args):
        return 1

    def ltrim(self, *args):
        return True


def setup():
    engine = create_engine('sqlite:///:memory:')
    schema.create_all(engine)
    workflow.engine = engine
    workflow.cache = FakeCache()
    storage_module = sys.modules['src.services.workflow'].storage
    return engine, storage_module


def pure_solve(payload, engine, conn=None):
    """与 domain.solve 同口径的纯 Python 展算，供核对测试比较。"""
    nodes = {r['recipe']: r for r in payload['recipes']}
    nodes.update({r['ingredient']: r for r in payload['ingredients']})
    edges = {(c['parent'], c['component']): Decimal(str(c['qty']))
             for c in payload['components']}
    ingredient_codes = {r['ingredient'] for r in payload['ingredients']}
    blocked, material_paths = set(), []

    def walk(line, code, path, factors, qty, depth):
        children = [(child, ratio) for (parent, child), ratio in edges.items()
                    if parent == code]
        if code in path[:-1]:
            blocked.add(line)
            material_paths.append((line, code, path, factors, qty, '冻结，未计入'))
            return
        if not children:
            if code in ingredient_codes:
                material_paths.append((line, code, path, factors, qty,
                                       '冻结，未计入' if line in blocked else '已计入'))
            else:
                blocked.add(line)
            return
        if depth >= 8:
            blocked.add(line)
            return
        for child, ratio in children:
            walk(line, child, path + [child], factors + [ratio], qty * ratio, depth + 1)

    for item in payload['menu']:
        code = item['recipe']
        walk(item['line'], code, [code], [Decimal(item['servings'])],
             Decimal(item['servings']), 0)

    totals = {}
    for line, code, path, factors, qty, flag in material_paths:
        if line in blocked or flag.startswith('冻结'):
            continue
        totals.setdefault(code, []).append(qty)
    purchase, path_rows = [], []
    for line, code, path, factors, qty, flag in material_paths:
        path_rows.append({'菜单行': line, '原料编号': code,
                          '配方路径': ' → '.join(path),
                          '路径算式': ' × '.join(str(f) for f in factors),
                          '路径用量': str(qty), '采购口径': flag})
    for code, quantities in sorted(totals.items()):
        gross = sum(quantities, Decimal(0))
        node = nodes[code]
        stock, pack = Decimal(str(node['stock'])), Decimal(str(node['pack']))
        shortage = max(gross - stock, Decimal(0))
        packages = int((shortage / pack).to_integral_value(rounding=ROUND_CEILING))
        purchase.append({'原料编号': code, '需求量': str(gross), '缺口': str(shortage),
                         '建议包数': str(packages),
                         '建议采购量': str(packages * pack)})
    return {'sections': [
        {'title': storage.PURCHASE_TITLE, 'rows': purchase},
        {'title': storage.PATH_TITLE, 'rows': path_rows}]}


def assert_equal(actual, expected, message):
    assert actual == expected, f'{message}: {actual!r} != {expected!r}'


def test_mode_default_and_transitions():
    engine, _ = setup()
    with engine.connect() as conn:
        assert_equal(storage.get_mode(conn), StorageMode.LEGACY, '默认应为旧存法')
        storage.set_mode(conn, StorageMode.DUAL, 'reviewer')
        assert_equal(storage.get_mode(conn), StorageMode.DUAL, '应进入双写')
        storage.set_mode(conn, StorageMode.LEGACY, 'reviewer')
        assert_equal(storage.get_mode(conn), StorageMode.LEGACY, '试切换失败应可退回旧存法')
        storage.set_mode(conn, StorageMode.DUAL, 'reviewer')
        storage.set_mode(conn, StorageMode.NEW, 'reviewer')
        assert_equal(storage.get_mode(conn), StorageMode.NEW, '核对一致后停用旧数据')
        storage.set_mode(conn, StorageMode.LEGACY, 'reviewer')
        try:
            storage.set_mode(conn, StorageMode.NEW, 'reviewer')
        except ValueError:
            pass
        else:
            raise AssertionError('legacy 不允许直接跳到 new（需先 dual 回填核对）')
    print('ok 模式默认值、推进与回退')


def test_archive_roundtrip_and_idempotency():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    with engine.begin() as conn:
        case_id = conn.execute(cases.insert().values(
            slug='a', title='t', payload=payload, author='o', created_at='now')).inserted_primary_key[0]
        assert storage.save_archive(conn, case_id, payload) is True, '首次写入应生效'
        assert storage.save_archive(conn, case_id, payload) is False, '重复写入必须幂等跳过'
        rebuilt = storage.load_archive(conn, case_id)
    assert_equal(rebuilt, payload, '拆分表重构输入须与旧 JSON 完全一致')
    with engine.connect() as conn:
        assert conn.execute(select(menu_lines)).all().__len__() == len(payload['menu'])
        assert conn.execute(select(recipes)).all().__len__() == len(payload['recipes'])
        assert conn.execute(select(ingredients)).all().__len__() == len(payload['ingredients'])
        assert conn.execute(select(components)).all().__len__() == len(payload['components'])
    print('ok 拆分写入、重构一致与幂等')


def test_backfill_restart_does_not_duplicate():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    with engine.begin() as conn:
        ids = [conn.execute(cases.insert().values(
            slug=f's{i}', title=f't{i}', payload=payload, author='o',
            created_at='now')).inserted_primary_key[0] for i in range(3)]
        storage.save_archive(conn, ids[0], payload)  # 模拟中断前已完成一个档案
    first = workflow.run_backfill('operator')
    assert_equal(sorted(first['migrated']), sorted(ids[1:]), '首次回填剩余档案')
    assert_equal(first['skipped'], [ids[0]], '已回填档案应跳过')
    second = workflow.run_backfill('operator')
    assert_equal(second['migrated'], [], '中断重跑不得重复入库')
    assert_equal(len(second['skipped']), 3, '重跑时全部跳过')
    with engine.connect() as conn:
        assert conn.execute(select(menu_archives)).all().__len__() == 3
        # 每个档案的明细行数正确且没有重复行。
        for case_id in ids:
            assert conn.execute(select(menu_lines).where(
                menu_lines.c.case_id == case_id)).all().__len__() == len(payload['menu'])
    print('ok 回填中断重跑幂等')


def test_backfill_crash_keeps_committed_archives():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    with engine.begin() as conn:
        ids = [conn.execute(cases.insert().values(
            slug=f'c{i}', title=f't{i}', payload=payload, author='o',
            created_at='now')).inserted_primary_key[0] for i in range(3)]
    original = storage.save_archive
    call_count = {'n': 0}

    def flaky_save(conn, case_id, payload):
        call_count['n'] += 1
        if call_count['n'] == 2:
            raise RuntimeError('模拟迁移进程在第二个档案处中断')
        return original(conn, case_id, payload)

    storage.save_archive = flaky_save
    try:
        try:
            storage.backfill(engine)
        except RuntimeError:
            pass
        else:
            raise AssertionError('中断异常应向上抛出')
    finally:
        storage.save_archive = original
    with engine.connect() as conn:
        committed = sorted(row.case_id for row in conn.execute(select(menu_archives.c.case_id)))
    assert_equal(committed, [ids[0]], '只有崩溃前已提交的第一个档案落库')
    # 重跑：第一个跳过，后两个补齐，总数恰好三份、无重复。
    rerun = storage.backfill(engine)
    assert_equal(sorted(rerun['migrated']), sorted(ids[1:]), '重跑补齐未完成档案')
    with engine.connect() as conn:
        assert conn.execute(select(menu_archives)).all().__len__() == 3
        for case_id in ids:
            assert conn.execute(select(components).where(
                components.c.case_id == case_id)).all().__len__() == len(payload['components'])
    print('ok 逐档案独立提交，崩溃重跑不重复不遗漏')


def test_ensure_schema_adds_snapshot_columns_to_legacy_table():
    # 模拟旧实例：business_runs 只有迁移前的列，没有快照列。
    from sqlalchemy import text
    from src.models.upgrade import ensure_schema
    engine = create_engine('sqlite:///:memory:')
    with engine.begin() as conn:
        conn.execute(text(
            'CREATE TABLE business_runs (id INTEGER PRIMARY KEY, case_id INTEGER, '
            "status VARCHAR(20), owner VARCHAR(40), attempt_token VARCHAR(36), "
            "started_at VARCHAR(32), finished_at VARCHAR(32), "
            "created_at VARCHAR(32), error TEXT)"))
        conn.execute(text(
            "INSERT INTO business_runs (id, status, owner, created_at) "
            "VALUES (1, 'queued', 'operator', 'now')"))
    added = ensure_schema(engine)
    assert_equal(sorted(added), ['input_snapshot', 'input_source'], '应补齐两列')
    # 历史行的新列为空，claim 回退读旧 JSON，且再次执行不重复加列。
    assert ensure_schema(engine) == [], '升级须幂等'
    with engine.connect() as conn:
        row = conn.execute(text(
            'SELECT input_snapshot, input_source FROM business_runs WHERE id=1')).one()
        assert row == (None, None), '历史任务快照列应为空，走兼容回退'
    print('ok 旧表结构启动期幂等补列')


def test_dual_write_on_create_and_legacy_mode_skips_tables():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    workflow.make_case('旧模式档案', payload, 'operator')
    with engine.connect() as conn:
        assert conn.execute(select(menu_archives)).all().__len__() == 0, 'legacy 不写明细表'
    workflow.switch_mode(StorageMode.DUAL, 'reviewer')
    created = workflow.make_case('双写档案', payload, 'operator')
    with engine.connect() as conn:
        assert storage.archive_exists(conn, created['id']), 'dual 录档须双写明细'
        legacy = conn.execute(select(cases.c.payload).where(
            cases.c.id == created['id'])).scalar_one()
        assert_equal(legacy, payload, '双写期旧 JSON 保留以便回退与核对')
    print('ok 录档按模式决定是否双写')


def test_snapshot_freezes_submit_time_input():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    # dual 期录档并入队，快照来自旧 JSON。
    workflow.switch_mode(StorageMode.DUAL, 'reviewer')
    case = workflow.make_case('快照档案', payload, 'operator')
    run = workflow.enqueue(case['id'], 'operator')
    with engine.begin() as conn:
        row = conn.execute(select(runs).where(runs.c.id == run['id'])).mappings().one()
        assert_equal(row['input_source'], 'legacy', 'dual 期快照来源应为 legacy')
        assert row['input_snapshot'] is not None, '入队必须固化输入快照'
    # 停用旧数据后领取，仍按提交时快照展算，不再读 cases.payload。
    workflow.switch_mode(StorageMode.NEW, 'reviewer')
    job = workflow.claim()
    assert job is not None, '排队任务应可领取'
    _, _, claimed_payload = job
    assert_equal(claimed_payload, payload, '停用旧数据后仍按提交时输入展算')
    print('ok 入队快照与停用旧数据后的领取')


def test_new_mode_enqueue_reads_split_tables():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    workflow.switch_mode(StorageMode.DUAL, 'reviewer')
    case = workflow.make_case('新存法档案', payload, 'operator')
    workflow.switch_mode(StorageMode.NEW, 'reviewer')
    run = workflow.enqueue(case['id'], 'operator')
    with engine.begin() as conn:
        row = conn.execute(select(runs).where(runs.c.id == run['id'])).mappings().one()
        assert_equal(row['input_source'], 'new', 'new 期快照应来自拆分明细')
        assert_equal(row['input_snapshot'], payload, '拆分明细重构输入须一致')
    # 回退旧存法后，原编号档案照常查到。
    workflow.switch_mode(StorageMode.LEGACY, 'reviewer')
    listed = workflow.recent(cases)
    assert any(item['id'] == case['id'] for item in listed), '回退后原编号档案须仍可查'
    print('ok 新存法快照与回退后查档')


def test_case_created_in_new_mode_survives_rollback():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    # 走到 new，期间在新存法下录一份新档。
    workflow.switch_mode(StorageMode.DUAL, 'reviewer')
    workflow.switch_mode(StorageMode.NEW, 'reviewer')
    created = workflow.make_case('试用期新档', payload, 'operator')
    new_id = created['id']
    with engine.connect() as conn:
        assert storage.archive_exists(conn, new_id), 'new 期录档须落拆分明细'
    # 试切换失败退回旧存法：新档按原编号可查，且仍能入队、按旧 JSON 展算。
    workflow.switch_mode(StorageMode.LEGACY, 'reviewer')
    listed = workflow.recent(cases)
    match = next((row for row in listed if row['id'] == new_id), None)
    assert match is not None and match['payload'] == payload, '回退后新档按原编号可查且输入完整'
    run = workflow.enqueue(new_id, 'operator')
    assert_equal(run['input_source'], 'legacy', '回退后入队走旧存法口径')
    job = workflow.claim()
    assert job is not None and job[0] == run['id'] and job[2] == payload, \
        '回退后新档仍可领取并按原输入展算'
    print('ok 试用期新档回退后按原编号查到并展算')


def test_legacy_queued_run_without_snapshot_uses_payload():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    case = workflow.make_case('历史档案', payload, 'operator')  # legacy 模式
    with engine.begin() as conn:
        run_id = conn.execute(runs.insert().values(
            case_id=case['id'], status='queued', owner='operator',
            created_at='now')).inserted_primary_key[0]
    job = workflow.claim()
    assert job[0] == run_id and job[2] == payload, '无快照的历史任务回退读旧 JSON'
    print('ok 切换前排队任务的兼容领取')


def test_compare_reports_and_parity():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    workflow.switch_mode(StorageMode.DUAL, 'reviewer')
    case = workflow.make_case('核对档案', payload, 'operator')
    with engine.connect() as conn:
        outcome = workflow.verify_case(conn, case['id'], pure_solve)
    assert outcome['matched'] and outcome['path_equal'] and outcome['pack_equal'], \
        '两种存法的路径与包数必须一致'
    all_outcome = workflow.verify_all('reviewer', pure_solve)
    assert all_outcome['matched'] and all_outcome['checked_cases'] == 1
    # 制造一份包数不一致的报告，确认差异能被识别。
    good = pure_solve(payload, engine)
    bad = deepcopy(good)
    for section in bad['sections']:
        if section['title'] == storage.PURCHASE_TITLE and section['rows']:
            section['rows'][0]['建议包数'] = '999'
    diff = storage.compare_reports(good, bad)
    assert not diff['pack_equal'] and diff['path_equal'], '应只报包数差异'
    print('ok 双存路径与包数核对及差异识别')


def test_full_roundtrip_expansion_equivalence():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    with engine.begin() as conn:
        case_id = conn.execute(cases.insert().values(
            slug='r', title='t', payload=payload, author='o',
            created_at='now')).inserted_primary_key[0]
        storage.save_archive(conn, case_id, payload)
        rebuilt = storage.load_archive(conn, case_id)
    legacy_report = pure_solve(payload, engine)
    new_report = pure_solve(rebuilt, engine)
    comparison = storage.compare_reports(legacy_report, new_report)
    assert comparison['matched'], f'展算结果不一致: {comparison["mismatches"]}'
    assert comparison['path_count'] > 0 and comparison['pack_count'] > 0
    print(f'ok 端到端展算等价（路径 {comparison["path_count"]} 条，原料 {comparison["pack_count"]} 种）')


def test_verify_rejects_unarchived_case():
    engine, _ = setup()
    payload = deepcopy(SPEC['sample'])
    case = workflow.make_case('未回填档案', payload, 'operator')
    try:
        with engine.connect() as conn:
            workflow.verify_case(conn, case['id'], pure_solve)
    except Exception as exc:
        assert '尚未回填' in str(exc)
    else:
        raise AssertionError('未回填档案不应允许核对')
    print('ok 未回填档案禁止核对')


if __name__ == '__main__':
    test_mode_default_and_transitions()
    test_archive_roundtrip_and_idempotency()
    test_backfill_restart_does_not_duplicate()
    test_dual_write_on_create_and_legacy_mode_skips_tables()
    test_snapshot_freezes_submit_time_input()
    test_new_mode_enqueue_reads_split_tables()
    test_case_created_in_new_mode_survives_rollback()
    test_legacy_queued_run_without_snapshot_uses_payload()
    test_compare_reports_and_parity()
    test_full_roundtrip_expansion_equivalence()
    test_verify_rejects_unarchived_case()
    test_backfill_crash_keeps_committed_archives()
    test_ensure_schema_adds_snapshot_columns_to_legacy_table()
    print('\n全部迁移测试通过。')
