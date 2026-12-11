"""
Private object storage. Two backends with the same small interface:

- S3Storage: any S3-compatible bucket (Cloudflare R2 proposed). The bucket must be private;
  reads use presigned GET URLs that expire after MEDIA_URL_TTL_SECONDS.
- LocalStorage: development/test only (settings refuse it in staging/production). Files live
  outside any static/media URL; reads go through /api/v1/media/<id>/content with a signed,
  expiring token.
"""
from __future__ import annotations

import functools
import shutil
from datetime import datetime, timedelta, timezone as dt_tz
from pathlib import Path
from typing import BinaryIO

from django.conf import settings
from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse

SIGNING_SALT = "halqa.media.read"


class StorageError(Exception):
    """`category` is safe to log and show to admins (an S3 error code or exception name, never a message or URL)."""

    def __init__(self, msg: str = "", category: str = "storage_error"):
        super().__init__(msg)
        self.category = category


def _category(e: Exception) -> str:
    return str(getattr(e, "response", {}).get("Error", {}).get("Code", "")) or type(e).__name__


class StorageNotConfigured(StorageError):
    """MEDIA_STORAGE=none: the deployment has no bucket yet."""


class LocalStorage:
    name = "local"

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise StorageError("invalid key")
        return p

    def save(self, key: str, fileobj: BinaryIO, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as out:
            shutil.copyfileobj(fileobj, out)

    def open(self, key: str) -> BinaryIO:
        return open(self._path(key), "rb")

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def delete_many(self, keys: list[str]) -> None:
        for k in keys:
            self.delete(k)

    def read_url(self, key: str, *, media_id: str, request=None) -> tuple[str, datetime]:
        token = signing.dumps({"m": media_id}, salt=SIGNING_SALT)
        path = reverse("media-content", args=[media_id]) + f"?t={token}"
        url = request.build_absolute_uri(path) if request is not None else path
        return url, datetime.now(dt_tz.utc) + timedelta(seconds=settings.MEDIA_URL_TTL_SECONDS)


class S3Storage:
    name = "s3"

    def __init__(self):
        missing = [n for n in ("STORAGE_BUCKET", "STORAGE_ACCESS_KEY_ID", "STORAGE_SECRET_ACCESS_KEY") if not getattr(settings, n)]
        if missing:
            raise ImproperlyConfigured(f"Object storage is not configured: missing {', '.join(missing)}.")
        import boto3
        from botocore.config import Config

        self.bucket = settings.STORAGE_BUCKET
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.STORAGE_ENDPOINT_URL or None,
            region_name=settings.STORAGE_REGION or None,
            aws_access_key_id=settings.STORAGE_ACCESS_KEY_ID,
            aws_secret_access_key=settings.STORAGE_SECRET_ACCESS_KEY,
            # Path-style URLs (endpoint/bucket/key): the endpoint's TLS certificate always matches, whatever the bucket name.
            # Checksums only when the operation requires them: boto3 ≥ 1.36 otherwise sends CRC trailers that
            # Cloudflare R2 refuses on uploads (reads still work), which is Cloudflare's documented setting for boto3.
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=5, read_timeout=30,
                          request_checksum_calculation="when_required", response_checksum_validation="when_required"),
        )

    def save(self, key: str, fileobj: BinaryIO, content_type: str) -> None:
        try:
            self.client.upload_fileobj(fileobj, self.bucket, key, ExtraArgs={"ContentType": content_type})
        except Exception as e:  # noqa: BLE001 — surfaced as a clean API error
            raise StorageError(str(e), _category(e)) from e

    def open(self, key: str) -> BinaryIO:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"]

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except Exception as e:  # noqa: BLE001
            raise StorageError("delete failed", _category(e)) from e

    def delete_many(self, keys: list[str]) -> None:
        """One DeleteObjects request per 1,000 keys (a student with many recordings used to take one round trip each,
        which made a permanent delete outlast the admin portal's wait). Deleting a missing key succeeds. If the batch
        call itself is not accepted, falls back to one request per key. Any failure raises StorageError."""
        for i in range(0, len(keys), 1000):
            part = keys[i:i + 1000]
            try:
                resp = self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in part], "Quiet": True})
            except Exception as e:  # noqa: BLE001
                if _category(e) in ("NotImplemented", "MissingContentMD5", "InvalidRequest"):
                    for k in part:
                        self.delete(k)
                    continue
                raise StorageError("batch delete failed", _category(e)) from e
            errors = resp.get("Errors") or []
            if errors:
                raise StorageError("some objects were not deleted", str(errors[0].get("Code") or "DeleteError"))

    def check(self) -> str:
        """Can we use the bucket with these credentials? Returns "ok" or a category with the S3 error code
        (codes are safe to show; messages are not). Uses an object-level request because R2 tokens scoped to
        one bucket with Object Read & Write may not be allowed bucket-level calls such as HeadBucket."""
        try:
            self.client.head_object(Bucket=self.bucket, Key="_halqa_storage_check")
            return self._check_write()
        except Exception as e:  # noqa: BLE001
            code = str(getattr(e, "response", {}).get("Error", {}).get("Code", "")) or type(e).__name__
            if "SSL" in code:
                import re

                # e.g. SSLV3_ALERT_HANDSHAKE_FAILURE: Cloudflare refuses TLS for an unknown account ID.
                reason = re.findall(r"[A-Z][A-Z0-9_]{6,}", str(e))
                code += f" {reason[0]}" if reason else ""
                return (f"cannot use the storage endpoint [{code}] (usually a wrong account ID in "
                        "STORAGE_ENDPOINT_URL: use the 32-character Account ID from the R2 overview page)")
            if code in ("404", "NoSuchKey", "NotFound"):
                return self._check_write()  # authorised to read; the probe object simply does not exist
            if code in ("401", "403", "AccessDenied", "Unauthorized", "InvalidAccessKeyId", "SignatureDoesNotMatch"):
                return f"access denied [{code}] (check the access key, secret and that the token covers this bucket)"
            if code == "NoSuchBucket":
                return f"bucket not found [{code}] (check STORAGE_BUCKET and, for EU buckets, the .eu endpoint)"
            return f"cannot use the storage endpoint [{code}] (check STORAGE_ENDPOINT_URL)"

    def _check_write(self) -> str:
        """Reading alone is not enough: recordings are written (owner report 16 Nov 2026: the check passed with a
        token that could not save). One tiny object, overwritten each time; the result is cached for a minute."""
        try:
            self.client.put_object(Bucket=self.bucket, Key="_halqa_storage_check", Body=b"ok", ContentType="text/plain")
            return "ok"
        except Exception as e:  # noqa: BLE001
            code = _category(e)
            if code in ("401", "403", "AccessDenied", "Unauthorized"):
                return f"write denied [{code}] (the R2 token must have Object Read & Write on this bucket)"
            if code == "NoSuchBucket":
                return f"bucket not found [{code}] (STORAGE_BUCKET «{self.bucket}»{self._visible_buckets()}; an EU bucket needs the .eu endpoint)"
            return f"cannot save to the bucket [{code}]"

    def _visible_buckets(self) -> str:
        """Bucket names this key can list (Admin tokens can; bucket-scoped tokens cannot). Names only, never keys."""
        try:
            names = [b["Name"] for b in self.client.list_buckets().get("Buckets", [])][:10]
        except Exception:  # noqa: BLE001
            return ""
        return f"; buckets this key sees at this endpoint: {', '.join(names) if names else 'none'}"

    def read_url(self, key: str, *, media_id: str, request=None) -> tuple[str, datetime]:
        ttl = settings.MEDIA_URL_TTL_SECONDS
        url = self.client.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=ttl)
        return url, datetime.now(dt_tz.utc) + timedelta(seconds=ttl)


