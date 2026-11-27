"""轻量级启动期结构升级。

项目未引入完整迁移框架，新表由 ``schema.create_all`` 自动创建；但 create_all
不会给已存在的表补列。持久化卷上的旧实例升级后，``business_runs`` 缺少快照列，
这里通过 inspector 检查并幂等补列，避免升级即报错。
"""

from sqlalchemy import inspect, text

# 旧表需要补的列：列名 -> 列定义（MySQL 方言，JSON/字符串均可空）。
_RUN_COLUMNS = {
    'input_snapshot': 'JSON NULL',
    'input_source': 'VARCHAR(20) NULL',
}


def _column_type(conn, column_type):
    # SQLite 等不支持 JSON 列类型的方言退化为文本，仅用于本地测试。
    if conn.dialect.name != 'mysql':
        return 'TEXT' if column_type.startswith('JSON') else column_type
    return column_type


def ensure_schema(engine):
    inspector = inspect(engine)
    existing = {column['name'] for column in inspector.get_columns('business_runs')}
    missing = [name for name in _RUN_COLUMNS if name not in existing]
    if not missing:
        return []
    with engine.begin() as conn:
        for name in missing:
            ddl = _column_type(conn, _RUN_COLUMNS[name])
            conn.execute(text(f'ALTER TABLE business_runs ADD COLUMN {name} {ddl}'))
    return missing
