"""Schema inspection and read-only MySQL execution."""
import math
import time
from datetime import date, time as clock_time, timedelta
from decimal import Decimal

import sqlglot
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope

from app.exceptions import AppError, QueryFailed, QueryRejected
from app.schemas import Cell, Evidence

MAX_ROWS = 500
MAX_CELL_LENGTH = 300
QUERY_SECONDS = 8
BLOCKED = {
    "Into", "Lock", "Command", "Parameter", "SessionParameter", "PropertyEQ",
    "Insert", "Update", "Delete", "Create", "Drop", "Alter", "Merge",
    "CurrentUser", "CurrentSchema", "CurrentDatabase",
}
ALLOWED_FUNCTIONS = {
    "date_format", "str_to_date", "timestampdiff", "ifnull", "if", "datediff",
    "year", "month", "day", "quarter", "weekday", "week", "last_day", "group_concat",
}
BLOCKED_FUNCTIONS = {
    "sleep", "benchmark", "load_file", "get_lock", "release_lock", "database",
    "schema", "version", "user", "current_user", "session_user", "system_user",
    "connection_id", "found_rows", "row_count", "last_insert_id",
}


def validate_sql(sql: str, database: str, allowed: set[str]) -> str:
    try:
        tokens = sqlglot.tokenize(sql, read="mysql")
        if any(token.comments for token in tokens):
            raise QueryRejected("SQL comments are disabled.")
        parsed = sqlglot.parse(sql, read="mysql")
        if len(parsed) != 1 or not isinstance(parsed[0], (exp.Select, exp.Union)):
            raise QueryRejected("Use one SELECT statement.")
        query = parsed[0]
        for node in query.walk():
            if node.__class__.__name__ in BLOCKED or node.comments:
                raise QueryRejected("Only read-only queries are allowed.")
            if isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count):
                raise QueryRejected("Select explicit columns.")
            if isinstance(node, exp.Func):
                name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
                if name in BLOCKED_FUNCTIONS or (
                    isinstance(node, exp.Anonymous) and name not in ALLOWED_FUNCTIONS
                ):
                    raise QueryRejected("This SQL function is outside the read-only policy.")
        tables = set()
        for scope in traverse_scope(query):
            for _, source in scope.selected_sources.values():
                if isinstance(source, Scope):
                    continue
                if not isinstance(source, exp.Table) or not isinstance(source.this, exp.Identifier):
                    raise QueryRejected("Use a table from the configured schema.")
                if source.catalog or (source.db and source.db != database):
                    raise QueryRejected("Use the configured schema only.")
                tables.add(source.name)
        if not tables or not tables <= allowed:
            raise QueryRejected("Use tables listed in the connected catalog.")
        limit = query.args.get("limit")
        if limit is None:
            query = query.limit(MAX_ROWS + 1)
        elif not isinstance(limit.expression, exp.Literal) or not limit.expression.is_int:
            raise QueryRejected("Use an integer LIMIT.")
        elif int(limit.expression.this) > MAX_ROWS + 1:
            query = query.limit(MAX_ROWS + 1)
        return query.sql(dialect="mysql")
    except SqlglotError as exc:
        raise QueryFailed("MySQL could not parse the query. Check the syntax.") from exc


def result_cell(value) -> Cell:
    if isinstance(value, Decimal):
        return str(value)[:MAX_CELL_LENGTH]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (date, clock_time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, bytes):
        return f"[{len(value)} bytes]"
    if value is None or isinstance(value, (bool, int)):
        return value
    text = str(value)
    return text if len(text) <= MAX_CELL_LENGTH else text[:MAX_CELL_LENGTH] + "…"


