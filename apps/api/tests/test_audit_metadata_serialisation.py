"""Whatever a caller puts in audit metadata, the row can be sent as JSON.

Reported from the Super Admin screen on 2026-12-04:

    An unexpected error occurred (TypeError <- ExceptionGroup at audit.py:70)

pressing "Confirm" on a merchant's email. The real supabase-py User
carries email_confirmed_at as a datetime; it went into the audit row's
metadata, and the insert - sent over HTTP as JSON - raised at .execute().
The audit write runs AFTER the action, so Supabase Auth had already
confirmed the address: the admin saw an error for something that had
happened, and the override was left unaudited.

**The fake Supabase client cannot catch this.** It stores Python objects
as they are and never serialises anything. So, like
test_audit_actor_foreign_key.py, these tests assert the property that
avoids the failure - the stored row survives a strict json.dumps -
rather than trying to simulate PostgREST.
"""

import enum
import json
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from app.services.audit import write_audit_log


class _Colour(enum.Enum):
    RED = "red"


def _only_row(fake_client):
    rows = fake_client.table("audit_logs")._table.rows
    assert len(rows) == 1
    return rows[0]


def test_a_datetime_in_metadata_no_longer_breaks_the_write(fake_client):
    confirmed = datetime(2026, 12, 4, 14, 0, tzinfo=timezone.utc)

    write_audit_log(
        fake_client,
        action="merchant.email_confirmed_by_admin",
        resource_type="merchant",
        metadata={"confirmed_at": confirmed},
    )

    row = _only_row(fake_client)
    json.dumps(row["metadata"])  # strict: no default=, exactly like the wire
    assert row["metadata"]["confirmed_at"] == "2026-12-04T14:00:00+00:00"


def test_every_common_python_type_is_stored_as_json(fake_client):
    ident = uuid.uuid4()

    write_audit_log(
        fake_client,
        action="test.types",
        resource_type="merchant",
        metadata={
            "when": datetime(2026, 1, 2, 3, 4, 5),
            "day": date(2026, 1, 2),
            "id": ident,
            "amount": Decimal("1000.10"),
            "colour": _Colour.RED,
            "nested": {"at": [datetime(2026, 1, 2)], "ids": (ident,)},
        },
    )

    metadata = _only_row(fake_client)["metadata"]
    json.dumps(metadata)
    assert metadata["when"] == "2026-01-02T03:04:05"
    assert metadata["day"] == "2026-01-02"
    assert metadata["id"] == str(ident)
    assert metadata["colour"] == "red"
    assert metadata["nested"] == {"at": ["2026-01-02T00:00:00"], "ids": [str(ident)]}


def test_money_is_never_turned_into_a_float(fake_client):
    """A float would record 0.1 + 0.2 style drift on the compliance
    record of who moved money. Text keeps the amount exact."""
    write_audit_log(
        fake_client, action="test.money", resource_type="withdrawal", metadata={"amount": Decimal("12345678.99")}
    )

    assert _only_row(fake_client)["metadata"]["amount"] == "12345678.99"


def test_plain_metadata_is_stored_unchanged(fake_client):
    metadata = {"email": "owner@example.com", "count": 3, "ok": True, "none": None, "list": [1, "a"]}

    write_audit_log(fake_client, action="test.plain", resource_type="merchant", metadata=dict(metadata))

    assert _only_row(fake_client)["metadata"] == metadata
