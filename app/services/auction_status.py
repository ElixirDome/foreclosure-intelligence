"""Shared auction-round status for SQL filtering and property responses."""

from datetime import datetime, timezone

from sqlalchemy import and_, case, func, or_

from app.models import Property
from app.services.auction_date import IST_TIMEZONE, get_current_ist_datetime

PAST_STATES = ("closed", "sold", "unsold", "cancelled")
STATUS_LABELS = {
    "upcoming": "Upcoming", "live": "Live now", "scheduled": "Schedule unconfirmed",
    "closed": "Bidding closed · Outcome unknown", "sold": "Sold",
    "unsold": "Unsold", "cancelled": "Cancelled",
}


def round_status_sql(now: datetime):
    extra = Property.extra_data
    recorded = func.lower(func.coalesce(Property.foreclosure_status, ""))
    source = func.lower(func.coalesce(Property.raw_status, extra["rawAuctionStatus"].as_string(), ""))
    outcome = func.lower(func.coalesce(extra["confirmedSaleOutcome"].as_string(), ""))
    archived_status = extra["statusBeforeArchival"].as_string()
    banknet = extra["propertyDetailId"].as_string().is_not(None)
    stored_utc = or_(
        extra["auctionTimezone"].as_string() == "UTC",
        and_(banknet, extra["auctionTimezone"].as_string().is_(None),
             extra["auction_terms_source"].as_string().is_(None),
             extra["reviewed_schedule_complete"].as_boolean().is_not(True)),
    )
    local = now.astimezone(IST_TIMEZONE)
    clock = case((stored_utc, now.astimezone(timezone.utc).replace(tzinfo=None)), else_=local.replace(tzinfo=None))
    code = case(
        (or_(source.in_(("cancelled", "canceled")), recorded.in_(("cancelled", "canceled")), archived_status == "cancelled"), "cancelled"),
        (or_(outcome == "sold", source == "sold", archived_status == "sold", and_(recorded == "sold", ~banknet, source == "")), "sold"),
        (or_(outcome == "unsold", source == "unsold", archived_status == "unsold", and_(
            recorded == "unsold", ~banknet, source == "", extra["auction_history"].as_string().is_(None),
        )), "unsold"),
        (or_(
            source.in_(("completed", "closed", "ended", "expired")),
            recorded.in_(("completed", "closed", "ended", "expired", "archived", "sold")),
            Property.auction_end <= clock,
            and_(Property.auction_end.is_(None), Property.auction_date < local.date()),
        ), "closed"),
        (or_(Property.auction_start > clock, Property.auction_date > local.date()), "upcoming"),
        (or_(
            and_(Property.auction_start <= clock, Property.auction_end > clock),
            and_(source == "live", Property.auction_end.is_(None)),
        ), "live"),
        else_="scheduled",
    )
    registration_end = extra["verifiedRegistrationEnd"].as_string()
    registration_start = extra["verifiedRegistrationStart"].as_string()
    registration_state = func.coalesce(extra["verifiedRegistrationStatus"].as_string(), "")
    portal_clock = local.replace(tzinfo=None).isoformat(timespec="seconds")
    registration_open = case((
        and_(code.notin_(PAST_STATES), registration_end > portal_clock, registration_state != "closed",
             or_(registration_start <= portal_clock,
                 and_(registration_start.is_(None), registration_state == "open"))), True,
    ), else_=False)
    return code, registration_open, stored_utc


def round_status_payload(prop: Property, code: str, registration_open: bool, stored_utc: bool | None) -> dict:
    tz = timezone.utc if stored_utc else IST_TIMEZONE
    values = {}
    for key, value in (
        ("auction_start_at", prop.auction_start), ("auction_close_at", prop.auction_end),
        ("emd_deadline_at", prop.emd_deadline),
    ):
        values[key] = (value if value.tzinfo else value.replace(tzinfo=tz)).isoformat() if value else None
    return {
        **values,
        "status": code,
        "label": STATUS_LABELS[code],
        "bidding_ended": code in PAST_STATES,
        "sale_outcome": code if code in {"sold", "unsold", "cancelled"} else ("unknown" if code == "closed" else None),
        "registration_open": registration_open,
        "previous_round_id": (prop.extra_data or {}).get("previousAuctionRoundId"),
        "closing_time_confirmed": prop.auction_end is not None,
    }


def get_round_status(db, prop: Property, now: datetime | None = None) -> dict:
    fields = round_status_sql(now or get_current_ist_datetime())
    return round_status_payload(prop, *db.query(*fields).filter(Property.id == prop.id).one())