_check_cache: dict = {}


def storage_check() -> str:
    """The bucket check with its diagnosis: "not_configured", "configured" or "error: <what to fix>", cached for a
    minute. Internal only (it can name buckets and settings): the server log shows it when the check fails."""
    if settings.MEDIA_STORAGE == "none":
        return "not_configured"
    if settings.MEDIA_STORAGE == "local":
        return "configured"
    import logging
    import time

    now = time.monotonic()
    if _check_cache.get("at", -1e9) + 60 < now:
        try:
            result = get_storage().check()
        except ImproperlyConfigured:
            result = "incomplete settings (STORAGE_BUCKET, STORAGE_ACCESS_KEY_ID, STORAGE_SECRET_ACCESS_KEY)"
        _check_cache.update(at=now, result="configured" if result == "ok" else "error: " + result)
        if result != "ok":
            logging.getLogger(__name__).error("storage_check_failed", extra={"detail": _check_cache["result"]})
    return _check_cache["result"]


def storage_status() -> str:
    """For anonymous /api/ready: "not_configured", "configured" or "error" (details: storage_check, server log)."""
    st = storage_check()
    return "error" if st.startswith("error") else st


@functools.cache
def get_storage() -> LocalStorage | S3Storage:
    if settings.MEDIA_STORAGE == "none":
        raise StorageNotConfigured("No media storage configured (MEDIA_STORAGE=none).")
    if settings.MEDIA_STORAGE == "local":
        return LocalStorage(settings.MEDIA_LOCAL_ROOT)
    return S3Storage()


def verify_read_token(token: str, media_id: str) -> bool:
    try:
        data = signing.loads(token, salt=SIGNING_SALT, max_age=settings.MEDIA_URL_TTL_SECONDS)
    except signing.BadSignature:
        return False
    return data.get("m") == media_id
