"""An HTTP retry replays a reservation, never the command that edits the project."""
from dataclasses import dataclass
from hashlib import sha256
import json
import sqlite3

from fastapi import HTTPException
from pydantic import BaseModel


@dataclass(frozen=True)
class Submission:
    key: str
    fingerprint: str

    @classmethod
    def identify(cls, key: str, request: BaseModel, parent: str | None = None):
        body = json.dumps([parent, request.model_dump(mode="json")], sort_keys=True)
        return cls(key, sha256(body.encode()).hexdigest())

    def lookup(self, conn: sqlite3.Connection, session_id: str) -> str | None:
        row = conn.execute("""
            SELECT job_id, fingerprint FROM coding_submissions
            WHERE session_id=? AND request_key=?
        """, (session_id, self.key)).fetchone()
        if not row:
            return None
        if row["fingerprint"] != self.fingerprint:
            raise HTTPException(409, "本次提交标识已用于不同参数，请重新提交")
        return row["job_id"]

    def record(self, conn: sqlite3.Connection, session_id: str, job_id: str) -> None:
        # Called in the same BEGIN IMMEDIATE transaction as lookup and insert_job.
        conn.execute("""
            INSERT INTO coding_submissions (session_id, request_key, fingerprint, job_id)
            VALUES (?, ?, ?, ?)
        """, (session_id, self.key, self.fingerprint, job_id))


class Replayed(Exception):
    def __init__(self, job_id: str):
        super().__init__(job_id)
        self.job_id = job_id
