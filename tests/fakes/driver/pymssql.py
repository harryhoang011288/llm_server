"""Stands in for the SQL Server driver: a server with this folder in PYTHONPATH finds a small shop at the address shop.local.
What a real SQL Server answers is tried in test_sql_server_real.py."""
import re
from decimal import Decimal
from types import SimpleNamespace

TABLES = {("dbo", "Customers"): [("CustomerId", "int"), ("Name", "nvarchar")],
          ("dbo", "Orders"): [("OrderId", "int"), ("OrderDate", "datetime"), ("Total", "decimal"), ("Status", "nvarchar")]}
PASSWORD = "Reader-for-tests-1"


class OperationalError(Exception):
    pass


class Cursor:
    def execute(self, sql):
        self.sql = sql

    def fetchall(self):
        sql, chosen = self.sql, re.findall(r"N'([^']*)'", self.sql)
        if "SERVERPROPERTY" in sql:
            return [(16, self.user)]
        if "fn_my_permissions(NULL" in sql:
            return [("CONNECT", ""), ("VIEW ANY DATABASE", "")] + ([("INSERT", "")] if self.user == "writer" else [])
        if "CROSS APPLY fn_my_permissions" in sql:
            return [("SELECT", name) for name in chosen]
        if sql.startswith("SELECT s.name, o.name, o.type"):
            return [(*table, "U ") for table in TABLES]
        if sql.startswith("SELECT o.object_id"):
            return [(n, *table, "U ", i, name, kind, 40, i == 1) for n, (table, columns) in enumerate(TABLES.items())
                    if ".".join(table) in chosen for i, (name, kind) in enumerate(columns, 1)]
        if "foreign_key_columns" in sql:
            return []
        if "SUM(v)" in sql:
            return [(Decimal("1250.50"), 3, 3)]
        return [(3,)] if "COUNT_BIG" in sql else []


class Connection:
    def __init__(self, user):
        self.user = user

    def cursor(self):
        cursor = Cursor()
        cursor.user = self.user
        return cursor

    def rollback(self):
        pass

    close = rollback


def connect(server, user, password, **_):
    if server != "shop.local":
        raise OperationalError((20009, b"DB-Lib error message 20009, severity 9:\nUnable to connect\n"))
    if password != PASSWORD:
        raise OperationalError((18456, f"Login failed for user '{user}'.DB-Lib error message 20018".encode()))
    return Connection(user)


def literal(_, values, charset):
    value, = values
    text = ",".join(literal(_, (v,), charset).decode() for v in value) if isinstance(value, list) else str(value)
    return (f"({text})" if isinstance(value, list) else "N'" + text.replace("'", "''") + "'" if isinstance(value, str) else text).encode(charset)


_mssql = SimpleNamespace(substitute_params=literal)