class ReadOnlyGateway:
    def __init__(self, url: str):
        try:
            parsed = make_url(url)
            if parsed.drivername != "mysql+pymysql" or not parsed.database:
                raise AppError("Set DATABASE_URL to a mysql+pymysql URL with a database name.")
            self.database = parsed.database
            self.engine = create_engine(
                parsed, pool_pre_ping=True, pool_size=3, max_overflow=0, pool_timeout=3,
                connect_args={"connect_timeout": 3, "read_timeout": QUERY_SECONDS + 2, "write_timeout": 3},
            )
        except (SQLAlchemyError, ValueError, TypeError) as exc:
            raise AppError("Check the MySQL connection settings in .env.") from exc

    def catalog(self) -> dict:
        try:
            with self.engine.connect() as connection:
                inspector = inspect(connection)
                views = set(inspector.get_view_names())
                names = set(inspector.get_table_names()) | views
                if not names:
                    raise AppError("The MySQL account can see no tables or views.")
                tables = {}
                for name in sorted(names):
                    if name in views:
                        # SHOW CREATE VIEW requires an extra grant. Column metadata only needs SELECT.
                        columns = connection.execute(
                            text("SELECT COLUMN_NAME, COLUMN_TYPE FROM information_schema.COLUMNS "
                                 "WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :name ORDER BY ORDINAL_POSITION"),
                            {"schema": self.database, "name": name},
                        )
                        tables[name] = {"columns": {row[0]: row[1] for row in columns}, "primary_key": [], "foreign_keys": []}
                        continue
                    columns = inspector.get_columns(name)
                    key = inspector.get_pk_constraint(name)
                    links = inspector.get_foreign_keys(name)
                    tables[name] = {
                        "columns": {column["name"]: str(column["type"]) for column in columns},
                        "primary_key": key.get("constrained_columns") or [],
                        "foreign_keys": [
                            {
                                "columns": link["constrained_columns"],
                                "table": link["referred_table"],
                                "target_columns": link["referred_columns"],
                            }
                            for link in links
                            if link["referred_table"] in names
                            and link.get("referred_schema") in (None, self.database)
                        ],
                    }
                return {"database": self.database, "tables": tables}
        except SQLAlchemyError as exc:
            raise AppError("Could not read the MySQL catalog. Check the connection and SELECT grants.") from exc

    def execute(self, sql: str, title: str, evidence_id: str, allowed: set[str]) -> Evidence:
        sql = validate_sql(sql, self.database, allowed)
        start = time.monotonic()
        try:
            with self.engine.connect() as connection:
                connection.exec_driver_sql(f"SET SESSION max_execution_time = {QUERY_SECONDS * 1000}")
                connection.exec_driver_sql("START TRANSACTION READ ONLY")
                with connection.exec_driver_sql(
                    sql.replace("%", "%%"),
                    execution_options={"stream_results": True},
                ) as result:
                    columns = list(result.keys())
                    if len(columns) != len(set(columns)):
                        raise QueryFailed("Duplicate output column names. Add distinct aliases.")
                    rows = result.fetchmany(MAX_ROWS + 1)
                    if len(rows) > MAX_ROWS:
                        raise QueryFailed(f"Result exceeds {MAX_ROWS} rows. Aggregate or add an explicit LIMIT.")
                    return Evidence(
                        id=evidence_id, title=title, sql=sql, columns=columns,
                        rows=[[result_cell(cell) for cell in row] for row in rows],
                        duration_ms=round((time.monotonic() - start) * 1000),
                    )
        except DBAPIError as exc:
            code = exc.orig.args[0] if exc.orig and exc.orig.args else None
            hints = {
                1052: "Ambiguous column name. Qualify columns with table aliases.",
                1054: "Unknown column. Check the schema and aliases.",
                1055: "Non-aggregated column missing from GROUP BY.",
                1060: "Duplicate output column names. Add distinct aliases.",
                1064: "MySQL rejected the syntax. Revise the SELECT.",
                1111: "Invalid use of group function. Aggregate in a subquery or CTE.",
                1146: "Table unavailable. Check the catalog.",
                1305: "Unknown MySQL function. Use standard MySQL 8 functions.",
                3024: "Query timed out. Narrow the scan or aggregate earlier.",
            }
            if code in hints:
                raise QueryFailed(hints[code]) from exc
            if code is None or code in (1044, 1045, 1142, 1143) or 2000 <= code < 2100:
                raise AppError("MySQL could not execute the read-only query. Check the connection and grants.") from exc
            raise QueryFailed(f"MySQL rejected the query (code {code}). Revise the SELECT.") from exc
        except SQLAlchemyError as exc:
            raise AppError("MySQL could not execute the read-only query.") from exc
