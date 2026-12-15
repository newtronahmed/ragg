# Foundation stack notes — MinIO image source (approved)

Date: 2026-12-15

## Finding

During Task 03 (Compose pinning), the official `minio/minio` image could not be
pulled from Docker Hub or Quay:

- `docker manifest inspect minio/minio:RELEASE.2024-01-16T16-07-38Z` returned
  `denied: requested access to the resource is denied` / `unauthorized`.
- `minio/minio:latest` and `quay.io/minio/minio:latest` returned no manifest /
  no such manifest; Docker Hub repo page returned 404.
- Public reporting confirms MinIO stopped publishing the free community Docker
  images in late 2025 (GitHub issue 21647; Chainguard/others); `minio/minio` was
  archived on Docker Hub in 2026.

This contradicts the original PRD's `minio/minio:RELEASE.2024-01-16...` image
reference even though MinIO itself remains the chosen S3-compatible store.

## Chosen for local Compose (pending approval)

`elestio/minio:latest@sha256:25348a257f1ece1b192f25f6cd9854618fa86422ac87b494b5d4e629c556d4bd`

Observed registry config (arm64 manifest created 2025-10-15):

- entrypoint `/usr/bin/docker-entrypoint.sh`, cmd `["minio"]`
- volume `/data`, exposed port 9000
- env file-based root credential support (`MINIO_ROOT_USER_FILE`,
  `MINIO_ROOT_PASSWORD_FILE`) compatible with `MINIO_ROOT_USER` /
  `MINIO_ROOT_PASSWORD`.

Risk: third-party repackaged image with no version tag other than `latest`,
frozen at 2025-10-15; pinned only by digest. Approved by human on 2026-12-15 as
a local/v1 supply-chain decision (see Decision status below).

Alternatives considered:
- `bitnamilegacy/minio:2025.7.23-debian-12-r5` (also legacy/third-party;
  different path `/bitnami/minio/data` and scripts; pull also failed while
  Docker containerd was broken).
- Build MinIO from source at a pinned commit (more supply-chain control, adds
  build maintenance; not chosen for local slice).
- Switch to a different S3-compatible store (e.g. Garage/SeaweedFS/RustFS):
  architecture decision change; not chosen without approval.

## Decision status

Approved by human on 2026-12-15: use the pinned `elestio/minio` image for
local/v1 Compose. S3 remains a valid production option because the application
uses the S3 API; see "S3 consideration" below.

## S3 consideration (recommended direction)

Because MinIO is S3-API compatible, the application's object-storage layer can
be configured by endpoint/bucket/credentials:

- Local/dev and v1 single-host Compose: pinned MinIO above (private bucket).
- Production: AWS S3 or another S3-compatible endpoint behind the same
  interface, with bucket private and credentials from the host/cloud secret
  store, and IAM/least-privilege key policy instead of root MinIO creds.
- Keep API-mediated uploads/downloads and authenticated content streaming; do
  not rely on client-visible presigned URLs in v1.
- Bucket creation remains deferred to the ingestion slice; an S3 deployment
  would provision the bucket in infrastructure, not an init container.

This does not change v1 implementation tasks now; config abstraction and
production storage choice can be formalized in a later spec decision when
deployment target is chosen.
