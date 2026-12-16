"""Integration tests for /me, /health, /metrics against the real pinned stack."""

from __future__ import annotations

import uuid

import httpx

from app.main import create_app
from tests.integration.conftest import IntegrationConfig, RoleConnector, TenantFactory


async def test_real_me_health_metrics_and_revoked_key(
    config: IntegrationConfig,
    connect: RoleConnector,
    tenant_factory: TenantFactory,
) -> None:
    admin = await connect("admin")
    provisioner = await connect("provisioner")
    app = create_app(config.settings)
    tenant_id, row = await tenant_factory()
    raw_key = row["plaintext_key"]

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            missing = await client.get("/me")
            assert missing.status_code == 401

            ok = await client.get("/me", headers={"Authorization": f"Bearer {raw_key}"})
            assert ok.status_code == 200
            payload = ok.json()
            assert payload == {
                "tenant_id": str(tenant_id),
                "key_id": str(row["key_id"]),
                "key_prefix": row["key_prefix"],
            }
            assert raw_key not in ok.text

            touched = await admin.fetchval(
                "SELECT last_used_at FROM public.api_keys WHERE id=$1", row["key_id"]
            )
            assert touched is not None

            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

            metrics = await client.get("/metrics")
            assert metrics.status_code == 200
            assert metrics.headers["content-type"].startswith("text/plain")
            assert "# TYPE http_requests_total counter" in metrics.text
            assert (
                'http_requests_total{endpoint="/me",method="GET",status_class="4xx"}'
                in metrics.text
            )
            assert (
                'http_requests_total{endpoint="/health",method="GET",status_class="2xx"}'
                in metrics.text
            )
            for forbidden in ("tenant_id=", "request_id=", "document_id=", "api_key_id="):
                assert forbidden not in metrics.text

            await provisioner.fetchrow("SELECT public.deprovision_tenant($1::uuid)", tenant_id)
            revoked = await client.get("/me", headers={"Authorization": f"Bearer {raw_key}"})
            assert revoked.status_code == 401
            assert raw_key not in revoked.text

            rogue_tenant = uuid.uuid4()
            await admin.execute(
                "INSERT INTO public.tenants (id, name) VALUES ($1, 'rogue-no-partition')",
                rogue_tenant,
            )
            try:
                unhealthy = await client.get("/health")
                assert unhealthy.status_code == 503
                body = unhealthy.json()
                assert body["status"] == "unhealthy"
                assert [item["code"] for item in body["violations"]].count("partition_missing") >= 1
                assert str(rogue_tenant) not in unhealthy.text
            finally:
                await admin.execute("DELETE FROM public.tenants WHERE id=$1", rogue_tenant)

            recovered = await client.get("/health")
            assert recovered.status_code == 200
    finally:
        await app.state.engine.dispose()


async def test_api_keys_column_level_privileges(connect: RoleConnector) -> None:
    admin = await connect("admin")
    row = await admin.fetchrow(
        """
        SELECT
          has_column_privilege('rag_app','public.api_keys','last_used_at','UPDATE') AS update_last,
          has_column_privilege('rag_app','public.api_keys','key_hash','UPDATE') AS update_hash,
          has_column_privilege('rag_app','public.api_keys','revoked_at','UPDATE') AS update_revoked,
          has_column_privilege('rag_app','public.api_keys','tenant_id','UPDATE') AS update_tenant,
          has_column_privilege('rag_app','public.api_keys','key_prefix','UPDATE') AS update_prefix,
          has_column_privilege('rag_app','public.api_keys','key_hash','SELECT') AS select_hash
        """
    )
    assert row["update_last"] is True
    assert row["update_hash"] is False
    assert row["update_revoked"] is False
    assert row["update_tenant"] is False
    assert row["update_prefix"] is False
    assert row["select_hash"] is True
