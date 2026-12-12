from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import settings

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _chat_expiry(created_at: datetime) -> datetime:
    """Website chats never expire by default.

    CHAT_TTL_HOURS remains available for anyone who explicitly wants a
    time-limited workspace. A value of 0 (the default) sets a far-future
    timestamp so existing expiry checks are harmless.
    """
    if settings.chat_ttl_hours <= 0:
        return created_at + timedelta(days=36500)
    return created_at + timedelta(hours=settings.chat_ttl_hours)


def _chat_payload(
    chat_id: str,
    title: str,
    mode: str,
    model: str,
    created_at: datetime,
    updated_at: datetime,
    expires_at: datetime,
    message_count: int = 0,
    owner_email: str = "",
) -> dict[str, Any]:
    return {
        "id": chat_id,
        "title": title,
        "mode": mode,
        "model": model,
        "created_at": to_iso(created_at),
        "updated_at": to_iso(updated_at),
        "expires_at": to_iso(expires_at),
        "message_count": message_count,
        "owner_email": owner_email,
    }


def _message_payload(
    message_id: str,
    role: str,
    content: str,
    mode: str,
    sources: list[dict[str, str]] | None,
    note: str | None,
    created_at: datetime,
) -> dict[str, Any]:
    return {
        "id": message_id,
        "role": role,
        "content": content,
        "mode": mode,
        "sources": sources or [],
        "note": note,
        "created_at": to_iso(created_at),
    }


def _profile_payload(
    uid: str,
    first_name: str,
    last_name: str,
    email: str,
    created_at: datetime,
    updated_at: datetime,
    last_seen_at: datetime,
    chat_count: int = 0,
    message_count: int = 0,
) -> dict[str, Any]:
    full_name = f"{first_name} {last_name}".strip() or email
    return {
        "uid": uid,
        "first_name": first_name,
        "last_name": last_name,
        "full_name": full_name,
        "email": email,
        "created_at": to_iso(created_at),
        "updated_at": to_iso(updated_at),
        "last_seen_at": to_iso(last_seen_at),
        "chat_count": chat_count,
        "message_count": message_count,
    }


