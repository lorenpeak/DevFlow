from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from coding_engine.core.paths import db_path, ensure_agent_dir
from coding_engine.core.exceptions import BootstrapError
from coding_engine.db.base import Base
from coding_engine import models  # noqa: F401  register all ORM tables


def _open_database(target_path: Path):
    engine = create_engine(database_url_for(target_path), poolclass=NullPool)
    # create_all doesn't add columns to an existing Coding-Harness project.
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        Base.metadata.create_all(conn)
        for table, additions in {
            "runs": {"session_id": "TEXT", "prd_version": "INTEGER", "api_doc_version": "INTEGER",
                     "prompts_version": "INTEGER", "planner_type": "TEXT", "source_revision": "TEXT",
                     "parent_run_id": "TEXT", "resume_action": "TEXT"},
            "tasks": {"attempts": "INTEGER NOT NULL DEFAULT 0", "source_task_id": "TEXT"},
        }.items():
            columns = {c["name"] for c in inspect(conn).get_columns(table)}
            for name, definition in additions.items():
                if name not in columns:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    return engine

# 返回数据库 URL
def database_url_for(target_path: Path) -> str:
    return f"sqlite:///{db_path(target_path)}"

# 创建会话工厂
def create_session_factory(target_path: Path) -> sessionmaker[Session]:
    ensure_agent_dir(target_path)
    engine = _open_database(target_path)
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)

# 打开现有会话工厂
def open_existing_session_factory(target_path: Path) -> sessionmaker[Session]:
    database_path = db_path(target_path)
    if not database_path.exists():
        raise BootstrapError("coding-agent database does not exist for this project")
    engine = _open_database(target_path)
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)
