"""Unit tests for the S3/MinIO storage adapter, key helper, and bootstrap runner."""

from __future__ import annotations

import asyncio
import io
import uuid
from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from app.core.config import Settings
from app.storage import bootstrap as storage_bootstrap
from app.storage import s3 as s3_module
from app.storage.s3 import (
    AsyncS3Storage,
    S3Storage,
    StorageBucketError,
    StorageConfigurationError,
    StorageObjectNotFoundError,
    StorageOperationError,
    StorageUnavailableError,
    build_s3_client,
    document_object_key,
)


def make_settings(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> Settings:
    env = {
        "ENV": "test",
        "EVAL_LOG_QUERIES": "false",
        "POSTGRES_DB": "hybrid_rag_test",
        "RAG_APP_DB_USER": "rag_app",
        "RAG_APP_DB_PASSWORD": "app-secret-password",
        "REDIS_PASSWORD": "redis-secret-password",
        "MINIO_ENDPOINT": "127.0.0.1:59000",
        "MINIO_ROOT_USER": "minio-user",
        "MINIO_ROOT_PASSWORD": "minio-secret-password",
        "MINIO_BUCKET": "documents",
    }
    env.update({key: str(value) for key, value in overrides.items()})
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Settings(_env_file=None)  # type: ignore[call-arg]


def client_error(
    code: str,
    operation: str = "S3Operation",
    *,
    status: int = 400,
    message: str = "internal secret detail do-not-leak",
) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        operation,
    )


