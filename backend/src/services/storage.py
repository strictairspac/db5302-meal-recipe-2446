"""两种存法的读写、迁移回填与展算核对。

旧存法：整份业务输入放在 ``business_cases.payload`` 一个 JSON 里。
新存法：菜单行、配方、原料、投料关系拆到四张明细表，加一张档案头表。

迁移期间三态推进（见 constants.workflow.StorageMode）：
``legacy`` → ``dual`` → ``new``，任一状态都可退回 ``legacy``。
"""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.constants.workflow import STORAGE_TRANSITIONS, StorageMode
from src.models.tables import (app_settings, cases, components, ingredients,
                               menu_archives, menu_lines, recipes)
from src.utils.time import utc_time

MODE_KEY = 'storage_mode'

# 展算报告各分区的标题，与 services.domain.solve 的输出保持一致。
PURCHASE_TITLE = '采购备料单（已核菜单行）'
PATH_TITLE = '原料用量路径'


def get_mode(conn):
    """读取当前存法；未配置时默认旧存法，保证升级前后行为不变。"""
    row = conn.execute(select(app_settings.c.setting_value)
                       .where(app_settings.c.setting_key == MODE_KEY)).first()
    if row is None:
        return StorageMode.LEGACY
    return StorageMode(row[0])


def set_mode(conn, target, actor):
    current = get_mode(conn)
    target = StorageMode(target)
    if target == current:
        return current
    if target not in STORAGE_TRANSITIONS[current]:
        raise ValueError(f'不允许从 {current.value} 直接切换到 {target.value}。')
    conn.execute(app_settings.delete().where(app_settings.c.setting_key == MODE_KEY))
    conn.execute(app_settings.insert().values(setting_key=MODE_KEY,
                 setting_value=target.value, updated_by=actor, updated_at=utc_time()))
    return target


def _number(value):
    """拆表以文本保存精确十进制，读取时还原成 JSON 数值（整数还原为 int）。"""
    text = str(value)
    return float(text) if '.' in text else int(text)


def archive_exists(conn, case_id):
    return conn.execute(select(menu_archives.c.id)
                        .where(menu_archives.c.case_id == case_id)).first() is not None


def save_archive(conn, case_id, payload):
    """把一份档案幂等写入拆分明细。

    档案按 case_id 只写一次：重复调用（迁移中断重跑、双写重试）直接跳过，
    唯一约束是最后一道防线，保证同一档案不重复入库。
    返回 True 表示本次实际写入，False 表示已存在而跳过。
    """
    if archive_exists(conn, case_id):
        return False
    now = utc_time()
    conn.execute(menu_archives.insert().values(
        case_id=case_id, batch_name=str(payload['batch']), created_at=now))
    conn.execute(menu_lines.insert(), [
        {'case_id': case_id, 'line_code': row['line'],
         'recipe_code': row['recipe'], 'servings': int(row['servings'])}
        for row in payload['menu']])
    conn.execute(recipes.insert(), [
        {'case_id': case_id, 'recipe_code': row['recipe'],
         'name': row['name'], 'unit': row['unit']}
        for row in payload['recipes']])
    conn.execute(ingredients.insert(), [
        {'case_id': case_id, 'ingredient_code': row['ingredient'],
         'name': row['name'], 'unit': row['unit'],
         'stock': str(row['stock']), 'pack_size': str(row['pack'])}
        for row in payload['ingredients']])
    conn.execute(components.insert(), [
        {'case_id': case_id, 'parent_code': row['parent'],
         'component_code': row['component'], 'qty': str(row['qty'])}
        for row in payload['components']])
    return True