class Store:
    name = "base"

    def create_chat(
        self,
        user_id: str,
        user_email: str,
        title: str,
        mode: str,
        model: str,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def list_chats(self, user_id: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def get_chat(self, user_id: str, chat_id: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def add_message(
        self,
        chat_id: str,
        role: str,
        content: str,
        mode: str,
        sources: list[dict[str, str]] | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def get_context(self, chat_id: str, limit: int) -> list[dict[str, str]]:
        raise NotImplementedError

    def delete_chat(self, user_id: str, chat_id: str) -> bool:
        raise NotImplementedError

    def clear_chats(self, user_id: str) -> int:
        raise NotImplementedError

    def delete_expired(self) -> int:
        raise NotImplementedError

    def upsert_profile(
        self,
        uid: str,
        first_name: str,
        last_name: str,
        email: str,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def get_profile(self, uid: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def list_profiles(self, limit: int = 50) -> list[dict[str, Any]]:
        raise NotImplementedError

    def get_user_memory(
        self,
        user_id: str,
        exclude_chat_id: str | None = None,
        limit: int = 16,
    ) -> list[dict[str, str]]:
        raise NotImplementedError

    def stats(self) -> dict[str, int]:
        raise NotImplementedError

    def list_recent_chats(self, limit: int = 20) -> list[dict[str, Any]]:
        raise NotImplementedError


class SQLiteStore(Store):
    name = "sqlite"

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _init(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    owner_email TEXT NOT NULL DEFAULT '',
                    client_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    model TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    sources TEXT NOT NULL DEFAULT '[]',
                    note TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_chat
                    ON messages(chat_id, created_at ASC);

                CREATE TABLE IF NOT EXISTS profiles (
                    uid TEXT PRIMARY KEY,
                    first_name TEXT NOT NULL DEFAULT '',
                    last_name TEXT NOT NULL DEFAULT '',
                    full_name TEXT NOT NULL DEFAULT '',
                    email TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );
                """
            )
            self._migrate(connection)

    def _columns(self, connection: sqlite3.Connection, table: str) -> set[str]:
        return {
            str(row["name"])
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }

    def _migrate(self, connection: sqlite3.Connection) -> None:
        columns = self._columns(connection, "chats")
        if "owner_id" not in columns:
            connection.execute("ALTER TABLE chats ADD COLUMN owner_id TEXT")
            if "client_id" in columns:
                connection.execute("UPDATE chats SET owner_id = client_id")
            else:
                connection.execute("UPDATE chats SET owner_id = ''")
        if "owner_email" not in columns:
            connection.execute("ALTER TABLE chats ADD COLUMN owner_email TEXT DEFAULT ''")
        if "client_id" not in columns:
            connection.execute("ALTER TABLE chats ADD COLUMN client_id TEXT DEFAULT ''")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_chats_owner ON chats(owner_id, updated_at DESC)"
        )

    def _expires_at(self, created_at: datetime) -> datetime:
        return _chat_expiry(created_at)

    def _summary_from_row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "mode": row["mode"],
            "model": row["model"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "expires_at": row["expires_at"],
            "message_count": row["message_count"] if "message_count" in row.keys() else 0,
            "owner_email": row["owner_email"] if "owner_email" in row.keys() else "",
        }

    def create_chat(
        self,
        user_id: str,
        user_email: str,
        title: str,
        mode: str,
        model: str,
    ) -> dict[str, Any]:
        now = utcnow()
        chat_id = uuid.uuid4().hex
        expires_at = self._expires_at(now)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO chats
                    (id, owner_id, owner_email, client_id, title, mode, model,
                     created_at, updated_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    user_id,
                    user_email,
                    user_id,
                    title,
                    mode,
                    model,
                    to_iso(now),
                    to_iso(now),
                    to_iso(expires_at),
                ),
            )
        return _chat_payload(
            chat_id, title, mode, model, now, now, expires_at, 0, user_email
        )

    def list_chats(self, user_id: str) -> list[dict[str, Any]]:
        self.delete_expired()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT c.*, (
                    SELECT COUNT(*) FROM messages m WHERE m.chat_id = c.id
                ) AS message_count
                FROM chats c
                WHERE c.owner_id = ?
                ORDER BY c.updated_at DESC
                LIMIT 60
                """,
                (user_id,),
            ).fetchall()
        return [self._summary_from_row(row) for row in rows]

    def get_chat(self, user_id: str, chat_id: str) -> dict[str, Any] | None:
        now_iso = to_iso(utcnow())
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT c.*, (
                    SELECT COUNT(*) FROM messages m WHERE m.chat_id = c.id
                ) AS message_count
                FROM chats c
                WHERE c.id = ? AND c.owner_id = ?
                """,
                (chat_id, user_id),
            ).fetchone()

            if row is None:
                return None

            if row["expires_at"] <= now_iso:
                connection.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
                connection.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
                return None

            message_rows = connection.execute(
                """
                SELECT id, role, content, mode, sources, note, created_at
                FROM messages
                WHERE chat_id = ?
                ORDER BY created_at ASC
                """,
                (chat_id,),
            ).fetchall()

        payload = self._summary_from_row(row)
        payload["messages"] = [
            {
                "id": message["id"],
                "role": message["role"],
                "content": message["content"],
                "mode": message["mode"],
                "sources": json.loads(message["sources"] or "[]"),
                "note": message["note"],
                "created_at": message["created_at"],
            }
            for message in message_rows
        ]
        return payload

    def add_message(
        self,
        chat_id: str,
        role: str,
        content: str,
        mode: str,
        sources: list[dict[str, str]] | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        now = utcnow()
        message_id = uuid.uuid4().hex
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO messages (id, chat_id, role, content, mode, sources, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    chat_id,
                    role,
                    content,
                    mode,
                    json.dumps(sources or [], ensure_ascii=False),
                    note,
                    to_iso(now),
                ),
            )
            connection.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ?",
                (to_iso(now), chat_id),
            )
        return _message_payload(message_id, role, content, mode, sources, note, now)

    def get_context(self, chat_id: str, limit: int) -> list[dict[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT role, content
                FROM messages
                WHERE chat_id = ? AND role IN ('user', 'assistant')
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (chat_id, max(1, limit)),
            ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]

    def delete_chat(self, user_id: str, chat_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id FROM chats WHERE id = ? AND owner_id = ?",
                (chat_id, user_id),
            ).fetchone()
            if row is None:
                return False
            connection.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
            connection.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        return True

    def clear_chats(self, user_id: str) -> int:
        with self._connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) AS count FROM chats WHERE owner_id = ?",
                (user_id,),
            ).fetchone()["count"]
            connection.execute(
                "DELETE FROM messages WHERE chat_id IN (SELECT id FROM chats WHERE owner_id = ?)",
                (user_id,),
            )
            connection.execute("DELETE FROM chats WHERE owner_id = ?", (user_id,))
        return int(count)

    def delete_expired(self) -> int:
        if settings.chat_ttl_hours <= 0:
            return 0
        now_iso = to_iso(utcnow())
        with self._connect() as connection:
            expired_ids = [
                row["id"]
                for row in connection.execute(
                    "SELECT id FROM chats WHERE expires_at <= ?", (now_iso,)
                ).fetchall()
            ]
            if not expired_ids:
                return 0
            placeholders = ",".join("?" for _ in expired_ids)
            connection.execute(
                f"DELETE FROM messages WHERE chat_id IN ({placeholders})",
                expired_ids,
            )
            connection.execute(
                f"DELETE FROM chats WHERE id IN ({placeholders})",
                expired_ids,
            )
        return len(expired_ids)

    def upsert_profile(
        self,
        uid: str,
        first_name: str,
        last_name: str,
        email: str,
    ) -> dict[str, Any]:
        now = utcnow()
        first = first_name.strip()[:80]
        last = last_name.strip()[:80]
        normalized_email = email.strip()[:200]
        full_name = f"{first} {last}".strip() or normalized_email
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT created_at FROM profiles WHERE uid = ?", (uid,)
            ).fetchone()
            created_at = existing["created_at"] if existing else to_iso(now)
            connection.execute(
                """
                INSERT INTO profiles
                    (uid, first_name, last_name, full_name, email, created_at, updated_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    first_name = excluded.first_name,
                    last_name = excluded.last_name,
                    full_name = excluded.full_name,
                    email = excluded.email,
                    updated_at = excluded.updated_at,
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    uid,
                    first,
                    last,
                    full_name,
                    normalized_email,
                    created_at,
                    to_iso(now),
                    to_iso(now),
                ),
            )
            created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        return _profile_payload(
            uid, first, last, normalized_email, created, now, now
        )

    def get_profile(self, uid: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM profiles WHERE uid = ?", (uid,)
            ).fetchone()
            if row is None:
                return None
            chat_count = connection.execute(
                "SELECT COUNT(*) AS count FROM chats WHERE owner_id = ?", (uid,)
            ).fetchone()["count"]
            message_count = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM messages m
                JOIN chats c ON c.id = m.chat_id
                WHERE c.owner_id = ?
                """,
                (uid,),
            ).fetchone()["count"]
        return _profile_payload(
            row["uid"],
            row["first_name"],
            row["last_name"],
            row["email"],
            datetime.fromisoformat(row["created_at"].replace("Z", "+00:00")),
            datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00")),
            datetime.fromisoformat(row["last_seen_at"].replace("Z", "+00:00")),
            int(chat_count),
            int(message_count),
        )

    def list_profiles(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT p.*,
                    (SELECT COUNT(*) FROM chats c WHERE c.owner_id = p.uid) AS chat_count,
                    (
                        SELECT COUNT(*)
                        FROM messages m
                        JOIN chats c ON c.id = m.chat_id
                        WHERE c.owner_id = p.uid
                    ) AS message_count
                FROM profiles p
                ORDER BY p.created_at DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return [
            _profile_payload(
                row["uid"],
                row["first_name"],
                row["last_name"],
                row["email"],
                datetime.fromisoformat(row["created_at"].replace("Z", "+00:00")),
                datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00")),
                datetime.fromisoformat(row["last_seen_at"].replace("Z", "+00:00")),
                int(row["chat_count"]),
                int(row["message_count"]),
            )
            for row in rows
        ]

    def get_user_memory(
        self,
        user_id: str,
        exclude_chat_id: str | None = None,
        limit: int = 16,
    ) -> list[dict[str, str]]:
        with self._connect() as connection:
            chats = connection.execute(
                """
                SELECT id, title
                FROM chats
                WHERE owner_id = ? AND id != ?
                ORDER BY updated_at DESC
                LIMIT 4
                """,
                (user_id, exclude_chat_id or ""),
            ).fetchall()
            memory: list[dict[str, str]] = []
            for chat in chats:
                rows = connection.execute(
                    """
                    SELECT role, content
                    FROM messages
                    WHERE chat_id = ? AND role IN ('user', 'assistant')
                    ORDER BY created_at DESC
                    LIMIT 4
                    """,
                    (chat["id"],),
                ).fetchall()
                for row in reversed(rows):
                    memory.append(
                        {
                            "chat_title": chat["title"],
                            "role": row["role"],
                            "content": row["content"],
                        }
                    )
        return memory[-max(1, limit) :]

    def stats(self) -> dict[str, int]:
        now_iso = to_iso(utcnow())
        with self._connect() as connection:
            users = connection.execute("SELECT COUNT(*) AS count FROM profiles").fetchone()["count"]
            chats = connection.execute("SELECT COUNT(*) AS count FROM chats").fetchone()["count"]
            messages = connection.execute("SELECT COUNT(*) AS count FROM messages").fetchone()["count"]
            active = connection.execute(
                "SELECT COUNT(*) AS count FROM chats WHERE expires_at > ?", (now_iso,)
            ).fetchone()["count"]
        return {
            "users": int(users),
            "chats": int(chats),
            "messages": int(messages),
            "active_chats": int(active),
        }

    def list_recent_chats(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT c.*, (
                    SELECT COUNT(*) FROM messages m WHERE m.chat_id = c.id
                ) AS message_count
                FROM chats c
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return [self._summary_from_row(row) for row in rows]


class FirestoreStore(Store):
    """Firestore storage.

    ``mode`` is either ``admin`` (service-account / Admin SDK, bypasses
    security rules) or ``token`` (the signed-in user's verified ID token,
    constrained by the rules in firebase/firestore.rules).
    """

    name = "firestore"

    def __init__(self, client: Any, mode: str = "admin") -> None:
        self.db = client
        self.mode = mode

    def _expires_at(self, created_at: datetime) -> datetime:
        return _chat_expiry(created_at)

    def _summary(self, chat_id: str, data: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": chat_id,
            "title": data.get("title", "New chat"),
            "mode": data.get("mode", "chat"),
            "model": data.get("model", ""),
            "created_at": to_iso(data["created_at"]),
            "updated_at": to_iso(data["updated_at"]),
            "expires_at": to_iso(data["expires_at"]),
            "message_count": int(data.get("message_count", 0)),
            "owner_email": data.get("owner_email", ""),
        }

    def _message(self, message_id: str, data: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": message_id,
            "role": data.get("role", "assistant"),
            "content": data.get("content", ""),
            "mode": data.get("mode", "chat"),
            "sources": data.get("sources", []),
            "note": data.get("note"),
            "created_at": to_iso(data["created_at"]),
        }

    def _profile(
        self,
        uid: str,
        data: dict[str, Any],
        chat_count: int = 0,
        message_count: int = 0,
    ) -> dict[str, Any]:
        return _profile_payload(
            uid,
            data.get("first_name", ""),
            data.get("last_name", ""),
            data.get("email", ""),
            data.get("created_at", utcnow()),
            data.get("updated_at", utcnow()),
            data.get("last_seen_at", utcnow()),
            chat_count,
            message_count,
        )

    def _delete_chat_doc(self, chat_ref: Any, owner_id: str = "") -> None:
        chat_id = chat_ref.id
        if not owner_id:
            snapshot = chat_ref.get()
            if snapshot.exists:
                owner_id = str((snapshot.to_dict() or {}).get("owner_id") or "")
        if owner_id:
            memory = (
                self.db.collection("users")
                .document(owner_id)
                .collection("messages")
                .where("chat_id", "==", chat_id)
                .stream()
            )
            for message in memory:
                message.reference.delete()
        for message in chat_ref.collection("messages").stream():
            message.reference.delete()
        chat_ref.delete()

    def _count_query(self, query: Any) -> int:
        try:
            result = query.count().get()
            return int(result[0][0].value)
        except Exception:
            return len(list(query.stream()))

    def create_chat(
        self,
        user_id: str,
        user_email: str,
        title: str,
        mode: str,
        model: str,
    ) -> dict[str, Any]:
        now = utcnow()
        expires_at = self._expires_at(now)
        chat_id = uuid.uuid4().hex
        self.db.collection("chats").document(chat_id).set(
            {
                "owner_id": user_id,
                "owner_email": user_email,
                "client_id": user_id,
                "title": title,
                "mode": mode,
                "model": model,
                "created_at": now,
                "updated_at": now,
                "expires_at": expires_at,
                "message_count": 0,
            }
        )
        return _chat_payload(
            chat_id, title, mode, model, now, now, expires_at, 0, user_email
        )

    def list_chats(self, user_id: str) -> list[dict[str, Any]]:
        now = utcnow()
        chats: list[dict[str, Any]] = []
        expired: list[tuple[Any, str]] = []

        for snapshot in (
            self.db.collection("chats").where("owner_id", "==", user_id).stream()
        ):
            data = snapshot.to_dict() or {}
            if data.get("expires_at") and data["expires_at"] <= now:
                expired.append(
                    (snapshot.reference, str(data.get("owner_id") or user_id))
                )
                continue
            chats.append(self._summary(snapshot.id, data))

        for chat_ref, owner_id in expired:
            self._delete_chat_doc(chat_ref, owner_id)

        chats.sort(key=lambda chat: chat["updated_at"], reverse=True)
        return chats[:60]

    def get_chat(self, user_id: str, chat_id: str) -> dict[str, Any] | None:
        chat_ref = self.db.collection("chats").document(chat_id)
        snapshot = chat_ref.get()
        if not snapshot.exists:
            return None

        data = snapshot.to_dict() or {}
        if data.get("owner_id") != user_id:
            return None

        if data.get("expires_at") and data["expires_at"] <= utcnow():
            self._delete_chat_doc(chat_ref, str(data.get("owner_id") or user_id))
            return None

        messages = [
            self._message(message.id, message.to_dict() or {})
            for message in chat_ref.collection("messages").order_by("created_at").stream()
        ]
        payload = self._summary(snapshot.id, data)
        payload["messages"] = messages
        return payload

    def add_message(
        self,
        chat_id: str,
        role: str,
        content: str,
        mode: str,
        sources: list[dict[str, str]] | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        from firebase_admin import firestore

        now = utcnow()
        message_id = uuid.uuid4().hex
        chat_ref = self.db.collection("chats").document(chat_id)
        chat_snapshot = chat_ref.get()
        chat_data = chat_snapshot.to_dict() or {} if chat_snapshot.exists else {}
        chat_ref.collection("messages").document(message_id).set(
            {
                "role": role,
                "content": content,
                "mode": mode,
                "sources": sources or [],
                "note": note,
                "created_at": now,
            }
        )
        chat_ref.update(
            {
                "updated_at": now,
                "message_count": firestore.Increment(1),
            }
        )

        owner_id = str(chat_data.get("owner_id") or "").strip()
        if owner_id:
            self.db.collection("users").document(owner_id).collection("messages").document(
                message_id
            ).set(
                {
                    "chat_id": chat_id,
                    "chat_title": chat_data.get("title", "Chat"),
                    "role": role,
                    "content": content,
                    "mode": mode,
                    "created_at": now,
                }
            )

        return _message_payload(message_id, role, content, mode, sources, note, now)

    def get_context(self, chat_id: str, limit: int) -> list[dict[str, str]]:
        from firebase_admin import firestore

        docs = (
            self.db.collection("chats")
            .document(chat_id)
            .collection("messages")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(max(1, limit))
            .stream()
        )
        messages = [
            {
                "role": doc.to_dict().get("role", "assistant"),
                "content": doc.to_dict().get("content", ""),
            }
            for doc in docs
        ]
        return list(reversed(messages))

    def delete_chat(self, user_id: str, chat_id: str) -> bool:
        chat_ref = self.db.collection("chats").document(chat_id)
        snapshot = chat_ref.get()
        if not snapshot.exists:
            return False
        data = snapshot.to_dict() or {}
        if data.get("owner_id") != user_id:
            return False
        self._delete_chat_doc(chat_ref, user_id)
        return True

    def clear_chats(self, user_id: str) -> int:
        count = 0
        for snapshot in (
            self.db.collection("chats").where("owner_id", "==", user_id).stream()
        ):
            self._delete_chat_doc(snapshot.reference, user_id)
            count += 1
        return count

    def delete_expired(self) -> int:
        if settings.chat_ttl_hours <= 0:
            return 0
        expired = list(
            self.db.collection("chats")
            .where("expires_at", "<=", utcnow())
            .limit(200)
            .stream()
        )
        for snapshot in expired:
            data = snapshot.to_dict() or {}
            self._delete_chat_doc(snapshot.reference, str(data.get("owner_id") or ""))
        return len(expired)

    def upsert_profile(
        self,
        uid: str,
        first_name: str,
        last_name: str,
        email: str,
    ) -> dict[str, Any]:
        now = utcnow()
        first = first_name.strip()[:80]
        last = last_name.strip()[:80]
        normalized_email = email.strip()[:200]
        doc_ref = self.db.collection("users").document(uid)
        snapshot = doc_ref.get()
        existing = snapshot.to_dict() or {} if snapshot.exists else {}
        created_at = existing.get("created_at") or now
        full_name = f"{first} {last}".strip() or normalized_email

        doc_ref.set(
            {
                "uid": uid,
                "first_name": first,
                "last_name": last,
                "full_name": full_name,
                "email": normalized_email,
                "created_at": created_at,
                "updated_at": now,
                "last_seen_at": now,
            },
            merge=True,
        )
        return _profile_payload(
            uid, first, last, normalized_email, created_at, now, now
        )

    def get_profile(self, uid: str) -> dict[str, Any] | None:
        snapshot = self.db.collection("users").document(uid).get()
        if not snapshot.exists:
            return None
        chat_count = self._count_query(
            self.db.collection("chats").where("owner_id", "==", uid)
        )
        message_count = self._count_query(
            self.db.collection("users").document(uid).collection("messages")
        )
        return self._profile(uid, snapshot.to_dict() or {}, chat_count, message_count)

    def list_profiles(self, limit: int = 50) -> list[dict[str, Any]]:
        profiles: list[dict[str, Any]] = []
        snapshots = (
            self.db.collection("users")
            .order_by("created_at", direction="DESCENDING")
            .limit(max(1, limit))
            .stream()
        )
        for snapshot in snapshots:
            data = snapshot.to_dict() or {}
            chat_count = self._count_query(
                self.db.collection("chats").where("owner_id", "==", snapshot.id)
            )
            message_count = self._count_query(
                self.db.collection("users").document(snapshot.id).collection("messages")
            )
            profiles.append(self._profile(snapshot.id, data, chat_count, message_count))
        return profiles

    def get_user_memory(
        self,
        user_id: str,
        exclude_chat_id: str | None = None,
        limit: int = 16,
    ) -> list[dict[str, str]]:
        from firebase_admin import firestore

        docs = (
            self.db.collection("users")
            .document(user_id)
            .collection("messages")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(max(4, limit * 2))
            .stream()
        )
        memory: list[dict[str, str]] = []
        for doc in docs:
            data = doc.to_dict() or {}
            if exclude_chat_id and data.get("chat_id") == exclude_chat_id:
                continue
            memory.append(
                {
                    "chat_title": str(data.get("chat_title") or "Earlier chat"),
                    "role": str(data.get("role") or "assistant"),
                    "content": str(data.get("content") or ""),
                }
            )
        return list(reversed(memory))[-max(1, limit) :]

    def stats(self) -> dict[str, int]:
        users = self._count_query(self.db.collection("users"))
        chats = self._count_query(self.db.collection("chats"))
        messages = 0
        active = 0
        now = utcnow()
        for snapshot in self.db.collection("chats").limit(1000).stream():
            data = snapshot.to_dict() or {}
            messages += int(data.get("message_count", 0))
            expires_at = data.get("expires_at")
            if expires_at and expires_at > now:
                active += 1
        return {
            "users": users,
            "chats": chats,
            "messages": messages,
            "active_chats": active,
        }

    def list_recent_chats(self, limit: int = 20) -> list[dict[str, Any]]:
        chats = [
            self._summary(snapshot.id, snapshot.to_dict() or {})
            for snapshot in (
                self.db.collection("chats")
                .order_by("updated_at", direction="DESCENDING")
                .limit(max(1, limit))
                .stream()
            )
        ]
        return chats


_store: Store | None = None


def _build_firestore_store() -> Store | None:
    mode = settings.firestore_token_mode
    if mode in {"off", "sqlite", "disabled"}:
        return None

    if mode in {"auto", "admin"}:
        try:
            from .firebase_auth import get_firestore_client

            client = get_firestore_client()
            if client is not None:
                return FirestoreStore(client, mode="admin")
            if mode == "admin":
                logger.error(
                    "FIRESTORE_TOKEN_MODE=admin but no service-account credentials exist."
                )
                return None
        except Exception:
            logger.exception("Firestore Admin SDK could not be initialised.")
            if mode == "admin":
                return None

    if mode in {"auto", "token"}:
        try:
            from .firebase_auth import get_request_firestore_client

            client = get_request_firestore_client()
            if client is not None:
                return FirestoreStore(client, mode="token")
        except Exception:
            logger.exception("Token-backed Firestore could not be initialised.")

    logger.warning("Firestore unavailable; using local SQLite instead.")
    return None


def get_store() -> Store:
    global _store
    if _store is not None:
        return _store

    firestore_store = _build_firestore_store()
    if firestore_store is not None:
        _store = firestore_store
        logger.info("Haku storage: Firestore (%s auth)", getattr(_store, "mode", "admin"))
    else:
        _store = SQLiteStore(settings.database_path)
        logger.info("Haku storage: SQLite at %s", settings.database_path)
    return _store