class FakeS3Client:
    """Minimal fake boto3 S3 client recording calls and configurable failures."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.head_bucket_error: Exception | None = None
        self.create_bucket_error: Exception | None = None
        self.put_error: Exception | None = None
        self.get_error: Exception | None = None
        self.head_object_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.objects: dict[str, bytes] = {}

    def head_bucket(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("head_bucket", kwargs))
        if self.head_bucket_error is not None:
            raise self.head_bucket_error
        return {}

    def create_bucket(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("create_bucket", kwargs))
        if self.create_bucket_error is not None:
            raise self.create_bucket_error
        return {}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("put_object", kwargs))
        if self.put_error is not None:
            raise self.put_error
        body = kwargs["Body"]
        if hasattr(body, "read"):
            data = body.read()
        else:
            data = body
        self.objects[kwargs["Key"]] = bytes(data)
        return {}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("get_object", kwargs))
        if self.get_error is not None:
            raise self.get_error
        key = kwargs["Key"]
        if key not in self.objects:
            raise client_error("NoSuchKey", "GetObject", status=404)
        return {"Body": io.BytesIO(self.objects[key])}

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("head_object", kwargs))
        if self.head_object_error is not None:
            raise self.head_object_error
        if kwargs["Key"] not in self.objects:
            raise client_error("404", "HeadObject", status=404)
        return {"ContentLength": len(self.objects[kwargs["Key"]])}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("delete_object", kwargs))
        if self.delete_error is not None:
            raise self.delete_error
        self.objects.pop(kwargs["Key"], None)
        return {}

    def call_names(self) -> list[str]:
        return [name for name, _ in self.calls]


def make_storage(settings: Settings, client: FakeS3Client | None = None) -> S3Storage:
    return S3Storage(settings, client=client if client is not None else FakeS3Client())


def test_document_object_key_is_deterministic_and_rejects_filenames() -> None:
    tenant_id = uuid.uuid4()
    document_id = uuid.uuid4()
    key = document_object_key(tenant_id, document_id)
    assert key == f"tenants/{tenant_id}/documents/{document_id}/original"
    assert document_object_key(str(tenant_id).upper(), str(document_id)) == key

    for bad in ("report.pdf", "../etc/passwd", "", "not-a-uuid"):
        with pytest.raises(ValueError):
            document_object_key(bad, document_id)
        with pytest.raises(ValueError):
            document_object_key(tenant_id, bad)


def test_build_s3_client_uses_private_custom_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_factory(service: str, **kwargs: Any) -> object:
        captured["service"] = service
        captured["kwargs"] = kwargs
        return object()

    http_settings = make_settings(monkeypatch)
    build_s3_client(http_settings, client_factory=fake_factory)
    assert captured["service"] == "s3"
    assert captured["kwargs"]["endpoint_url"] == "http://127.0.0.1:59000"
    assert captured["kwargs"]["aws_access_key_id"] == "minio-user"
    assert captured["kwargs"]["aws_secret_access_key"] == "minio-secret-password"
    assert captured["kwargs"]["region_name"] == "us-east-1"
    assert captured["kwargs"]["config"].signature_version == "s3v4"
    assert captured["kwargs"]["config"].s3 == {"addressing_style": "path"}

    https_settings = make_settings(monkeypatch, MINIO_SECURE="true")
    build_s3_client(https_settings, client_factory=fake_factory)
    assert captured["kwargs"]["endpoint_url"] == "https://127.0.0.1:59000"


def test_build_s3_client_accepts_explicit_scheme_and_rejects_blank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_factory(service: str, **kwargs: Any) -> object:
        captured["kwargs"] = kwargs
        return object()

    settings = make_settings(monkeypatch, MINIO_ENDPOINT="https://minio.example:9443")
    build_s3_client(settings, client_factory=fake_factory)
    assert captured["kwargs"]["endpoint_url"] == "https://minio.example:9443"

    blank_settings = make_settings(monkeypatch, MINIO_ENDPOINT="   ")
    with pytest.raises(StorageConfigurationError):
        build_s3_client(blank_settings, client_factory=fake_factory)


def test_ensure_bucket_creates_private_bucket_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings(monkeypatch)
    client = FakeS3Client()
    client.head_bucket_error = client_error("404", "HeadBucket", status=404)
    storage = make_storage(settings, client)

    storage.ensure_bucket()
    assert client.call_names() == ["head_bucket", "create_bucket"]
    assert client.calls[-1][1] == {"Bucket": "documents"}
    assert "ACL" not in client.calls[-1][1]
    assert "Policy" not in client.calls[-1][1]

    client.calls.clear()
    client.head_bucket_error = None
    storage.ensure_bucket()
    assert client.call_names() == ["head_bucket"]


def test_ensure_bucket_treats_owned_race_as_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    client = FakeS3Client()
    client.head_bucket_error = client_error("NoSuchBucket", "HeadBucket", status=404)
    client.create_bucket_error = client_error("BucketAlreadyOwnedByYou", "CreateBucket")
    storage = make_storage(settings, client)

    storage.ensure_bucket()
    assert client.call_names() == ["head_bucket", "create_bucket"]


def test_ensure_bucket_fails_loudly_and_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    client = FakeS3Client()
    client.head_bucket_error = client_error("AccessDenied", "HeadBucket", status=403)
    storage = make_storage(settings, client)
    with pytest.raises(StorageBucketError) as denied:
        storage.ensure_bucket()
    assert "AccessDenied" in str(denied.value)
    assert "secret" not in str(denied.value)

    client = FakeS3Client()
    client.head_bucket_error = client_error("404", "HeadBucket", status=404)
    client.create_bucket_error = client_error("InternalError", "CreateBucket", status=500)
    storage = make_storage(settings, client)
    with pytest.raises(StorageBucketError) as failed:
        storage.ensure_bucket()
    assert "InternalError" in str(failed.value)
    assert "do-not-leak" not in str(failed.value)

    client = FakeS3Client()
    client.head_bucket_error = EndpointConnectionError(endpoint_url="http://127.0.0.1:1")
    storage = make_storage(settings, client)
    with pytest.raises(StorageUnavailableError) as unavailable:
        storage.ensure_bucket()
    assert "EndpointConnectionError" in str(unavailable.value)
    assert "127.0.0.1" not in str(unavailable.value)

    client = FakeS3Client()
    client.head_bucket_error = RuntimeError("boom minio-secret-password content")
    storage = make_storage(settings, client)
    with pytest.raises(StorageOperationError) as unexpected:
        storage.ensure_bucket()
    assert "RuntimeError" in str(unexpected.value)
    assert "minio-secret" not in str(unexpected.value)


def test_put_get_delete_and_exists_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    client = FakeS3Client()
    storage = make_storage(settings, client)
    key = document_object_key(uuid.uuid4(), uuid.uuid4())

    storage.put_bytes(key, b"document bytes", content_type="text/plain")
    assert storage.object_exists(key) is True
    assert storage.get_bytes(key) == b"document bytes"
    put_call = client.calls[0]
    assert put_call[0] == "put_object"
    assert put_call[1] == {
        "Bucket": "documents",
        "Key": key,
        "Body": b"document bytes",
        "ContentType": "text/plain",
    }

    storage.put_fileobj(key, io.BytesIO(b"file object bytes"))
    assert storage.get_bytes(key) == b"file object bytes"
    put_calls = [call for call in client.calls if call[0] == "put_object"]
    assert len(put_calls) == 2
    assert "ContentType" not in put_calls[1][1]

    storage.delete_object(key)
    assert storage.object_exists(key) is False


def test_get_missing_and_delete_missing_semantics(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    key = document_object_key(uuid.uuid4(), uuid.uuid4())
    client = FakeS3Client()
    client.get_error = client_error("NoSuchKey", "GetObject", status=404)
    storage = make_storage(settings, client)
    with pytest.raises(StorageObjectNotFoundError):
        storage.get_bytes(key)

    client = FakeS3Client()
    client.delete_error = client_error("NoSuchKey", "DeleteObject", status=404)
    storage = make_storage(settings, client)
    storage.delete_object(key)  # missing object is success

    client = FakeS3Client()
    client.delete_error = client_error("AccessDenied", "DeleteObject", status=403)
    storage = make_storage(settings, client)
    with pytest.raises(StorageOperationError) as denied:
        storage.delete_object(key)
    assert "AccessDenied" in str(denied.value)
    assert "do-not-leak" not in str(denied.value)


def test_operation_errors_are_typed_and_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    key = document_object_key(uuid.uuid4(), uuid.uuid4())

    client = FakeS3Client()
    client.put_error = client_error("AccessDenied", "PutObject", status=403)
    storage = make_storage(settings, client)
    with pytest.raises(StorageOperationError) as put_error:
        storage.put_bytes(key, b"sensitive document content")
    assert "put_object failed (AccessDenied)" == str(put_error.value)
    assert "sensitive" not in str(put_error.value)

    client = FakeS3Client()
    client.put_error = RuntimeError("sensitive document content minio-secret-password")
    storage = make_storage(settings, client)
    with pytest.raises(StorageOperationError) as fallback:
        storage.put_bytes(key, b"sensitive document content")
    assert str(fallback.value) == "put_object failed (RuntimeError)"
    assert "sensitive" not in str(fallback.value)
    assert "minio-secret" not in str(fallback.value)

    client = FakeS3Client()
    client.put_error = EndpointConnectionError(endpoint_url="http://127.0.0.1:1")
    storage = make_storage(settings, client)
    with pytest.raises(StorageUnavailableError) as unavailable:
        storage.put_bytes(key, b"document")
    assert "storage unavailable (EndpointConnectionError)" in str(unavailable.value)
    assert "127.0.0.1" not in str(unavailable.value)

    client = FakeS3Client()
    client.get_error = TimeoutError("timed out talking to secret endpoint")
    storage = make_storage(settings, client)
    with pytest.raises(StorageUnavailableError) as timeout_error:
        storage.get_bytes(key)
    assert "storage unavailable (TimeoutError)" in str(timeout_error.value)
    assert "secret" not in str(timeout_error.value)

    client = FakeS3Client()
    client.delete_error = OSError("socket failure with content")
    storage = make_storage(settings, client)
    with pytest.raises(StorageUnavailableError) as os_error:
        storage.delete_object(key)
    assert "storage unavailable (OSError)" in str(os_error.value)
    assert "content" not in str(os_error.value)

    client = FakeS3Client()
    client.get_error = client_error("NoSuchBucket", "GetObject", status=404)
    storage = make_storage(settings, client)
    with pytest.raises(StorageObjectNotFoundError) as missing_bucket:
        storage.get_bytes(key)
    assert "NoSuchBucket" in str(missing_bucket.value)

    client = FakeS3Client()
    client.head_object_error = client_error("AccessDenied", "HeadObject", status=403)
    storage = make_storage(settings, client)
    with pytest.raises(StorageOperationError) as head_error:
        storage.object_exists(key)
    assert "head_object failed (AccessDenied)" == str(head_error.value)


def test_storage_adapter_has_no_presigned_url_api(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = make_storage(make_settings(monkeypatch))
    assert not hasattr(storage, "generate_presigned_url")
    assert not hasattr(storage, "generate_presigned_post")


def test_storage_configuration_rejects_blank_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch, MINIO_BUCKET="   ")
    with pytest.raises(StorageConfigurationError):
        S3Storage(settings, client=FakeS3Client())


def test_adapter_operations_reject_blank_keys_before_calling_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeS3Client()
    storage = make_storage(make_settings(monkeypatch), client)
    for blank in ("", "   ", "\t"):
        with pytest.raises(ValueError):
            storage.put_bytes(blank, b"data")
        with pytest.raises(ValueError):
            storage.put_fileobj(blank, io.BytesIO(b"data"))
        with pytest.raises(ValueError):
            storage.get_bytes(blank)
        with pytest.raises(ValueError):
            storage.delete_object(blank)
        with pytest.raises(ValueError):
            storage.object_exists(blank)
    assert client.calls == []


async def test_async_wrapper_delegates_through_to_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = document_object_key(uuid.uuid4(), uuid.uuid4())
    calls: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

    class FakeSyncStorage:
        bucket = "documents"

        def ensure_bucket(self) -> None:
            calls.append((self.ensure_bucket, (), {}))

        def put_bytes(self, key_arg: str, data: bytes, *, content_type: str | None = None) -> None:
            calls.append((self.put_bytes, (key_arg, data), {"content_type": content_type}))

        def put_fileobj(
            self, key_arg: str, fileobj: Any, *, content_type: str | None = None
        ) -> None:
            calls.append((self.put_fileobj, (key_arg, fileobj), {"content_type": content_type}))

        def get_bytes(self, key_arg: str) -> bytes:
            calls.append((self.get_bytes, (key_arg,), {}))
            return b"payload"

        def delete_object(self, key_arg: str) -> None:
            calls.append((self.delete_object, (key_arg,), {}))

        def object_exists(self, key_arg: str) -> bool:
            calls.append((self.object_exists, (key_arg,), {}))
            return True

    fetched_thread_functions: list[Any] = []

    async def fake_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        fetched_thread_functions.append(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(s3_module, "_to_thread", fake_to_thread)
    async_storage = AsyncS3Storage(FakeSyncStorage())  # type: ignore[arg-type]

    await async_storage.ensure_bucket()
    await async_storage.put_bytes(key, b"data", content_type="application/pdf")
    await async_storage.put_fileobj(key, io.BytesIO(b"data"), content_type=None)
    assert await async_storage.get_bytes(key) == b"payload"
    await async_storage.delete_object(key)
    assert await async_storage.object_exists(key) is True
    assert async_storage.bucket == "documents"

    assert [func.__name__ for func, _, _ in calls] == [
        "ensure_bucket",
        "put_bytes",
        "put_fileobj",
        "get_bytes",
        "delete_object",
        "object_exists",
    ]
    assert len(fetched_thread_functions) == 6
    assert calls[1][1] == (key, b"data")
    assert calls[1][2] == {"content_type": "application/pdf"}
    assert calls[2][2] == {"content_type": None}


def test_module_to_thread_binding_uses_real_asyncio_helper() -> None:
    # Guard against accidental replacement of the thread-offload seam.
    assert s3_module._to_thread is asyncio.to_thread


def test_bootstrap_runner_success_and_loud_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = make_settings(monkeypatch)

    class FakeStorage:
        bucket = "documents"

        def __init__(self) -> None:
            self.ensured = 0

        def ensure_bucket(self) -> None:
            self.ensured += 1

    fake_storage = FakeStorage()
    assert storage_bootstrap.run_bootstrap(settings, fake_storage) is fake_storage  # type: ignore[arg-type]
    assert fake_storage.ensured == 1

    class FailingStorage:
        bucket = "documents"

        def ensure_bucket(self) -> None:
            raise StorageBucketError("ensure_bucket failed (AccessDenied)")

    monkeypatch.setattr(storage_bootstrap, "Settings", lambda: settings)
    monkeypatch.setattr(storage_bootstrap, "S3Storage", lambda _settings: FailingStorage())
    assert storage_bootstrap.main([]) == 1
    captured = capsys.readouterr()
    assert "storage bootstrap: failed: ensure_bucket failed (AccessDenied)" in captured.err
    assert "minio-secret" not in captured.err

    monkeypatch.setattr(storage_bootstrap, "S3Storage", lambda _settings: fake_storage)
    assert storage_bootstrap.main([]) == 0
    captured = capsys.readouterr()
    assert "storage bootstrap: ok bucket=documents" in captured.out


def test_bootstrap_main_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        storage_bootstrap.main(["--help"])
    assert exc.value.code == 0
    assert "Ensure the configured private document bucket exists" in capsys.readouterr().out


def test_bootstrap_does_not_leak_exception_values(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken_settings() -> Settings:
        raise RuntimeError("minio-secret-password content")

    monkeypatch.setattr(storage_bootstrap, "Settings", broken_settings)
    assert storage_bootstrap.main([]) == 1
    captured = capsys.readouterr()
    assert "failed (RuntimeError)" in captured.err
    assert "minio-secret" not in captured.err
