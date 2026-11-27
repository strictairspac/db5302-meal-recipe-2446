from sqlalchemy import (JSON, Column, ForeignKey, Integer, MetaData, String,
                        Table, Text, UniqueConstraint)

schema = MetaData()
users = Table('accounts', schema,
    Column('id', Integer, primary_key=True),
    Column('username', String(40), nullable=False, unique=True),
    Column('password_hash', String(200), nullable=False),
    Column('role', String(20), nullable=False))
cases = Table('business_cases', schema,
    Column('id', Integer, primary_key=True),
    Column('slug', String(64), nullable=False, unique=True),
    Column('title', String(120), nullable=False),
    Column('payload', JSON, nullable=False),
    Column('author', String(40), nullable=False),
    Column('created_at', String(32), nullable=False))
runs = Table('business_runs', schema,
    Column('id', Integer, primary_key=True),
    Column('case_id', ForeignKey('business_cases.id'), nullable=False, index=True),
    Column('status', String(20), nullable=False, index=True),
    Column('owner', String(40), nullable=False),
    Column('attempt_token', String(36)),
    # 入队时固化的输入快照：切换前排队的任务、停用旧数据后领取都按提交时输入展算。
    Column('input_snapshot', JSON),
    Column('input_source', String(20)),
    Column('started_at', String(32)),
    Column('finished_at', String(32)),
    Column('created_at', String(32), nullable=False),
    Column('error', Text))
evidence = Table('business_evidence', schema,
    Column('id', Integer, primary_key=True),
    Column('run_id', ForeignKey('business_runs.id'), nullable=False, unique=True),
    Column('report', JSON, nullable=False),
    Column('digest', String(64), nullable=False),
    Column('reviewer', String(40)),
    Column('review_note', String(500)),
    Column('reviewed_at', String(32)))
audit = Table('audit_events', schema,
    Column('id', Integer, primary_key=True),
    Column('actor', String(40), nullable=False),
    Column('action', String(32), nullable=False),
    Column('reference', String(50), nullable=False),
    Column('created_at', String(32), nullable=False))

# ---------------------------------------------------------------------------
# 新存法：菜单、配方、投料关系、原料拆开存放（绞杀者迁移，旧 business_cases 保留）。
# 每张明细表以 (case_id, 业务编号) 唯一约束保证回填幂等：迁移中断重跑不重复入库。
# ---------------------------------------------------------------------------
app_settings = Table('app_settings', schema,
    Column('setting_key', String(40), primary_key=True),
    Column('setting_value', String(40), nullable=False),
    Column('updated_by', String(40), nullable=False),
    Column('updated_at', String(32), nullable=False))

menu_archives = Table('menu_archives', schema,
    Column('id', Integer, primary_key=True),
    Column('case_id', ForeignKey('business_cases.id'), nullable=False, unique=True),
    Column('batch_name', String(100), nullable=False),
    Column('created_at', String(32), nullable=False))

menu_lines = Table('menu_lines', schema,
    Column('id', Integer, primary_key=True),
    Column('case_id', ForeignKey('business_cases.id'), nullable=False, index=True),
    Column('line_code', String(32), nullable=False),
    Column('recipe_code', String(32), nullable=False),
    Column('servings', Integer, nullable=False),
    UniqueConstraint('case_id', 'line_code', name='uq_menu_lines_case_line'))

recipes = Table('recipe_cards', schema,
    Column('id', Integer, primary_key=True),
    Column('case_id', ForeignKey('business_cases.id'), nullable=False, index=True),
    Column('recipe_code', String(32), nullable=False),
    Column('name', String(80), nullable=False),
    Column('unit', String(12), nullable=False),
    UniqueConstraint('case_id', 'recipe_code', name='uq_recipe_cards_case_code'))

ingredients = Table('ingredient_cards', schema,
    Column('id', Integer, primary_key=True),
    Column('case_id', ForeignKey('business_cases.id'), nullable=False, index=True),
    Column('ingredient_code', String(32), nullable=False),
    Column('name', String(80), nullable=False),
    Column('unit', String(12), nullable=False),
    Column('stock', String(24), nullable=False),
    Column('pack_size', String(24), nullable=False),
    UniqueConstraint('case_id', 'ingredient_code', name='uq_ingredient_cards_case_code'))

components = Table('recipe_components', schema,
    Column('id', Integer, primary_key=True),
    Column('case_id', ForeignKey('business_cases.id'), nullable=False, index=True),
    Column('parent_code', String(32), nullable=False),
    Column('component_code', String(32), nullable=False),
    Column('qty', String(24), nullable=False),
    UniqueConstraint('case_id', 'parent_code', 'component_code',
                     name='uq_recipe_components_case_pair'))
