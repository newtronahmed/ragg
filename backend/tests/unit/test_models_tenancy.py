"""Unit metadata tests for tenancy and audit models."""

from app.models import Base


def test_tenancy_tables_and_columns() -> None:
    tables = Base.metadata.tables
    assert {"tenants", "api_keys", "audit_events"}.issubset(tables)

    tenants = tables["tenants"]
    assert "id" in tenants.c
    assert tenants.c.id.primary_key
    assert "name" in tenants.c
    assert "created_at" in tenants.c
    assert not tenants.c.created_at.nullable

    api_keys = tables["api_keys"]
    assert api_keys.c.id.primary_key
    assert not api_keys.c.tenant_id.nullable
    assert api_keys.c.key_hash.type.length == 64
    assert api_keys.c.key_prefix.type.length == 16
    assert api_keys.c.revoked_at.nullable
    assert api_keys.c.last_used_at.nullable
    assert not api_keys.c.created_at.nullable
    assert any(
        constraint.name == "uq_api_keys_key_hash"
        and [column.name for column in constraint.columns] == ["key_hash"]
        for constraint in api_keys.constraints
        if hasattr(constraint, "columns")
    )
    assert "idx_api_keys_tenant" in {index.name for index in api_keys.indexes}
    assert {fk.target_fullname for fk in api_keys.foreign_keys} == {"tenants.id"}

    audit_events = tables["audit_events"]
    assert {
        "tenant_id",
        "actor_key_id",
        "action",
        "target_type",
        "target_id",
        "metadata",
        "created_at",
    }.issubset(audit_events.c.keys())
    assert not audit_events.c.tenant_id.nullable
    assert audit_events.c.actor_key_id.nullable
    assert not audit_events.c.action.nullable
    assert not audit_events.c.target_type.nullable
    assert not audit_events.c.target_id.nullable
    assert audit_events.c.metadata.type.__class__.__name__ == "JSONB"
    assert not audit_events.c.created_at.nullable
    assert {
        "idx_audit_events_tenant_created",
        "idx_audit_events_actor_key",
    }.issubset({index.name for index in audit_events.indexes})
    assert {fk.target_fullname for fk in audit_events.foreign_keys} == {
        "tenants.id",
        "api_keys.id",
    }
    assert all(fk.ondelete == "RESTRICT" for fk in audit_events.foreign_keys)
