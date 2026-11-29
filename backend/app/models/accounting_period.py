from datetime import datetime
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class AccountingPeriod(Base):
    """Kỳ khóa sổ kế toán theo Tháng/Năm cho từng Nhà phân phối (tùy chọn chi tiết theo Công ty/MST)."""

    __tablename__ = "accounting_periods"
    __table_args__ = (
        Index("ix_acc_periods_dist_ym", "distributor_id", "year", "month"),
        Index("ix_acc_periods_dist_comp_ym", "distributor_id", "company_id", "year", "month"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int] = mapped_column(
        ForeignKey("distributors.id", ondelete="CASCADE"), nullable=False, index=True
    )
    company_id: Mapped[int | None] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=True, index=True
    )
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    is_locked: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    locked_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    unlocked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    unlocked_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    unlock_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    distributor = relationship("Distributor")
    company = relationship("Company")
