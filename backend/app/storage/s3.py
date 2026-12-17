"""S3-compatible private object storage adapter with async thread-offload wrapper."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable
from typing import Any, BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings

SafeCodePattern = re.compile(r"[^A-Za-z0-9_.-]")
MissingClientCodes = frozenset({"404", "NotFound", "NoSuchBucket", "NoSuchKey"})
BucketAlreadyOwnedCodes = frozenset({"BucketAlreadyOwnedByYou"})
_to_thread = asyncio.to_thread


class StorageError(Exception):
    """Base class for safe, typed storage errors."""


class StorageConfigurationError(StorageError):
    """Invalid storage configuration."""


class StorageUnavailableError(StorageError):
    """Storage endpoint unreachable or transport-level failure."""


class StorageOperationError(StorageError):
    """Storage operation failed with a sanitized error code."""


class StorageBucketError(StorageOperationError):
    """Bucket ensure/head operation failed."""


class StorageObjectNotFoundError(StorageOperationError):
    """Requested object does not exist."""


def build_s3_client(
    settings: Settings,
    *,
    client_factory: Callable[..., Any] | None = None,
) -> Any:
    """Create a sync boto3 S3 client configured for the private S3-compatible endpoint."""
    factory = client_factory if client_factory is not None else boto3.client
    endpoint = settings.minio_endpoint.strip()
    if not endpoint:
        raise StorageConfigurationError("MINIO_ENDPOINT must not be blank")
    if endpoint.startswith(("http://", "https://")):
        endpoint_url = endpoint
    else:
        scheme = "https" if settings.minio_secure else "http"
        endpoint_url = f"{scheme}://{endpoint}"
    config = Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=5,
        read_timeout=30,
        retries={"max_attempts": 3, "mode": "standard"},
    )
    return factory(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=settings.minio_root_user,
        aws_secret_access_key=settings.minio_root_password.get_secret_value(),
        region_name="us-east-1",
        config=config,
    )


def _normalize_uuid(value: uuid.UUID | str, field_name: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError(f"{field_name} must be a valid UUID") from exc


def document_object_key(
    tenant_id: uuid.UUID | str,
    document_id: uuid.UUID | str,
) -> str:
    """Return the server-generated private key for a tenant document's original object."""
    tenant = _normalize_uuid(tenant_id, "tenant_id")
    document = _normalize_uuid(document_id, "document_id")
    return f"tenants/{tenant}/documents/{document}/original"


def _validate_key(key: str) -> str:
    if not isinstance(key, str) or not key.strip():
        raise ValueError("object key must not be blank")
    return key


def _safe_error_code(exc: ClientError) -> str:
    raw = str(exc.response.get("Error", {}).get("Code", "UnknownError"))
    cleaned = SafeCodePattern.sub("_", raw).strip("_")
    return cleaned[:64] or "UnknownError"


def _client_error_status(exc: ClientError) -> int | None:
    metadata = exc.response.get("ResponseMetadata", {})
    status = metadata.get("HTTPStatusCode")
    return status if isinstance(status, int) else None


def _is_missing_client_error(exc: ClientError) -> bool:
    code = str(exc.response.get("Error", {}).get("Code", ""))
    if code in MissingClientCodes:
        return True
    return _client_error_status(exc) == 404


def _map_operation_error(exc: Exception, operation: str) -> StorageError:
    if isinstance(exc, ClientError):
        return StorageOperationError(f"{operation} failed ({_safe_error_code(exc)})")
    if isinstance(exc, (BotoCoreError, OSError, TimeoutError)):
        return StorageUnavailableError(
            f"{operation} failed: storage unavailable ({type(exc).__name__})"
        )
    return StorageOperationError(f"{operation} failed ({type(exc).__name__})")