def load_archive(conn, case_id):
    """从拆分明细重构出与旧存法同构的展算输入。"""
    header = conn.execute(select(menu_archives).where(
        menu_archives.c.case_id == case_id)).mappings().first()
    if header is None:
        raise LookupError(case_id)
    menu = [
        {'line': row.line_code, 'recipe': row.recipe_code, 'servings': row.servings}
        for row in conn.execute(select(menu_lines).where(menu_lines.c.case_id == case_id)
                                .order_by(menu_lines.c.id))]
    recipe_rows = [
        {'recipe': row.recipe_code, 'name': row.name, 'unit': row.unit}
        for row in conn.execute(select(recipes).where(recipes.c.case_id == case_id)
                                .order_by(recipes.c.id))]
    ingredient_rows = [
        {'ingredient': row.ingredient_code, 'name': row.name, 'unit': row.unit,
         'stock': _number(row.stock), 'pack': _number(row.pack_size)}
        for row in conn.execute(select(ingredients).where(ingredients.c.case_id == case_id)
                                .order_by(ingredients.c.id))]
    component_rows = [
        {'parent': row.parent_code, 'component': row.component_code,
         'qty': _number(row.qty)}
        for row in conn.execute(select(components).where(components.c.case_id == case_id)
                                .order_by(components.c.id))]
    return {'batch': header['batch_name'], 'menu': menu, 'recipes': recipe_rows,
            'ingredients': ingredient_rows, 'components': component_rows}


def backfill(engine):
    """把旧表中的档案逐个回填到拆分明细，每个档案独立事务提交。

    进程在中途崩溃时，已提交的档案持久化、未处理的档案留下次继续；
    重跑时已提交档案被幂等检查跳过，唯一约束再兜一道并发竞态，
    保证同一档案不重复入库。
    """
    migrated, skipped = [], []
    with engine.connect() as conn:
        case_ids = [row.id for row in conn.execute(select(cases.c.id).order_by(cases.c.id))]
    for case_id in case_ids:
        with engine.begin() as conn:
            if archive_exists(conn, case_id):
                skipped.append(case_id)
                continue
            payload = conn.execute(
                select(cases.c.payload).where(cases.c.id == case_id)).scalar_one()
            try:
                save_archive(conn, case_id, payload)
            except IntegrityError:
                # 另一个回填进程已写入该档案：本事务回滚并按跳过处理。
                skipped.append(case_id)
                continue
        migrated.append(case_id)
    with engine.connect() as conn:
        cover = coverage(conn)
    return {'migrated': migrated, 'skipped': skipped, **cover}


def _section(report, title):
    for section in report['sections']:
        if section['title'] == title:
            return section['rows']
    return []


def path_signature(report):
    """配方路径核对口径：菜单行、原料、完整路径、连乘算式与路径用量逐项可比。"""
    return sorted(
        (row['菜单行'], row['原料编号'], row['配方路径'], row['路径算式'],
         row['路径用量'], row['采购口径'])
        for row in _section(report, PATH_TITLE))


def pack_signature(report):
    """包数核对口径：每种原料的需求、缺口、建议包数与采购量。"""
    return sorted(
        (row['原料编号'], row['需求量'], row['缺口'],
         row['建议包数'], row['建议采购量'])
        for row in _section(report, PURCHASE_TITLE))


def compare_reports(legacy_report, new_report):
    """比对两种存法算出的配方路径和包数，返回差异明细。"""
    legacy_paths, new_paths = path_signature(legacy_report), path_signature(new_report)
    legacy_packs, new_packs = pack_signature(legacy_report), pack_signature(new_report)
    mismatches = []
    if legacy_paths != new_paths:
        only_legacy = sorted(set(legacy_paths) - set(new_paths))
        only_new = sorted(set(new_paths) - set(legacy_paths))
        mismatches.append({'kind': 'path', 'only_in_legacy': only_legacy[:5],
                           'only_in_new': only_new[:5]})
    if legacy_packs != new_packs:
        only_legacy = sorted(set(legacy_packs) - set(new_packs))
        only_new = sorted(set(new_packs) - set(legacy_packs))
        mismatches.append({'kind': 'pack', 'only_in_legacy': only_legacy[:5],
                           'only_in_new': only_new[:5]})
    return {
        'path_equal': legacy_paths == new_paths,
        'pack_equal': legacy_packs == new_packs,
        'path_count': len(legacy_paths),
        'pack_count': len(legacy_packs),
        'matched': not mismatches,
        'mismatches': mismatches,
    }


def coverage(conn):
    total = conn.execute(select(cases.c.id)).all()
    archived = conn.execute(select(menu_archives.c.case_id)).all()
    return {'total_cases': len(total), 'archived_cases': len(archived),
            'pending_cases': len(total) - len(archived)}


def coverage_engine(engine):
    with engine.connect() as conn:
        return coverage(conn)
