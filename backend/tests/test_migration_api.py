"""迁移 API 冒烟测试：路由、角色权限与三态迁移全流程（SQLite + 展算替身）。"""

import os
import sys
from copy import deepcopy

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
os.environ['AUTH_KEY'] = 'test-key'
os.environ['DB_DRIVER'] = 'sqlite'
os.environ['DB_HOST'] = ''
os.environ['DB_NAME'] = ':memory:'
os.environ['DB_USER'] = ''
os.environ['DB_PASSWORD'] = ''
os.environ['SEED_DEMO'] = 'false'

from fastapi.testclient import TestClient  # noqa: E402

from src.main import app  # noqa: E402
from src.models.tables import schema, users  # noqa: E402
from src.config.settings import engine  # noqa: E402
from src.routes import workflow as route_module  # noqa: E402
from src.services.domain import SPEC  # noqa: E402
from src.services.security import hash_password  # noqa: E402
from tests.test_migration import pure_solve  # noqa: E402

# 生产展算是 MySQL 递归 CTE，SQLite 下用同口径纯 Python 替身。
route_module.solve = pure_solve

schema.create_all(engine)
with engine.begin() as conn:
    for role in ('operator', 'reviewer', 'viewer'):
        conn.execute(users.insert().values(
            username=role, role=role,
            password_hash=hash_password('Demo-Walkthrough-2026')))
# FastAPI 路由不带 /api 前缀（生产由 nginx 剥离），测试直接打根路径。
client = TestClient(app)


def login(username, password='Demo-Walkthrough-2026'):
    resp = client.post('/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return resp.json()['token']


def headers(token):
    return {'Authorization': f'Bearer {token}'}


operator_token = login('operator')
reviewer_token = login('reviewer')
viewer_token = login('viewer')

# 初始状态：默认旧存法。
resp = client.get('/storage/status', headers=headers(viewer_token))
assert resp.status_code == 200
assert resp.json()['mode'] == 'legacy', resp.json()

# 权限：回填需经办员，核对/切换需复核员。
assert client.post('/storage/backfill', headers=headers(reviewer_token)).status_code == 403
assert client.post('/storage/verify', headers=headers(operator_token)).status_code == 403
assert client.post('/storage/mode', json={'mode': 'dual'},
                   headers=headers(operator_token)).status_code == 403

# 旧存法下录档不写明细表。
payload = deepcopy(SPEC['sample'])
resp = client.post('/cases', json={'title': '迁移样例', 'payload': payload},
                   headers=headers(operator_token))
assert resp.status_code == 201, resp.text
case_id = resp.json()['id']

# 非法状态切换被拒。
resp = client.post('/storage/mode', json={'mode': 'new'},
                   headers=headers(reviewer_token))
assert resp.status_code == 409, 'legacy 不允许直接跳到 new'
resp = client.post('/storage/mode', json={'mode': 'bogus'},
                   headers=headers(reviewer_token))
assert resp.status_code == 400, '未知模式应返回 400 而不是 500'

# 进入双写，回填全部历史档案。
resp = client.post('/storage/mode', json={'mode': 'dual'},
                   headers=headers(reviewer_token))
assert resp.status_code == 200 and resp.json()['current'] == 'dual'
resp = client.post('/storage/backfill', headers=headers(operator_token))
assert resp.status_code == 200, resp.text
backfill = resp.json()
assert backfill['migrated'] == [case_id] and backfill['archived_cases'] == 1, backfill
# 回填幂等：再跑一次不重复入库。
again = client.post('/storage/backfill', headers=headers(operator_token)).json()
assert again['migrated'] == [] and again['archived_cases'] == 1, again

# 双写期录的新档同时落两处。
resp = client.post('/cases', json={'title': '双写新档', 'payload': payload},
                   headers=headers(operator_token))
dual_case_id = resp.json()['id']
status = client.get('/storage/status', headers=headers(viewer_token)).json()
assert status['archived_cases'] == 2 and status['total_cases'] == 2, status

# 核对：两种存法路径与包数一致。
verify = client.post('/storage/verify', headers=headers(reviewer_token)).json()
assert verify['matched'] and verify['checked_cases'] == 2, verify

# 停用旧数据前先入队一个任务，验证快照在停用后仍按提交时输入展算。
run = client.post(f'/cases/{case_id}/runs', headers=headers(operator_token))
assert run.status_code == 202, run.text
run_id = run.json()['id']
assert run.json()['input_snapshot'] is not None

# 停用旧数据：队列领取与页面查档照常。
resp = client.post('/storage/mode', json={'mode': 'new'},
                   headers=headers(reviewer_token))
assert resp.status_code == 200 and resp.json()['current'] == 'new'
listed = client.get('/cases', headers=headers(viewer_token)).json()
assert sorted(row['id'] for row in listed) == [case_id, dual_case_id], '原页面照常查档'

# 新存法下新录入队，快照来自拆分明细。
run2 = client.post(f'/cases/{dual_case_id}/runs',
                   headers=headers(operator_token)).json()
assert run2['input_source'] == 'new' and run2['input_snapshot'] == payload

# 退回旧存法：试用时录的新档按原编号仍可查、可展算。
resp = client.post('/storage/mode', json={'mode': 'legacy'},
                   headers=headers(reviewer_token))
assert resp.status_code == 200 and resp.json()['current'] == 'legacy'
listed = client.get('/cases', headers=headers(viewer_token)).json()
assert any(row['id'] == dual_case_id for row in listed), '回退后新档按原编号可查'
run3 = client.post(f'/cases/{dual_case_id}/runs',
                   headers=headers(operator_token)).json()
assert run3['input_source'] == 'legacy'

# 观众只读，不能录档。
assert client.post('/cases', json={'title': 'x', 'payload': payload},
                   headers=headers(viewer_token)).status_code == 403

print('\n迁移 API 冒烟测试全部通过：')
print(f'  - 档案 {len(listed)} 份，回填覆盖 {status["archived_cases"]} 份且重跑不重复')
print('  - 双存核对路径与包数一致，非法状态切换与角色越权均被拦截')
print('  - 停用旧数据后排队任务按提交时快照展算，回退后原编号照常查档出单')
