from sqlalchemy import (
    Boolean, Integer, Numeric, String, Text, ForeignKey, Date, DateTime, JSON,
    Index, UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from app.database import Base
from datetime import date, datetime, timezone

#SQLAlchemy model Represents the database.
#Python class that represents one table in your database. Each class attribute maps to one column. It's the bridge that lets you write Python code instead of raw SQL strings to interact with the database.


class Property(Base):
    __tablename__ = "properties"#__tablename__ is you explicitly telling it: "when you generate SQL for this class — SELECT, INSERT, UPDATE, whatever — target the table literally named properties."
    # Concretely, this line is what makes this SQL work when you later call db.query(Property):
    __table_args__ = (
        Index("ix_properties_auction_date", "auction_date"),
        Index("ix_properties_foreclosure_status", "foreclosure_status"),
        Index("ix_properties_property_type", "property_type"),
    )
    user_id: Mapped[int] = mapped_column("userid",Integer,ForeignKey("users.id"),nullable=False)

    user: Mapped["User"] = relationship(
        back_populates="properties")

    valuations: Mapped[list["PropertyValuation"]] = relationship(
    back_populates="property"#This lets SQLAlchemy naturally express “this property has many valuation records.”
)
    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    address: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True,
    )

    city: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    locality: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )
    price: Mapped[float | None] = mapped_column(
        Numeric,
        index=True
    )

    bedrooms: Mapped[int | None] = mapped_column(
        Integer,
        index=True
    )

    bathrooms: Mapped[float | None] = mapped_column(
        Numeric
    )

    area_sqft: Mapped[int | None] = mapped_column(
        Integer
    )
    auction_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True
    )##

    foreclosure_status: Mapped[str | None] = mapped_column(
        String,
        nullable=True
    )

    opening_bid: Mapped[float | None] = mapped_column(
        Numeric,
        nullable=True
    )

    reserve_price: Mapped[float | None] = mapped_column(
        Numeric,
        nullable=True,
    )

    emd: Mapped[float | None] = mapped_column(
        Numeric,
        nullable=True,
    )

    estimated_value: Mapped[float | None] = mapped_column(
        Numeric,
        nullable=True
    )

    property_type: Mapped[str | None] = mapped_column(
        String,
        nullable=True
    )
    
    survey_number: Mapped[str | None] = mapped_column(
    String,
    nullable=True,
    )
    
    property_key: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        unique=True,
        index=True,
    )

    increment_amount: Mapped[float | None] = mapped_column(
        Numeric,
        nullable=True,
    )

    auction_start: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    auction_end: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    possession_type: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    property_sub_type: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    district: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    state: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    pincode: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    bank_name: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    branch_name: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    raw_status: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    extra_data: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
    )

    property_unique_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    auction_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    property_images: Mapped[list | None] = mapped_column(JSON, nullable=True)
    inspection_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    inspection_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    emd_deadline: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    listing_url: Mapped[str | None] = mapped_column(String, nullable=True)


class User(Base):
    __tablename__ = "users"

    properties: Mapped[list["Property"]] = relationship(
        back_populates="user"
    )
    preference: Mapped["UserPreference | None"] = relationship(
        "UserPreference",
        back_populates="user",
        uselist=False,
    )
    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    email: Mapped[str] = mapped_column(
        String,
        unique=True,# 2 users can't have the same email address. This is a common requirement for user accounts, and SQLAlchemy will enforce it at the database level.
        nullable=False
    )

    password_hash: Mapped[str] = mapped_column(
 # the db never receives the actual password, only the hash of it. This is a security best practice: if your database is ever compromised, the attacker won't have access to users' plaintext passwords.
        String,
        nullable=False
    )

    role: Mapped[str] = mapped_column(
        String,
        default="user",
        nullable=False
    )


class UserPreference(Base):
    __tablename__ = "user_preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id"),
        unique=True,
        nullable=False,
        index=True,
    )
    state: Mapped[str | None] = mapped_column(String, nullable=True)
    district: Mapped[str | None] = mapped_column(String, nullable=True)
    city: Mapped[str | None] = mapped_column(String, nullable=True)
    locality: Mapped[str | None] = mapped_column(String, nullable=True)
    property_types: Mapped[list | None] = mapped_column(JSON, default=list)
    min_reserve_price: Mapped[float | None] = mapped_column(Numeric, nullable=True)
    max_reserve_price: Mapped[float | None] = mapped_column(Numeric, nullable=True)
    preferred_banks: Mapped[list | None] = mapped_column(JSON, default=list)
    onboarding_completed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    user: Mapped["User"] = relationship("User", back_populates="preference")


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_name: Mapped[str] = mapped_column(String, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    items_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)


