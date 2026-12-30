from sqlalchemy import JSON, Column, Float, ForeignKey, Index, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


class Delivery(Base):
    __tablename__ = "deliveries"
    id = Column(String(36), primary_key=True)
    idempotency_key = Column(String(200), unique=True, nullable=False)
    endpoint = Column(String(100), nullable=False)
    payload = Column(JSON, nullable=False)
    status = Column(String(20), nullable=False)
    attempt = Column(Integer, default=0, nullable=False)
    due_at = Column(Float, nullable=False)
    lease_until = Column(Float, nullable=True)
    lease_token = Column(String(36), nullable=True)
    __table_args__ = (Index("ix_delivery_due", "status", "due_at"),)


class Attempt(Base):
    __tablename__ = "attempts"
    delivery_id = Column(String(36), ForeignKey("deliveries.id"), primary_key=True)
    number = Column(Integer, primary_key=True)
    started_at = Column(Float, nullable=False)
    finished_at = Column(Float)
    http_status = Column(Integer)
    outcome = Column(String(30), nullable=False)
    detail = Column(Text)


def open_database(url):
    engine = create_engine(url, pool_pre_ping=True)
    return engine, sessionmaker(engine, expire_on_commit=False)


if __name__ == "__main__":
    from .config import Settings

    engine, _ = open_database(Settings.from_env().database_url)
    Base.metadata.create_all(engine)
