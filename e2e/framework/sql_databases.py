"""Private SQL databases for tests exercising a deployed product."""

from contextlib import closing, contextmanager
from uuid import uuid4

from framework.live import required, setting


class SqlDatabase:
    def __init__(self, mode, namespace):
        self.mode = mode
        self.db_name = f"fit_{namespace}_{uuid4().hex[:16]}"
        prefix = f"E2E_SQL_{mode.upper()}"
        self.host = required(f"{prefix}_HOST")
        default_port = 5432 if mode in ("postgresql", "gauss") else 3306
        self.port = int(setting(f"{prefix}_PORT") or default_port)
        self.user = required(f"{prefix}_USER")
        self.password = required(f"{prefix}_PASSWORD")

    def connect(self, *, administrator=False):
        options = dict(host=self.host, port=self.port, user=self.user,
                       password=self.password, connect_timeout=4)
        if self.mode in ("postgresql", "gauss"):
            import psycopg2

            connection = psycopg2.connect(database="postgres" if administrator else self.db_name, **options)
            connection.autocommit = True
            return connection
        import pymysql

        return pymysql.connect(database=None if administrator else self.db_name,
                               autocommit=True, **options)

    def execute_admin(self, statement):
        with closing(self.connect(administrator=True)) as connection, connection.cursor() as cursor:
            cursor.execute(statement)

    def query(self, statement, params=()):
        with closing(self.connect()) as connection, connection.cursor() as cursor:
            cursor.execute(statement, params)
            return list(cursor.fetchall())

    def environment(self):
        prefix = {"postgresql": "POSTGRES", "mysql": "MYSQL", "gauss": "GAUSS"}[self.mode]
        return {
            f"{prefix}_HOST": self.host,
            f"{prefix}_PORT": str(self.port),
            f"{prefix}_DATABASE": self.db_name,
            f"{prefix}_USER": self.user,
            f"{prefix}_PASSWORD": self.password,
            f"{prefix}_CONNECT_TIMEOUT": "4",
        }


@contextmanager
def sql_storage(mode, namespace, *, precreate=True):
    if mode == "file":
        yield None
        return
    database = SqlDatabase(mode, namespace)
    # The identifier is exclusively a prefix and a fresh UUID fragment.
    if precreate:
        database.execute_admin(f"CREATE DATABASE {database.db_name}")
    try:
        yield database
    finally:
        database.execute_admin(f"DROP DATABASE IF EXISTS {database.db_name}")
