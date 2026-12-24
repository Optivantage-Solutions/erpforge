# SPDX-License-Identifier: Apache-2.0
"""AWS provider Protocol + boto3 / mock implementations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class AwsProvider(Protocol):
    """Narrow surface used by hipaa-audit and log helpers — easy to mock in CI."""

    def describe_db_instances(self, db_instance_id: str) -> dict[str, Any]: ...

    def get_db_parameters(self, db_instance_id: str) -> dict[str, str]: ...

    def describe_security_group(self, group_id: str) -> dict[str, Any]: ...

    def get_instance(self, instance_id: str) -> dict[str, Any]: ...

    def get_bucket_encryption(self, bucket: str) -> dict[str, Any]: ...

    def get_public_access_block(self, bucket: str) -> dict[str, Any]: ...

    def get_bucket_policy(self, bucket: str) -> str | None: ...

    def describe_key(self, key_id: str) -> dict[str, Any]: ...

    def list_trails(self) -> list[dict[str, Any]]: ...

    def describe_secret(self, secret_id: str) -> dict[str, Any]: ...

    def get_log_events(
        self,
        *,
        log_group: str,
        filter_pattern: str | None = None,
        limit: int = 100,
    ) -> list[str]: ...


@dataclass
class MockAwsProvider:
    """In-memory AWS state for unit tests (zero credentials)."""

    db_instances: dict[str, dict[str, Any]] = field(default_factory=dict)
    db_parameters: dict[str, dict[str, str]] = field(default_factory=dict)
    security_groups: dict[str, dict[str, Any]] = field(default_factory=dict)
    instances: dict[str, dict[str, Any]] = field(default_factory=dict)
    buckets: dict[str, dict[str, Any]] = field(default_factory=dict)
    keys: dict[str, dict[str, Any]] = field(default_factory=dict)
    trails: list[dict[str, Any]] = field(default_factory=list)
    secrets: dict[str, dict[str, Any]] = field(default_factory=dict)
    log_events: dict[str, list[str]] = field(default_factory=dict)

    def describe_db_instances(self, db_instance_id: str) -> dict[str, Any]:
        if db_instance_id not in self.db_instances:
            raise KeyError(f"DB instance not found: {db_instance_id}")
        return dict(self.db_instances[db_instance_id])

    def get_db_parameters(self, db_instance_id: str) -> dict[str, str]:
        return dict(self.db_parameters.get(db_instance_id, {}))

    def describe_security_group(self, group_id: str) -> dict[str, Any]:
        if group_id not in self.security_groups:
            raise KeyError(f"security group not found: {group_id}")
        return dict(self.security_groups[group_id])

    def get_instance(self, instance_id: str) -> dict[str, Any]:
        if instance_id not in self.instances:
            raise KeyError(f"instance not found: {instance_id}")
        return dict(self.instances[instance_id])

    def get_bucket_encryption(self, bucket: str) -> dict[str, Any]:
        meta = self.buckets.get(bucket, {})
        enc = meta.get("encryption")
        if enc is None:
            raise KeyError(f"no encryption for bucket: {bucket}")
        return dict(enc)

    def get_public_access_block(self, bucket: str) -> dict[str, Any]:
        meta = self.buckets.get(bucket, {})
        block = meta.get("public_access_block")
        if block is None:
            raise KeyError(f"no public access block for bucket: {bucket}")
        return dict(block)

    def get_bucket_policy(self, bucket: str) -> str | None:
        meta = self.buckets.get(bucket, {})
        return meta.get("policy")

    def describe_key(self, key_id: str) -> dict[str, Any]:
        if key_id not in self.keys:
            raise KeyError(f"KMS key not found: {key_id}")
        return dict(self.keys[key_id])

    def list_trails(self) -> list[dict[str, Any]]:
        return [dict(t) for t in self.trails]

    def describe_secret(self, secret_id: str) -> dict[str, Any]:
        if secret_id not in self.secrets:
            raise KeyError(f"secret not found: {secret_id}")
        return dict(self.secrets[secret_id])

    def get_log_events(
        self,
        *,
        log_group: str,
        filter_pattern: str | None = None,
        limit: int = 100,
    ) -> list[str]:
        events = list(self.log_events.get(log_group, []))
        if filter_pattern:
            events = [e for e in events if filter_pattern in e]
        return events[:limit]


class Boto3AwsProvider:
    """Live boto3-backed provider (not used in CI)."""

    def __init__(self, *, region: str | None = None) -> None:
        import boto3

        self._session = boto3.Session(region_name=region)
        self._rds = self._session.client("rds")
        self._ec2 = self._session.client("ec2")
        self._s3 = self._session.client("s3")
        self._kms = self._session.client("kms")
        self._ct = self._session.client("cloudtrail")
        self._sm = self._session.client("secretsmanager")
        self._logs = self._session.client("logs")

    def describe_db_instances(self, db_instance_id: str) -> dict[str, Any]:
        resp = self._rds.describe_db_instances(DBInstanceIdentifier=db_instance_id)
        return resp["DBInstances"][0]

    def get_db_parameters(self, db_instance_id: str) -> dict[str, str]:
        inst = self.describe_db_instances(db_instance_id)
        group = inst["DBParameterGroups"][0]["DBParameterGroupName"]
        params: dict[str, str] = {}
        marker = None
        while True:
            kwargs: dict[str, Any] = {"DBParameterGroupName": group}
            if marker:
                kwargs["Marker"] = marker
            resp = self._rds.describe_db_parameters(**kwargs)
            for p in resp.get("Parameters", []):
                if p.get("ParameterValue") is not None:
                    params[p["ParameterName"]] = str(p["ParameterValue"])
            marker = resp.get("Marker")
            if not marker:
                break
        return params

    def describe_security_group(self, group_id: str) -> dict[str, Any]:
        resp = self._ec2.describe_security_groups(GroupIds=[group_id])
        return resp["SecurityGroups"][0]

    def get_instance(self, instance_id: str) -> dict[str, Any]:
        resp = self._ec2.describe_instances(InstanceIds=[instance_id])
        return resp["Reservations"][0]["Instances"][0]

    def get_bucket_encryption(self, bucket: str) -> dict[str, Any]:
        return self._s3.get_bucket_encryption(Bucket=bucket)

    def get_public_access_block(self, bucket: str) -> dict[str, Any]:
        return self._s3.get_public_access_block(Bucket=bucket)["PublicAccessBlockConfiguration"]

    def get_bucket_policy(self, bucket: str) -> str | None:
        try:
            return self._s3.get_bucket_policy(Bucket=bucket)["Policy"]
        except Exception:  # noqa: BLE001 — boto ClientError varies by region
            return None

    def describe_key(self, key_id: str) -> dict[str, Any]:
        meta = self._kms.describe_key(KeyId=key_id)["KeyMetadata"]
        rot = self._kms.get_key_rotation_status(KeyId=key_id)
        return {**meta, "KeyRotationEnabled": rot.get("KeyRotationEnabled", False)}

    def list_trails(self) -> list[dict[str, Any]]:
        return list(self._ct.describe_trails().get("trailList", []))

    def describe_secret(self, secret_id: str) -> dict[str, Any]:
        return self._sm.describe_secret(SecretId=secret_id)

    def get_log_events(
        self,
        *,
        log_group: str,
        filter_pattern: str | None = None,
        limit: int = 100,
    ) -> list[str]:
        kwargs: dict[str, Any] = {
            "logGroupName": log_group,
            "limit": limit,
            "interleaved": True,
        }
        if filter_pattern:
            kwargs["filterPattern"] = filter_pattern
        resp = self._logs.filter_log_events(**kwargs)
        return [e.get("message", "") for e in resp.get("events", [])]
