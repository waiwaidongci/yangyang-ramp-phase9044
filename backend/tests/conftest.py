import os

os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-0123456789")
os.environ.setdefault("DATABASE_URL", "postgresql://lab@127.0.0.1:17952/lab")
os.environ.setdefault("SEED_DEMO", "false")

import pytest
from psycopg import connect
from psycopg.rows import dict_row

from src import cache
from src.database import migrate, pool


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def lpush(self, key, *_values):
        self.redis.lists.setdefault(key, []).extend(_values)
        return self

    def ltrim(self, key, start, end):
        if key in self.redis.lists:
            self.redis.lists[key] = self.redis.lists[key][start:end + 1 if end >= 0 else None]
        return self

    def execute(self):
        return True


class FakeRedis:
    def __init__(self):
        self.keys = {}
        self.lists = {}

    def ping(self):
        return True

    def close(self):
        return None

    def pipeline(self):
        return FakePipeline(self)

    def eval(self, _script, _numkeys, key, window, *_args):
        # 固定窗口配额不属于被测对象：记录调用但始终放行。
        self.keys.setdefault(key, 0)
        self.keys[key] += 1
        return 1

    def lpush(self, key, *_values):
        self.lists.setdefault(key, []).extend(_values)
        return len(self.lists[key])

    def ltrim(self, key, start, end):
        if key in self.lists:
            self.lists[key] = self.lists[key][start:end + 1 if end >= 0 else None]
        return True

    def blpop(self, key, timeout=0):
        return None


@pytest.fixture(scope="session", autouse=True)
def environment():
    cache.client = FakeRedis()
    pool.open(wait=True)
    migrate()
    yield
    pool.close()


@pytest.fixture
def conn():
    connection = connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row)
    yield connection
    connection.close()


@pytest.fixture
def clean_tables(conn):
    conn.execute(
        "TRUNCATE blind_burned_tides, blind_panels, reviews, runs, audit_events, datasets, users RESTART IDENTITY"
    )
    yield


@pytest.fixture
def accounts(conn):
    from src.enums import Role
    from src.models import users
    from src.security import password_digest

    actors = {}
    for role in Role:
        users.insert(conn, role.value, role.value, password_digest("Local-ramp-2026!"))
        actors[role.value] = conn.execute(
            "SELECT id FROM users WHERE username=%s", (role.value,),
        ).fetchone()["id"]
    return actors


@pytest.fixture
def client(clean_tables, accounts):
    from fastapi.testclient import TestClient

    from src.app import app

    # 不用 with：避免 lifespan 重复开关会话级连接池；迁移已在 environment 中完成。
    return TestClient(app)


@pytest.fixture
def token(client):
    def _token(username):
        response = client.post(
            "/api/auth/login",
            json={"username": username, "password": "Local-ramp-2026!"},
        )
        assert response.status_code == 200, response.text
        return response.json()["access_token"]

    return _token


@pytest.fixture
def auth_headers(token):
    def _headers(username):
        return {"Authorization": f"Bearer {token(username)}"}

    return _headers


@pytest.fixture
def fixture_dataset(conn, accounts):
    from src.models import datasets
    from src.schemas.datasets import DatasetInput
    from src.services.datasets import prepare

    rows, checksum = prepare(DatasetInput(name="blind-fixture.csv", rows=__import__(
        "src.domain.fixture", fromlist=["sample_rows"]).sample_rows()))
    item, _ = datasets.insert(conn, "blind-fixture.csv", checksum, rows, accounts["analyst"])
    return item
