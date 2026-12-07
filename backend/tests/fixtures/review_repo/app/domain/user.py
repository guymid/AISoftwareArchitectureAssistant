from dataclasses import dataclass

from app.db.connection import get_connection


@dataclass
class User:
    id: int
    name: str
    email: str
    is_admin: bool = False
    disabled: bool = False

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "email": self.email, "disabled": self.disabled}

    def save(self) -> None:
        with get_connection() as conn:
            conn.execute(
                "UPDATE users SET name = ?, email = ?, disabled = ? WHERE id = ?",
                (self.name, self.email, self.disabled, self.id),
            )
