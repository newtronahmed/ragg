"""Ensure the configured private storage bucket exists.

Usage: uv --directory backend run python -m app.storage.bootstrap
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from app.core.config import Settings
from app.storage.s3 import S3Storage, StorageError


def run_bootstrap(settings: Settings, storage: S3Storage | None = None) -> S3Storage:
    """Create/verify the private bucket, failing loudly on storage errors."""
    adapter = storage if storage is not None else S3Storage(settings)
    adapter.ensure_bucket()
    return adapter


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.storage.bootstrap",
        description="Ensure the configured private document bucket exists",
    )
    parser.parse_args(argv)
    try:
        settings = Settings()  # type: ignore[call-arg]
        adapter = run_bootstrap(settings)
    except StorageError as exc:
        print(f"storage bootstrap: failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # never echo environment values or credentials
        print(f"storage bootstrap: failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(f"storage bootstrap: ok bucket={adapter.bucket}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
