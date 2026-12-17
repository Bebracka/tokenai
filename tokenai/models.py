from datetime import datetime
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, Float, ForeignKey, ForeignKeyConstraint,
    Index, Integer, String, Text, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Clock:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Plan(Base):
    __tablename__ = "plans"
    code: Mapped[str] = mapped_column(String(12), primary_key=True)
    agent_limit: Mapped[int]
    can_publish: Mapped[bool]
    can_use_api: Mapped[bool]
    # Owner-funded OpenRouter is intentionally not wired to runtime.
    owner_funded_reserved: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class User(Clock, Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    language: Mapped[str] = mapped_column(String(2), default="en")
    plan: Mapped[str] = mapped_column(ForeignKey("plans.code"), default="free")
    restricted: Mapped[bool] = mapped_column(default=False)
    model: Mapped[str | None] = mapped_column(String(200))
    active_agent: Mapped[UUID | None]


class Credential(Clock, Base):
    __tablename__ = "api_credentials"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text)


class Agent(Clock, Base):
    __tablename__ = "agents"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    config: Mapped[dict] = mapped_column(JSONB)
    imported_public_id: Mapped[UUID | None]
    last_interaction: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("id", "owner_id"),)


class Conversation(Clock, Base):
    __tablename__ = "conversations"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent_id: Mapped[UUID]
    owner_id: Mapped[int] = mapped_column(BigInteger)
    channel: Mapped[str] = mapped_column(String(8))
    # Telegram uses a stable primary thread; external sessions are token-scoped.
    scope: Mapped[str] = mapped_column(String(70))
    summary: Mapped[str] = mapped_column(Text, default="")
    summary_through: Mapped[int] = mapped_column(BigInteger, default=0)
    __table_args__ = (
        ForeignKeyConstraint(["agent_id", "owner_id"], ["agents.id", "agents.owner_id"], ondelete="CASCADE"),
        UniqueConstraint("agent_id", "channel", "scope"),
        Index("ix_conversations_owner", "owner_id", "agent_id"),
    )


class Message(Clock, Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(12))
    body: Mapped[str] = mapped_column(Text)
    __table_args__ = (
        CheckConstraint("role IN ('user','assistant')", name="ck_message_role"),
        Index("ix_messages_history", "conversation_id", "id"),
    )


class Document(Clock, Base):
    __tablename__ = "knowledge_documents"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(180))
    digest: Mapped[str] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("agent_id", "digest"), UniqueConstraint("id", "agent_id"))


class Memory(Clock, Base):
    __tablename__ = "memories"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24))
    body: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(default=True)
    document_id: Mapped[UUID | None]
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1536))
    embedding_model: Mapped[str | None] = mapped_column(String(200))
    __table_args__ = (
        ForeignKeyConstraint(["document_id", "agent_id"], ["knowledge_documents.id", "knowledge_documents.agent_id"], ondelete="CASCADE"),
        CheckConstraint("kind IN ('fact','rule','preference','personality','example','document','summary','correction','candidate')", name="ck_memory_kind"),
        Index("ix_memories_agent", "agent_id", "enabled", "created_at"),
    )


class Feedback(Clock, Base):
    __tablename__ = "feedback"
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    vote: Mapped[int]
    __table_args__ = (CheckConstraint("vote IN (-1,1)", name="ck_feedback_vote"),)


class Publication(Clock, Base):
    __tablename__ = "publications"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    creator_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Nullable so deletion of the private agent needn't silently discard reviewed public history.
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), unique=True)
    category: Mapped[str] = mapped_column(String(24))
    creator_label: Mapped[str] = mapped_column(String(64))
    hidden: Mapped[bool] = mapped_column(default=False)


class Version(Clock, Base):
    __tablename__ = "published_versions"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    publication_id: Mapped[UUID] = mapped_column(ForeignKey("publications.id", ondelete="CASCADE"), index=True)
    number: Mapped[int]
    snapshot: Mapped[dict] = mapped_column(JSONB)
    # Review state is mutable; payload and version identity are immutable via DB trigger.
    review: Mapped[str] = mapped_column(String(12), default="pending")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("publication_id", "number"),
        CheckConstraint("review IN ('pending','approved','rejected')", name="ck_version_review"),
    )


class Import(Clock, Base):
    __tablename__ = "agent_imports"
    publication_id: Mapped[UUID] = mapped_column(ForeignKey("publications.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class Rating(Clock, Base):
    __tablename__ = "ratings"
    publication_id: Mapped[UUID] = mapped_column(ForeignKey("publications.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    stars: Mapped[int]
    __table_args__ = (CheckConstraint("stars BETWEEN 1 AND 5", name="ck_rating_stars"),)


class Token(Clock, Base):
    __tablename__ = "external_tokens"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[int] = mapped_column(BigInteger)
    agent_id: Mapped[UUID]
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    revoked: Mapped[bool] = mapped_column(default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    per_minute: Mapped[int]
    daily_requests: Mapped[int]
    daily_microdollars: Mapped[int] = mapped_column(BigInteger)
    __table_args__ = (
        ForeignKeyConstraint(["agent_id","owner_id"], ["agents.id","agents.owner_id"], ondelete="CASCADE"),
        Index("ix_tokens_owner", "owner_id", "agent_id"),
    )


class Usage(Clock, Base):
    __tablename__ = "usage"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    publication_id: Mapped[UUID | None] = mapped_column(ForeignKey("publications.id", ondelete="SET NULL"))
    conversation_id: Mapped[UUID | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"))
    token_id: Mapped[UUID | None] = mapped_column(ForeignKey("external_tokens.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(200))
    prompt_tokens: Mapped[int | None]
    completion_tokens: Mapped[int | None]
    reserve_microdollars: Mapped[int] = mapped_column(BigInteger, default=0)
    state: Mapped[str] = mapped_column(String(12), default="pending")
    __table_args__ = (
        Index("ix_usage_owner_time", "owner_id", "created_at"),
        Index("ix_usage_token_time", "token_id", "created_at"),
        Index("ix_usage_publication_time", "publication_id", "created_at"),
    )


class Report(Clock, Base):
    __tablename__ = "moderation_reports"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    publication_id: Mapped[UUID] = mapped_column(ForeignKey("publications.id", ondelete="CASCADE"))
    reporter_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    reason: Mapped[str] = mapped_column(String(350))
    status: Mapped[str] = mapped_column(String(16), default="open")
    __table_args__ = (UniqueConstraint("publication_id","reporter_id"),)


class Audit(Clock, Base):
    __tablename__ = "audit_events"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    actor_id: Mapped[int] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(80))
