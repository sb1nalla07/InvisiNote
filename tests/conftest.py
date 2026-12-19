import pytest

from tools.isolated import isolated


@pytest.fixture(scope="session")
def pg():
    with isolated() as engine:
        yield engine


@pytest.fixture
def db(pg):
    with pg.begin() as c:
        c.exec_driver_sql("TRUNCATE chats,tasks,alarms")
    return pg
