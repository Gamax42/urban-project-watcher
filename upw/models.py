"""SQLAlchemy ORM models. All timestamps are naive UTC (see ``db.utcnow``).

Columns holding a fixed set of values are plain strings in the database; the ``StrEnum`` classes
below list those values. Members compare equal to their string, so templates and stored rows can
use either.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from upw.db import utcnow


class Role(StrEnum):
    ADMIN = "admin"
    USER = "user"


class RunMode(StrEnum):
    QUICK = "quick"  # first page only
    FULL = "full"  # every page
    REPROCESS = "reprocess"  # archived pages, no network


class RunTrigger(StrEnum):
    SCHEDULED = "scheduled"
    MANUAL = "manual"
    STARTUP = "startup"


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCESS = "success"
    NOT_MODIFIED = "not_modified"
    PARTIAL = "partial"
    FAILED = "failed"


class Breaker(StrEnum):
    """Safety breaker tripped by a run."""

    NEW_FLOOD = "new_flood"  # unusually many new announcements: their alerts are held
    REMOVAL_FLOOD = "removal_flood"  # unusually many disappearances: removals are postponed


class ChangeType(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    REMOVED = "removed"
    REAPPEARED = "reappeared"
    REPLACED = "replaced"
    OVERRIDE = "override"  # manual correction by an administrator


class GeocodeStatus(StrEnum):
    PENDING = "pending"
    OK = "ok"
    APPROXIMATE = "approximate"
    FAILED = "failed"
    MANUAL = "manual"


class Precision(StrEnum):
    HOUSE = "house"
    STREET = "street"
    LOCALITY = "locality"


class MatchType(StrEnum):
    TEXT = "text"
    RADIUS = "radius"


class NotificationStatus(StrEnum):
    PENDING = "pending"
    HELD = "held"  # waiting for an administrator after the new-announcement breaker tripped
    SENT = "sent"
    FAILED = "failed"
    DISCARDED = "discarded"


class Base(DeclarativeBase):
    pass


class Setting(Base):
    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=True)


class MonitorState(Base):
    """Run-level monitoring conditions, so each problem is notified once until it is resolved."""

    __tablename__ = "monitor_state"

    key: Mapped[str] = mapped_column(String(150), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    details: Mapped[Any] = mapped_column(JSON, nullable=True)


class Municipality(Base):
    __tablename__ = "municipality"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    connector_code: Mapped[str] = mapped_column(String(50))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Announcement(Base):
    __tablename__ = "announcement"
    __table_args__ = (UniqueConstraint("municipality_id", "source_id", name="uq_announcement_source"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    municipality_id: Mapped[int] = mapped_column(ForeignKey("municipality.id"), index=True)
    source_id: Mapped[str] = mapped_column(String(200))
    source_aliases: Mapped[list] = mapped_column(JSON, default=list)

    file_number_raw: Mapped[str | None] = mapped_column(String(100), nullable=True)
    file_number_key: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    address_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    address_normalized: Mapped[str | None] = mapped_column(Text, nullable=True)
    postcode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    locality: Mapped[str | None] = mapped_column(String(100), nullable=True)
    locality_key: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject_normalized: Mapped[str | None] = mapped_column(Text, nullable=True)

    claim_start: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    claim_end: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    claim_start_raw: Mapped[str | None] = mapped_column(String(100), nullable=True)
    claim_end_raw: Mapped[str | None] = mapped_column(String(100), nullable=True)
    date_corrected: Mapped[bool] = mapped_column(Boolean, default=False)
    date_correction: Mapped[str | None] = mapped_column(String(50), nullable=True)

    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    position_precision: Mapped[str | None] = mapped_column(String(20), nullable=True)  # Precision

    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    missing_full_runs: Mapped[int] = mapped_column(Integer, default=0)

    initial_import: Mapped[bool] = mapped_column(Boolean, default=False)
    alert_eligible: Mapped[bool] = mapped_column(Boolean, default=True)
    data_warning: Mapped[str | None] = mapped_column(Text, nullable=True)
    field_overrides: Mapped[dict] = mapped_column(JSON, default=dict)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    current_version: Mapped[int] = mapped_column(Integer, default=1)

    municipality: Mapped[Municipality] = relationship()
    addresses: Mapped[list[AnnouncementAddress]] = relationship(
        back_populates="announcement",
        order_by="AnnouncementAddress.position",
        cascade="all, delete-orphan",
    )
    versions: Mapped[list[AnnouncementVersion]] = relationship(
        back_populates="announcement",
        order_by="AnnouncementVersion.version.desc()",
        cascade="all, delete-orphan",
    )

    def append_version(self, change_type: ChangeType, detected_at: datetime, *, raw_payload: Any,
                       scrape_run_id: int | None = None, **values: Any) -> AnnouncementVersion:
        """Record a new version; ``values`` are the version's columns (file_number_raw, address_raw...)."""
        self.current_version = (self.current_version or 0) + 1 if self.versions else 1
        version = AnnouncementVersion(version=self.current_version, change_type=change_type,
                                      detected_at=detected_at, raw_payload=raw_payload,
                                      scrape_run_id=scrape_run_id, **values)
        self.versions.append(version)
        return version

    @property
    def all_source_ids(self) -> list[str]:
        return [self.source_id, *(self.source_aliases or [])]

    @property
    def warning_codes(self) -> list[str]:
        return [c for c in (self.data_warning or "").split(";") if c]


