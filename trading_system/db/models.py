import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "trading.db"
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_db(db_path: Path = DB_PATH):
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema = SCHEMA_PATH.read_text()
    with get_db(db_path) as conn:
        conn.executescript(schema)


def insert_system_run(job_name: str, status: str = "started", db_path: Path = DB_PATH) -> int:
    with get_db(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO system_runs (job_name, status) VALUES (?, ?)",
            (job_name, status),
        )
        return cur.lastrowid


def finish_system_run(run_id: int, status: str, error_message: str = None, db_path: Path = DB_PATH) -> None:
    with get_db(db_path) as conn:
        conn.execute(
            """UPDATE system_runs
               SET finished_at = datetime('now'), status = ?, error_message = ?
               WHERE id = ?""",
            (status, error_message, run_id),
        )
