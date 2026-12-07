"""app/sqldata.py: the SELECT-only statement filter and the read-only query path (pyodbc is faked: no SQL Server)."""
import decimal
import sqlite3

import pytest

from app import sqldata
from app.sqldata import SqlError, check_sql

ALLOWED = [
    "SELECT 1",
    "select [No_], [Description] from [CRONUS$Item] where [Blocked] = 0",
    "WITH s AS (SELECT 1 x) SELECT * FROM s",
    "DECLARE @d date = '2026-01-01'; SET @d = DATEADD(day, 1, @d); SELECT @d",
    "SELECT * INTO #tmp FROM t; SELECT * FROM #tmp",
    # keywords inside brackets, strings and comments are data, not statements
    "SELECT [Update Date], [Delete Flag], [Use] FROM t",
    "SELECT 'drop table x; exec xp_cmdshell' AS note",
    "SELECT N'it''s an insert' AS note",
    "SELECT 1 -- delete everything\n",
    "SELECT 1 /* truncate table t */",
    "SELECT 1 AS updated_by, 2 AS deleted_at",     # \b keeps column names like these legal
]

REFUSED = [
    ("INSERT INTO t VALUES (1)", "insert"),
    ("UPDATE t SET a = 1", "update"),
    ("DELETE FROM t", "delete"),
    ("MERGE t USING s ON 1=1 WHEN MATCHED THEN DELETE;", "merge"),
    ("DROP TABLE t", "drop"),
    ("ALTER TABLE t ADD c int", "alter"),
    ("CREATE TABLE t (a int)", "create"),
    ("TRUNCATE TABLE t", "truncate"),
    ("EXEC sp_who", "exec"),
    ("EXECUTE('select 1')", "execute"),
    ("SELECT 1; EXEC xp_cmdshell 'dir'", "exec"),
    ("SELECT * FROM OPENROWSET('SQLNCLI', 'x', 'select 1')", "openrowset"),
    ("SELECT * FROM OPENQUERY(lnk, 'select 1')", "openquery"),
    ("WAITFOR DELAY '00:10'; SELECT 1", "waitfor"),
    ("USE master; SELECT 1", "use"),
    ("BEGIN TRAN; SELECT 1", "begin"),
    ("SELECT 1; COMMIT", "commit"),
    ("GRANT SELECT ON t TO public; SELECT 1", "grant"),
    ("SELECT 1; SHUTDOWN", "shutdown"),
    ("DBCC CHECKDB; SELECT 1", "dbcc"),
    ("BACKUP DATABASE x TO DISK='c:\\x.bak'; SELECT 1", "backup"),
    ("SELECT sp_executesql", "sp_executesql"),
    ("select 1; DeLeTe from t", "delete"),                       # case-insensitive
    ("SELECT 1 /* c */ ; DROP TABLE t", "drop"),                 # code after a closed comment
    ("SELECT 'a' ; DROP TABLE t; SELECT 'b'", "drop"),           # code between two strings
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_read_only_queries_allowed(sql):
    assert check_sql(sql) is True


@pytest.mark.parametrize("sql,word", REFUSED)
def test_writes_and_side_effects_refused(sql, word):
    with pytest.raises(SqlError) as e:
        check_sql(sql)
    assert word in str(e.value).lower()


def test_select_into_real_table_refused():
    with pytest.raises(SqlError, match="INTO"):
        check_sql("SELECT * INTO dbo.Copy FROM t")


def test_statement_without_select_refused():
    with pytest.raises(SqlError, match="SELECT"):
        check_sql("DECLARE @a int = 1")


def test_unclosed_string_does_not_hide_keywords():
    with pytest.raises(SqlError):
        check_sql("SELECT 'abc; DROP TABLE t")


# ---------- regressions: filter bypasses found by this suite (fixed with a single-pass lexer) ----------
@pytest.mark.parametrize("sql", [
    "SELECT '--'; DROP TABLE t",                       # '--' inside a string used to hide the rest of the line
    "SELECT '/*'; DROP TABLE t; SELECT '*/'",          # '/*' inside a string used to hide code up to '*/'
    "SELECT N'--' AS x; DELETE FROM t",
    "SELECT 1 AS \"--\"; DROP TABLE t",                # same trick with a quoted identifier
    "SELECT 1 AS [--]; DROP TABLE t",                  # and with a bracketed name
    "SELECT * INTO[dbo].[Copy] FROM t",                # INTO without a space used to pass
    "SELECT * INTO\tdbo.Copy FROM t",
    "SELECT * INTO/**/dbo.Copy FROM t",
])
def test_comment_and_into_bypasses_refused(sql):
    with pytest.raises(SqlError):
        check_sql(sql)


@pytest.mark.parametrize("sql", [
    "SELECT * INTO  #tmp FROM t; SELECT * FROM #tmp",  # two spaces used to be refused
    "SELECT * INTO\n#tmp FROM t",
    "SELECT * INTO #tmp FROM t -- it's fine, don't drop it",   # quote inside a comment
    "SELECT [a'b], 'x]y' FROM t",                       # quote in a name, bracket in a string
    "SELECT \"Delete Date\" FROM t",                    # keyword inside a quoted identifier
])
def test_lexer_edge_cases_allowed(sql):
    assert check_sql(sql) is True


# ---------- run_query with a fake ODBC connection ----------
class FakeCursor:
    def __init__(self, conn, rows, description):
        self.conn, self._rows, self.description = conn, rows, None
        self._desc = description

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if "SET TRANSACTION" not in sql:
            self.description = self._desc

    def nextset(self):
        return False

    def fetchmany(self, n):
        return self._rows[:n]


class FakeConn:
    def __init__(self, rows, description):
        self.rows, self.description = rows, description
        self.executed, self.rolled_back, self.closed, self.timeout = [], False, False, None

    def cursor(self):
        return FakeCursor(self, self.rows, self.description)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


@pytest.fixture
def fake_odbc(monkeypatch):
    state = {}

    def connect(cs, timeout=None, autocommit=None):
        state["cs"], state["autocommit"] = cs, autocommit
        state["conn"] = FakeConn(state.get("rows", [(1, "a")]),
                                 state.get("desc", [("n", int, None, None, None, 0, None), ("s", str, None, None, None, 0, None)]))
        return state["conn"]

    monkeypatch.setattr(sqldata.pyodbc, "connect", connect)
    monkeypatch.setattr(sqldata.secrets_store, "get_secret", lambda name: "not-a-real-password")
    return state


def _log_rows():
    c = sqlite3.connect(sqldata.DB_PATH)
    try:
        return c.execute("select sql, status from sql_log order by id").fetchall()
    finally:
        c.close()


def test_refused_query_never_connects_and_is_audited(fake_odbc):
    with pytest.raises(SqlError):
        sqldata.run_query(sqldata.SERVERS[0], "ERP", "DELETE FROM t", agent="sql_dev")
    assert "conn" not in fake_odbc
    (sql, status), = _log_rows()
    assert sql == "DELETE FROM t" and status.startswith("refused")


def test_query_runs_read_uncommitted_and_is_rolled_back(fake_odbc):
    out = sqldata.run_query(sqldata.SERVERS[0], "ERP", "SELECT 1 n, 'a' s")
    conn = fake_odbc["conn"]
    assert fake_odbc["autocommit"] is False
    assert "READ UNCOMMITTED" in conn.executed[0][0] and "LOCK_TIMEOUT" in conn.executed[0][0]
    assert conn.rolled_back and conn.closed
    assert out["columns"] == ["n", "s"] and out["rows"] == [[1, "a"]]
    assert _log_rows()[-1][1] == "ok"


def test_row_cap(fake_odbc):
    fake_odbc["rows"] = [(i, "x") for i in range(sqldata.MAX_ROWS_CAP + 50)]
    out = sqldata.run_query(sqldata.SERVERS[0], "ERP", "SELECT n, s FROM t", max_rows=10**6)
    assert out["row_count"] == sqldata.MAX_ROWS_CAP and out["truncated"] is True


def test_parameters_are_bound_not_interpolated(fake_odbc):
    sqldata.run_query(sqldata.SERVERS[0], "ERP", "SELECT @co n, 'a' s", params={"co": "NORTH'; DROP TABLE t--"})
    sql, vals = fake_odbc["conn"].executed[-1]
    assert "DROP" not in sql and vals == ["NORTH'; DROP TABLE t--"]


def test_bad_parameter_name_refused(fake_odbc):
    with pytest.raises(SqlError, match="parameter"):
        sqldata.run_query(sqldata.SERVERS[0], "ERP", "SELECT 1", params={"x; drop table t": 1})


def test_unknown_server_refused(fake_odbc):
    with pytest.raises(SqlError, match="Unknown server"):
        sqldata.run_query("some-other-server", "ERP", "SELECT 1")
    assert "conn" not in fake_odbc


def test_missing_password_refused(fake_odbc, monkeypatch):
    monkeypatch.setattr(sqldata.secrets_store, "get_secret", lambda name: None)
    with pytest.raises(SqlError, match="password"):
        sqldata.run_query(sqldata.SERVERS[0], "ERP", "SELECT 1")


def test_wide_decimal_warns_about_ssrs_overflow(fake_odbc):
    fake_odbc["desc"] = [("amount", decimal.Decimal, None, 38, 38, 20, None)]
    fake_odbc["rows"] = [(decimal.Decimal("12345678.12345678901234567890"),)]
    out = sqldata.run_query(sqldata.SERVERS[0], "ERP", "SELECT SUM(x) amount FROM t")
    assert "overflow" in out["warning"].lower()
