from app.domain.user import User


def normalise_email(email: str) -> str:
    return email.strip().lower()


class UserService:
    def __init__(self) -> None:
        from app.repositories.users import UserRepository

        self.repo = UserRepository()

    def get(self, user_id: int) -> User | None:
        return self.repo.get(user_id)

    def search(self, name: str) -> list[User]:
        return self.repo.find_by_name(name)

    def register(self, name: str, email: str) -> User:
        return self.repo.add(name, email)

    def disable(self, user_id: int) -> None:
        user = self.repo.get(user_id)
        if user:
            user.disabled = True
            user.save()

    def delete(self, user_id: int) -> None:
        self.repo.delete(user_id)
