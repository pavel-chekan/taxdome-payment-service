from __future__ import annotations

from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Firm(Base):
    __tablename__ = "firms"
    __table_args__ = (CheckConstraint("balance_cents >= 0", name="balance_cents_non_negative"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    balance_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, unique=True)