class S3Storage:
    """Synchronous private-bucket S3/MinIO storage adapter."""

    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        bucket = settings.minio_bucket.strip()
        if not bucket:
            raise StorageConfigurationError("MINIO_BUCKET must not be blank")
        self._bucket = bucket
        self._client = client if client is not None else build_s3_client(settings)

    @property
    def bucket(self) -> str:
        return self._bucket

    def ensure_bucket(self) -> None:
        """Idempotently ensure the configured private bucket exists."""
        try:
            self._client.head_bucket(Bucket=self._bucket)
            return
        except ClientError as exc:
            if not _is_missing_client_error(exc):
                raise StorageBucketError(
                    f"ensure_bucket failed ({_safe_error_code(exc)})"
                ) from None
        except (BotoCoreError, OSError, TimeoutError) as exc:
            raise StorageUnavailableError(
                f"ensure_bucket failed: storage unavailable ({type(exc).__name__})"
            ) from None
        except Exception as exc:
            raise _map_operation_error(exc, "ensure_bucket") from None

        try:
            # No ACL or public bucket policy is set: buckets are private by default.
            self._client.create_bucket(Bucket=self._bucket)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in BucketAlreadyOwnedCodes:
                return
            raise StorageBucketError(f"ensure_bucket failed ({_safe_error_code(exc)})") from None
        except (BotoCoreError, OSError, TimeoutError) as exc:
            raise StorageUnavailableError(
                f"ensure_bucket failed: storage unavailable ({type(exc).__name__})"
            ) from None
        except Exception as exc:
            raise _map_operation_error(exc, "ensure_bucket") from None

    def put_bytes(self, key: str, data: bytes, *, content_type: str | None = None) -> None:
        self._put_object(key, data, content_type=content_type)

    def put_fileobj(self, key: str, fileobj: BinaryIO, *, content_type: str | None = None) -> None:
        """Upload a file-like body; callers should pass a seekable object for retries."""
        self._put_object(key, fileobj, content_type=content_type)

    def _put_object(self, key: str, body: Any, *, content_type: str | None) -> None:
        key = _validate_key(key)
        kwargs: dict[str, Any] = {"Bucket": self._bucket, "Key": key, "Body": body}
        if content_type:
            kwargs["ContentType"] = content_type
        try:
            self._client.put_object(**kwargs)
        except Exception as exc:
            raise _map_operation_error(exc, "put_object") from None

    def get_bytes(self, key: str) -> bytes:
        key = _validate_key(key)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _is_missing_client_error(exc):
                raise StorageObjectNotFoundError(
                    f"get_object failed ({_safe_error_code(exc)})"
                ) from None
            raise _map_operation_error(exc, "get_object") from None
        except Exception as exc:
            raise _map_operation_error(exc, "get_object") from None

        body = response.get("Body")
        if body is None:
            raise StorageOperationError("get_object failed (empty body)")
        try:
            payload = body.read()
        except Exception as exc:
            raise _map_operation_error(exc, "get_object") from None
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
        if isinstance(payload, str):
            return payload.encode("utf-8")
        if isinstance(payload, (bytes, bytearray, memoryview)):
            return bytes(payload)
        raise StorageOperationError("get_object failed (unexpected body type)")

    def delete_object(self, key: str) -> None:
        key = _validate_key(key)
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _is_missing_client_error(exc):
                return
            raise _map_operation_error(exc, "delete_object") from None
        except Exception as exc:
            raise _map_operation_error(exc, "delete_object") from None

    def object_exists(self, key: str) -> bool:
        key = _validate_key(key)
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _is_missing_client_error(exc):
                return False
            raise _map_operation_error(exc, "head_object") from None
        except Exception as exc:
            raise _map_operation_error(exc, "head_object") from None
        return True


class AsyncS3Storage:
    """Async facade that delegates every blocking S3 call via asyncio.to_thread."""

    def __init__(self, sync_storage: S3Storage) -> None:
        self._sync = sync_storage

    @property
    def bucket(self) -> str:
        return self._sync.bucket

    async def ensure_bucket(self) -> None:
        await _to_thread(self._sync.ensure_bucket)

    async def put_bytes(self, key: str, data: bytes, *, content_type: str | None = None) -> None:
        await _to_thread(self._sync.put_bytes, key, data, content_type=content_type)

    async def put_fileobj(
        self, key: str, fileobj: BinaryIO, *, content_type: str | None = None
    ) -> None:
        await _to_thread(self._sync.put_fileobj, key, fileobj, content_type=content_type)

    async def get_bytes(self, key: str) -> bytes:
        return await _to_thread(self._sync.get_bytes, key)

    async def delete_object(self, key: str) -> None:
        await _to_thread(self._sync.delete_object, key)

    async def object_exists(self, key: str) -> bool:
        return await _to_thread(self._sync.object_exists, key)
