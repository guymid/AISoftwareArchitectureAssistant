from sqlalchemy.orm import Session


class BaseRepository:
    """Generic repository over a SQLAlchemy session."""

    def __init__(self, session: Session):
        self.session = session

    def add(self, entity):
        self.session.add(entity)
        return entity
