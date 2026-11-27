import os
from sqlalchemy import URL, create_engine
from sqlalchemy.pool import StaticPool
from redis import Redis

DRIVER = os.getenv('DB_DRIVER', 'postgresql+psycopg')
IS_MYSQL = DRIVER.startswith('mysql')
IS_SQLITE_MEMORY = DRIVER == 'sqlite' and os.getenv('DB_NAME') == ':memory:'
URL = URL.create(DRIVER, username=os.getenv('DB_USER', 'app'),
                 password=os.getenv('DB_PASSWORD', 'local-db-demo'),
                 host=os.getenv('DB_HOST', 'db'), database=os.getenv('DB_NAME', 'workflow'),
                 query={'charset': 'utf8mb4'} if IS_MYSQL else {})
# 仅测试用 SQLite 内存库需要让所有连接共享同一份内存结构。
engine = create_engine(
    URL, pool_pre_ping=True,
    connect_args={'check_same_thread': False} if IS_SQLITE_MEMORY else {},
    poolclass=StaticPool if IS_SQLITE_MEMORY else None)
cache = Redis.from_url(os.getenv('REDIS_URL', 'redis://redis:6379/0'), socket_timeout=3)
AUTH_KEY = os.environ['AUTH_KEY']
ARTIFACTS = os.getenv('ARTIFACTS_DIR', '/work')
