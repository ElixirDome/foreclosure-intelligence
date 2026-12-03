"""
Unit & Integration Tests for Expired Property Administrative Cleanup,
Role-Based Authorization (Admin Required), Safe Archival Invariants,
Child Record Preservation, and Enterprise Audit Logging.
"""

from datetime import date, datetime, timedelta, timezone
import pytest
from fastapi import HTTPException, status

from app.database import get_db
from app.dependencies import get_current_admin
from app.main import app
from app.models import (
    AuditLog,
    Document,
    Evidence,
    Property,
    PropertyDocument,
    PropertyValuation,
    User,
)
from app.security import get_current_user
from app.services.properties import (
    archive_expired_properties,
    delete_expired_properties,
)


@pytest.fixture
def admin_user(db):
    user = User(
        id=99,
        email="admin@foreclosure-intel.internal",
        password_hash="admin-secret-hash",
        role="admin",
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def regular_user(db):
    user = User(
        id=42,
        email="analyst@foreclosure-intel.internal",
        password_hash="analyst-secret-hash",
        role="user",
    )
    db.add(user)
    db.commit()
    return user


def test_unauthenticated_request_is_rejected(client):
    """
    Destructive or administrative endpoints must never be publicly accessible.
    Without authentication, requests must be rejected with 401 Unauthorized.
    """
    def raise_unauthenticated():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    prev_override = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[get_current_user] = raise_unauthenticated

    try:
        res_post = client.post("/properties/cleanup-expired")
        assert res_post.status_code == 401
        assert "Not authenticated" in res_post.json()["detail"]

        res_del = client.delete("/properties/expired")
        assert res_del.status_code == 401
        assert "Not authenticated" in res_del.json()["detail"]
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_current_user] = prev_override
        else:
            app.dependency_overrides.pop(get_current_user, None)


def test_regular_user_cannot_trigger_cleanup(client, regular_user):
    """
    Authenticated users with role='user' must be blocked with 403 Forbidden.
    Only role='admin' can trigger cleanup.
    """
    prev_override = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[get_current_user] = lambda: regular_user

    try:
        res_post = client.post("/properties/cleanup-expired")
        assert res_post.status_code == 403
        assert "Admin privileges required" in res_post.json()["detail"]

        res_del = client.delete("/properties/expired")
        assert res_del.status_code == 403
        assert "Admin privileges required" in res_del.json()["detail"]
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_current_user] = prev_override
        else:
            app.dependency_overrides.pop(get_current_user, None)


def test_admin_cleanup_defaults_to_safe_archive_and_preserves_child_records(
    client, db, admin_user
):
    """
    When an admin triggers cleanup without hard_delete=True:
    1. Expired properties are archived/hidden (not permanently destroyed).
    2. Future/active properties remain untouched.
    3. Child evidence, documents, and valuations are strictly preserved.
    4. An enterprise AuditLog record is written with user_id, action, and details.
    """
    prev_override = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[get_current_user] = lambda: admin_user

    try:
        today = date.today()
        yesterday = today - timedelta(days=1)
        next_week = today + timedelta(days=7)

        # 1. Seed expired property
        expired_prop = Property(
            user_id=admin_user.id,
            address="100 Expired Plaza, Old Delhi",
            city="New Delhi",
            state="Delhi",
            auction_date=yesterday,
            foreclosure_status="scheduled",
            reserve_price=5_000_000.0,
            property_key="pnb:expired_100",
            extra_data={"lot": 1},
        )
        # 2. Seed active future property
        future_prop = Property(
            user_id=admin_user.id,
            address="200 Future Boulevard, New Delhi",
            city="New Delhi",
            state="Delhi",
            auction_date=next_week,
            foreclosure_status="scheduled",
            reserve_price=8_000_000.0,
            property_key="pnb:future_200",
            extra_data={"lot": 2},
        )
        db.add_all([expired_prop, future_prop])
        db.flush()

        # 3. Seed child records for expired property
        now = datetime.now(timezone.utc)
        doc = Document(
            source_name="PNB SAM Branch",
            source_url="https://bank.example/expired.pdf",
            document_type="auction_notice",
            first_seen_at=now,
            last_seen_at=now,
        )
        db.add(doc)
        db.flush()

        p_doc = PropertyDocument(property_id=expired_prop.id, document_id=doc.id, relationship_type="notice")
        p_val = PropertyValuation(
            property_id=expired_prop.id,
            estimated_value=5_200_000.0,
            valuation_method="comparable_sales",
            source="system",
            valuation_date=today,
        )
        p_ev = Evidence(
            property_id=expired_prop.id,
            document_id=doc.id,
            field="reserve_price",
            value="₹50,00,000",
            confidence=0.92,
        )
        db.add_all([p_doc, p_val, p_ev])
        db.commit()

        # Execute POST /properties/cleanup-expired (default action: archive)
        response = client.post("/properties/cleanup-expired")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"
        assert data["action"] == "archive"
        assert data["affected_count"] == 1
        assert data["admin_user_id"] == admin_user.id
        assert "audit_id" in data

        # Verify DB state: expired property is archived, not deleted!
        db.expire_all()
        p_check = db.query(Property).filter(Property.id == expired_prop.id).first()
        assert p_check is not None
        assert p_check.foreclosure_status == "archived"
        assert p_check.raw_status == "archived"
        assert "archived_at" in p_check.extra_data
        assert p_check.extra_data["archived_by_admin_id"] == admin_user.id

        # Verify child records remain completely intact
        assert db.query(Evidence).filter(Evidence.property_id == expired_prop.id).count() == 1
        assert db.query(PropertyValuation).filter(PropertyValuation.property_id == expired_prop.id).count() == 1
        assert db.query(PropertyDocument).filter(PropertyDocument.property_id == expired_prop.id).count() == 1

        # Verify active listings hide archived properties
        res_list = client.get("/properties")
        assert res_list.status_code == 200
        listed_ids = [p["id"] for p in res_list.json()["items"]]
        assert expired_prop.id not in listed_ids
        assert future_prop.id in listed_ids

        # Verify AuditLog row was created
        audit = db.query(AuditLog).filter(AuditLog.id == data["audit_id"]).first()
        assert audit is not None
        assert audit.user_id == admin_user.id
        assert audit.action == "archive_expired_properties"
        assert audit.resource_type == "property"
        assert audit.details["action"] == "archive"
        assert audit.details["affected_count"] == 1
        assert audit.details["admin_email"] == admin_user.email
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_current_user] = prev_override
        else:
            app.dependency_overrides.pop(get_current_user, None)