class AnnouncementAddress(Base):
    __tablename__ = "announcement_address"

    id: Mapped[int] = mapped_column(primary_key=True)
    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcement.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    raw: Mapped[str] = mapped_column(Text)
    street: Mapped[str | None] = mapped_column(Text, nullable=True)
    numbers: Mapped[list] = mapped_column(JSON, default=list)
    street_normalized: Mapped[str | None] = mapped_column(Text, nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    geocode_status: Mapped[str] = mapped_column(String(20), default=GeocodeStatus.PENDING)  # GeocodeStatus
    geocode_precision: Mapped[str | None] = mapped_column(String(20), nullable=True)  # Precision
    geocode_attempts: Mapped[int] = mapped_column(Integer, default=0)
    geocoded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    announcement: Mapped[Announcement] = relationship(back_populates="addresses")


class AnnouncementVersion(Base):
    __tablename__ = "announcement_version"

    id: Mapped[int] = mapped_column(primary_key=True)
    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcement.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    file_number_raw: Mapped[str | None] = mapped_column(String(100), nullable=True)
    address_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    claim_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    claim_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_payload: Mapped[Any] = mapped_column(JSON, nullable=True)
    change_type: Mapped[str] = mapped_column(String(20))  # ChangeType
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    scrape_run_id: Mapped[int | None] = mapped_column(ForeignKey("scrape_run.id", ondelete="SET NULL"), nullable=True)

    announcement: Mapped[Announcement] = relationship(back_populates="versions")


class ScrapeRun(Base):
    __tablename__ = "scrape_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    municipality_id: Mapped[int] = mapped_column(ForeignKey("municipality.id"), index=True)
    mode: Mapped[str] = mapped_column(String(20))  # RunMode
    trigger: Mapped[str] = mapped_column(String(20), default=RunTrigger.SCHEDULED)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=RunStatus.RUNNING)  # RunStatus
    complete: Mapped[bool] = mapped_column(Boolean, default=False)
    pages_read: Mapped[int] = mapped_column(Integer, default=0)
    found: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    removed: Mapped[int] = mapped_column(Integer, default=0)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    breaker_tripped: Mapped[str | None] = mapped_column(String(30), nullable=True)  # Breaker
    log: Mapped[str | None] = mapped_column(Text, nullable=True)  # progress log of the run

    municipality: Mapped[Municipality] = relationship()


class ScrapePage(Base):
    __tablename__ = "scrape_page"

    id: Mapped[int] = mapped_column(primary_key=True)
    scrape_run_id: Mapped[int] = mapped_column(ForeignKey("scrape_run.id", ondelete="CASCADE"), index=True)
    page_index: Mapped[int] = mapped_column(Integer, default=0)
    url: Mapped[str] = mapped_column(Text, index=True)
    http_status: Mapped[int] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    etag: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_modified: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_gzip: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)


class Anomaly(Base):
    __tablename__ = "anomaly"

    id: Mapped[int] = mapped_column(primary_key=True)
    municipality_id: Mapped[int | None] = mapped_column(ForeignKey("municipality.id"), nullable=True)
    announcement_id: Mapped[int | None] = mapped_column(
        ForeignKey("announcement.id", ondelete="SET NULL"), nullable=True, index=True
    )
    scrape_run_id: Mapped[int | None] = mapped_column(ForeignKey("scrape_run.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(50), index=True)  # anomalies.AnomalyKind
    dedupe_key: Mapped[str | None] = mapped_column(String(300), nullable=True, index=True)
    details: Mapped[Any] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    acknowledged_by_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"), nullable=True)

    announcement: Mapped[Announcement | None] = relationship()


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    display_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20), default=Role.USER)  # Role
    locale: Mapped[str] = mapped_column(String(10), default="en")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    channels: Mapped[list[NotificationChannel]] = relationship(
        back_populates="user", cascade="all, delete-orphan", order_by="NotificationChannel.id"
    )
    alerts: Mapped[list[Alert]] = relationship(back_populates="user", cascade="all, delete-orphan", order_by="Alert.id")

    @property
    def is_admin(self) -> bool:
        return self.role == Role.ADMIN

    @property
    def label(self) -> str:
        return self.display_name or self.email


class NotificationChannel(Base):
    __tablename__ = "notification_channel"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(20))  # email | discord
    target: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(String(200), default="")
    # Language of the messages sent to this channel, chosen when it is added (account language by default).
    locale: Mapped[str] = mapped_column(String(10), default="en")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="channels")


alert_channel = Table(
    "alert_channel",
    Base.metadata,
    Column("alert_id", ForeignKey("alert.id", ondelete="CASCADE"), primary_key=True),
    Column("channel_id", ForeignKey("notification_channel.id", ondelete="CASCADE"), primary_key=True),
)


class Alert(Base):
    __tablename__ = "alert"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    municipality_id: Mapped[int | None] = mapped_column(ForeignKey("municipality.id"), nullable=True)
    match_type: Mapped[str] = mapped_column(String(20))  # MatchType
    query_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    query_normalized: Mapped[str | None] = mapped_column(Text, nullable=True)
    center_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    radius_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="alerts")
    municipality: Mapped[Municipality | None] = relationship()
    channels: Mapped[list[NotificationChannel]] = relationship(secondary=alert_channel)


class Notification(Base):
    __tablename__ = "notification"
    __table_args__ = (UniqueConstraint("alert_id", "announcement_id", "channel_id", name="uq_notification"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alert.id", ondelete="CASCADE"), index=True)
    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcement.id", ondelete="CASCADE"), index=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("notification_channel.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default=NotificationStatus.PENDING, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    alert: Mapped[Alert] = relationship()
    announcement: Mapped[Announcement] = relationship()
    channel: Mapped[NotificationChannel] = relationship()


class GeocodeCache(Base):
    __tablename__ = "geocode_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    query: Mapped[Any] = mapped_column(JSON)
    result: Mapped[Any] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
