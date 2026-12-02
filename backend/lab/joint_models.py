from datetime import date

from sqlalchemy import Boolean, Date, ForeignKey, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


class JointPanel(Base):
    __tablename__ = "joint_panels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reference: Mapped[str] = mapped_column(String(16), unique=True)
    title: Mapped[str] = mapped_column(String(64))
    cutoff_day: Mapped[date] = mapped_column(Date)
    budget: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), index=True)
    requested_by: Mapped[str] = mapped_column(String(32))
    issued_by: Mapped[str | None] = mapped_column(String(32))
    explanation: Mapped[str | None] = mapped_column(String(300))
    metrics: Mapped[dict | None] = mapped_column(JSON)
    items: Mapped[list["JointItem"]] = relationship(lazy="selectin", cascade="all, delete-orphan")
    legs: Mapped[list["JointLeg"]] = relationship(lazy="selectin", cascade="all, delete-orphan")


class JointItem(Base):
    __tablename__ = "joint_items"
    __table_args__ = (
        UniqueConstraint("joint_id", "measure_id", name="one_measure_per_joint"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    joint_id: Mapped[int] = mapped_column(ForeignKey("joint_panels.id"))
    measure_id: Mapped[int] = mapped_column(ForeignKey("measures.id"))
    selected: Mapped[bool] = mapped_column(Boolean)


class JointLeg(Base):
    __tablename__ = "joint_legs"
    __table_args__ = (
        UniqueConstraint("joint_id", "series_id", name="one_leg_per_joint_series"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    joint_id: Mapped[int] = mapped_column(ForeignKey("joint_panels.id"), index=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id"), index=True)
    # The active version observed when the joint candidate was filed.
    base_panel_id: Mapped[int | None] = mapped_column(ForeignKey("panels.id"))
    # The per-series trial panel produced by the shared fit.
    panel_id: Mapped[int | None] = mapped_column(ForeignKey("panels.id"), unique=True)


class JointLink(Base):
    """A series pair currently switched together by an issued joint panel."""

    __tablename__ = "joint_links"
    __table_args__ = (
        UniqueConstraint("series_a_id", "series_b_id", name="one_link_per_series_pair"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series_a_id: Mapped[int] = mapped_column(ForeignKey("series.id"), index=True)
    series_b_id: Mapped[int] = mapped_column(ForeignKey("series.id"), index=True)
    joint_id: Mapped[int] = mapped_column(ForeignKey("joint_panels.id"))

