import hashlib
import uuid

from fastapi import HTTPException
from sqlalchemy import and_, or_, select

from src.config.settings import cache, engine
from src.constants.workflow import Status, StorageMode
from src.models.tables import audit, cases, evidence, runs
from src.services import domain, storage
from src.utils.encoding import canonical
from src.utils.time import utc_time


def log(conn, actor, action, reference):
    conn.execute(audit.insert().values(actor=actor, action=action, reference=str(reference), created_at=utc_time()))


def recent(table):
    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(select(table).order_by(table.c.id.desc()).limit(100)).mappings()]


def found(conn, table, identity):
    row = conn.execute(select(table).where(table.c.id == identity)).mappings().first()
    if row is None:
        raise HTTPException(404, '找不到该记录')
    return dict(row)


def current_mode():
    with engine.connect() as conn:
        return storage.get_mode(conn)


def make_case(title, payload, actor):
    title = title.strip()
    if not title:
        raise HTTPException(422, '档案名称不能为空')
    try:
        if len(canonical(payload)) > 512 * 1024:
            raise ValueError('业务输入超过 512 KiB')
        if callable(getattr(domain, 'validate', None)):
            domain.validate(payload)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from None
    with engine.begin() as conn:
        result = conn.execute(cases.insert().values(slug=uuid.uuid4().hex, title=title,
                            payload=payload, author=actor, created_at=utc_time()))
        case_id = result.inserted_primary_key[0]
        mode = storage.get_mode(conn)
        # 双写期与新存法期，录档同时落拆分明细；旧 JSON 在双写期保留用于核对与回退。
        if mode in (StorageMode.DUAL, StorageMode.NEW):
            storage.save_archive(conn, case_id, payload)
        log(conn, actor, 'create_case', case_id)
        return found(conn, cases, case_id)


def _snapshot_for(conn, case_id):
    """按当前存法固化入队输入，并标注来源。"""
    mode = storage.get_mode(conn)
    case = found(conn, cases, case_id)
    if mode == StorageMode.NEW:
        # 停用旧数据后只信拆分明细。
        payload = storage.load_archive(conn, case_id)
        source = StorageMode.NEW.value
    else:
        # legacy 与 dual 都以提交时的旧 JSON 输入为准，双写明细供事后核对。
        payload = case['payload']
        source = StorageMode.LEGACY.value
    return payload, source


def enqueue(case_id, actor):
    with engine.begin() as conn:
        found(conn, cases, case_id)
        payload, source = _snapshot_for(conn, case_id)
        run_id = conn.execute(runs.insert().values(case_id=case_id, status=Status.QUEUED,
                              owner=actor, input_snapshot=payload, input_source=source,
                              created_at=utc_time())).inserted_primary_key[0]
        log(conn, actor, 'enqueue', run_id)
        result = found(conn, runs, run_id)
    try:
        cache.lpush('worker:wake', 'queued')
        cache.ltrim('worker:wake', 0, 99)
    except Exception:
        # The durable database queue is polled even if Redis is temporarily unavailable.
        pass
    return result


def claim():
    ready = or_(runs.c.status == Status.QUEUED,
                and_(runs.c.status == Status.RUNNING, runs.c.started_at < utc_time(-600)))
    with engine.begin() as conn:
        run = conn.execute(select(runs.c.id, runs.c.case_id, runs.c.input_snapshot).where(ready)
                           .order_by(runs.c.id).limit(1)
                           .with_for_update(skip_locked=True)).first()
        if not run:
            return None
        token = str(uuid.uuid4())
        conn.execute(runs.update().where(runs.c.id == run.id).values(
            started_at=utc_time(), status=Status.RUNNING, attempt_token=token))
        payload = run.input_snapshot
        if payload is None:
            # 切换前排队的历史任务没有快照列，按提交时的旧 JSON 展算。
            payload = found(conn, cases, run.case_id)['payload']
        return run.id, token, payload


def finish(run_id, token, result=None, error=None):
    digest = hashlib.sha256(canonical(result)).hexdigest() if result is not None else None
    status = Status.FAILED if error else Status.COMPLETE
    with engine.begin() as conn:
        count = conn.execute(runs.update().where(runs.c.id == run_id,
                        runs.c.attempt_token == token, runs.c.status == Status.RUNNING)
                        .values(status=status, finished_at=utc_time(), error=error)).rowcount
        if not count:
            return
        if result is not None:
            conn.execute(evidence.insert().values(run_id=run_id, report=result, digest=digest))
        log(conn, 'worker', status.value, run_id)


def review(identity, note, actor):
    note = note.strip()
    if not note:
        raise HTTPException(422, '复核意见不能为空')
    with engine.begin() as conn:
        found(conn, evidence, identity)
        count = conn.execute(evidence.update().where(evidence.c.id == identity, evidence.c.reviewed_at.is_(None))
                            .values(review_note=note, reviewer=actor, reviewed_at=utc_time())).rowcount
        if count != 1:
            raise HTTPException(409, '该证据已经复核')
        log(conn, actor, 'review', identity)
        return found(conn, evidence, identity)


# ---------------------------------------------------------------------------
# 迁移编排：回填、核对、模式切换。所有写操作都在单事务内完成并留审计。
# ---------------------------------------------------------------------------
def run_backfill(actor):
    # 回填内部按档案独立事务提交，保证中断重跑不重复入库；这里只补审计与覆盖率。
    before = storage.coverage_engine(engine)
    result = storage.backfill(engine)
    with engine.begin() as conn:
        log(conn, actor, 'backfill', f"migrated={len(result['migrated'])}")
    result['before'] = before
    return result


def switch_mode(target, actor):
    try:
        target = StorageMode(target)
    except ValueError:
        raise HTTPException(400, f'未知存法模式：{target}') from None
    with engine.begin() as conn:
        try:
            previous = storage.set_mode(conn, target, actor)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        log(conn, actor, 'storage_mode', f'{previous.value}->{target.value}')
        return {'previous': previous.value, 'current': target.value}


def storage_status():
    with engine.connect() as conn:
        return {'mode': storage.get_mode(conn).value, **storage.coverage(conn)}


def verify_case(conn, case_id, solve):
    """同一档案用两种存法的输入各展算一次，核对路径与包数。"""
    case = found(conn, cases, case_id)
    if not storage.archive_exists(conn, case_id):
        raise HTTPException(409, f'档案 {case_id} 尚未回填到拆分明细，无法核对。')
    legacy_payload = case['payload']
    new_payload = storage.load_archive(conn, case_id)
    legacy_report = solve(legacy_payload, engine, conn=conn)
    new_report = solve(new_payload, engine, conn=conn)
    comparison = storage.compare_reports(legacy_report, new_report)
    return {'case_id': case_id, 'title': case['title'], **comparison}


def verify_all(actor, solve):
    with engine.connect() as conn:
        ids = [row.case_id for row in conn.execute(
            select(storage.menu_archives.c.case_id).order_by(storage.menu_archives.c.case_id))]
        details = [verify_case(conn, case_id, solve) for case_id in ids]
    matched = all(item['matched'] for item in details)
    return {'matched': matched, 'checked_cases': len(details),
            'failed_cases': [item['case_id'] for item in details if not item['matched']],
            'details': details}