def test_admin_cleanup_explicit_hard_delete(client, db, admin_user):
    """
    When an admin explicitly requests hard deletion:
    1. Records are permanently removed.
    2. Child evidence and foreign keys are safely cascaded.
    3. An AuditLog record records the permanent deletion.
    """
    prev_override = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[get_current_user] = lambda: admin_user

    try:
        today = date.today()
        yesterday = today - timedelta(days=2)
        prop_to_kill = Property(
            user_id=admin_user.id,
            address="300 Obsolete Site, Delhi",
            city="Delhi",
            auction_date=yesterday,
            foreclosure_status="scheduled",
            property_key="pnb:obsolete_300",
        )
        db.add(prop_to_kill)
        db.flush()

        p_val = PropertyValuation(
            property_id=prop_to_kill.id,
            estimated_value=1_000_000.0,
            valuation_method="comparable_sales",
            source="system",
            valuation_date=today,
        )
        db.add(p_val)
        db.commit()
        kill_id = prop_to_kill.id
        val_id = p_val.id

        # Execute DELETE /properties/expired?hard_delete=true
        response = client.delete("/properties/expired?hard_delete=true")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"
        assert data["action"] == "delete"
        assert data["affected_count"] == 1

        # Property and child valuation must be permanently deleted
        db.expire_all()
        assert db.query(Property).filter(Property.id == kill_id).first() is None
        assert db.query(PropertyValuation).filter(PropertyValuation.id == val_id).first() is None

        # Audit log confirms deletion
        audit = db.query(AuditLog).filter(AuditLog.id == data["audit_id"]).first()
        assert audit is not None
        assert audit.action == "delete_expired_properties"
        assert audit.details["action"] == "delete"
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_current_user] = prev_override
        else:
            app.dependency_overrides.pop(get_current_user, None)


def test_service_level_delete_expired_properties_defaults_to_archive(db, admin_user):
    """
    Direct Python invocations of delete_expired_properties() default to safe archiving.
    """
    yesterday = date.today() - timedelta(days=1)
    prop = Property(
        user_id=admin_user.id,
        address="400 Direct Service Test, Delhi",
        auction_date=yesterday,
        foreclosure_status="scheduled",
        property_key="pnb:direct_400",
    )
    db.add(prop)
    db.commit()

    # Default call without hard_delete=True
    affected = delete_expired_properties(db, as_of_date=date.today())
    assert affected == 1

    db.expire_all()
    reloaded = db.query(Property).filter(Property.id == prop.id).first()
    assert reloaded is not None
    assert reloaded.foreclosure_status == "archived"
    assert reloaded.raw_status == "archived"