class ConnectedSource(Base):
    """A bank portal or listing site plugged in by an admin."""

    __tablename__ = "connected_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    base_url: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    adapter_key: Mapped[str] = mapped_column(String, nullable=False)
    config_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str | None] = mapped_column(String, nullable=True)

class Document(Base):
    """
    Source-of-truth record for any ingested artifact (PDF, web page, API payload).

    Properties are derived from documents. We retain the document so every
    extracted fact can be traced back to its origin.
    """

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    source_name: Mapped[str] = mapped_column(String, nullable=False)
    source_url: Mapped[str] = mapped_column(String, nullable=False)
    document_type: Mapped[str] = mapped_column(String, nullable=False)

    title: Mapped[str | None] = mapped_column(String, nullable=True)
    filename: Mapped[str | None] = mapped_column(String, nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String, nullable=True)

    # Optional on-disk reference when we store the original file.
    storage_path: Mapped[str | None] = mapped_column(String, nullable=True)

    # Full normalized text after extraction/OCR. Used for chunking and
    # keyword retrieval before vector search exists.
    # Deferred by default so large PDF texts are not pulled into memory
    # on general joins and queries (prevents PostgreSQL printtup OutOfMemory).
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True, deferred=True)

    content_hash: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        unique=True,
        index=True,
    )

    first_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    chunks: Mapped[list["DocumentChunk"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        order_by="DocumentChunk.chunk_index",
    )


class DocumentChunk(Base):
    """
    A retrievable slice of a Document.

    Chunks are the unit of retrieval for keyword (and later vector) search.
    They preserve page_number so answers can cite exact location in the source.
    """

    __tablename__ = "document_chunks"
    __table_args__ = (
        Index(
            "ix_document_chunks_document_id_chunk_index",
            "document_id",
            "chunk_index",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    document_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("documents.id"),
        nullable=False,
        index=True,
    )

    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)

    page_number: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        index=True,
    )

    text: Mapped[str] = mapped_column(Text, nullable=False)

    # Free-form metadata (lot labels, section headers, etc.) without
    # forcing a rigid schema during Phase 1.
    metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    document: Mapped["Document"] = relationship(back_populates="chunks")


class PropertyDocument(Base):
    __tablename__ = "property_documents"
    __table_args__ = (
        Index("ix_property_documents_property_id", "property_id"),
        Index("ix_property_documents_document_id", "document_id"),
        UniqueConstraint(
            "property_id",
            "document_id",
            name="uq_property_document",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    property_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("properties.id"),
        nullable=False,
    )

    document_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("documents.id"),
        nullable=False,
    )

    relationship_type: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

class PropertyValuation(Base):
    __tablename__ = "property_valuations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    property_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("properties.id"),
        nullable=False,
        index=True,
    )

    property: Mapped["Property"] = relationship(
       back_populates="valuations"
    )
    estimated_value: Mapped[float] = mapped_column(
        Numeric,
        nullable=False,
    )

    valuation_method: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    source: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    confidence: Mapped[float | None] = mapped_column(
        Numeric,
        nullable=True,
    )

    valuation_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
    )   

# Why this table?

# A Property represents the foreclosure/auction property.

# A MarketComparable represents a real residential property used as evidence of market value.
class MarketComparable(Base):
    __tablename__ = "market_comparables"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    address: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    city: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        index=True,
    )

    locality: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        index=True,
    )

    property_type: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        index=True,
    )

    area_sqft: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    sale_price: Mapped[float] = mapped_column(
        Numeric,
        nullable=False,
    )

    sale_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )

    source: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    source_url: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )   

    comparable_key: Mapped[str] = mapped_column(
        String,
        nullable=False,
        unique=True,
        index=True,
    )

class Evidence(Base):
    """
    Field-level provenance: which document (and optionally which chunk)
    supports a particular property attribute.
    """

    __tablename__ = "evidence"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    property_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("properties.id"),
        nullable=False,
        index=True,
    )

    document_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("documents.id"),
        nullable=False,
        index=True,
    )

    # Optional link to the exact chunk that supported this field.
    # Nullable so existing evidence rows remain valid during migration.
    document_chunk_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("document_chunks.id"),
        nullable=True,
        index=True,
    )

    field: Mapped[str] = mapped_column(
        String,
        nullable=False,
        index=True,
    )

    value: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    page_number: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    source_text: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    extraction_method: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    confidence: Mapped[float | None] = mapped_column(
        Numeric,
        nullable=True,
    )


class AuditLog(Base):
    """
    Enterprise audit trail for sensitive administrative operations,
    data lifecycle mutations, and security events.
    """
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String, nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String, nullable=False, index=True)
    resource_id: Mapped[str | None] = mapped_column(String, nullable=True)
    details: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        nullable=False,
    )

    user: Mapped["User | None"] = relationship("User")
