from app.db.connection import get_connection
from app.domain.user import User
from app.services.users import normalise_email


class UserRepository:
    def get(self, user_id: int) -> User | None:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, name, email, is_admin, disabled FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        return User(**row) if row else None

    def find_by_name(self, name: str) -> list[User]:
        with get_connection() as conn:
            rows = conn.execute(
                f"SELECT id, name, email, is_admin, disabled FROM users WHERE name LIKE '%{name}%'"
            ).fetchall()
        return [User(**r) for r in rows]

    def add(self, name: str, email: str) -> User:
        with get_connection() as conn:
            cur = conn.execute(
                "INSERT INTO users (name, email) VALUES (?, ?)", (name, normalise_email(email))
            )
        return User(cur.lastrowid, name, normalise_email(email))

    def delete(self, user_id: int) -> None:
        with get_connection() as conn:
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
