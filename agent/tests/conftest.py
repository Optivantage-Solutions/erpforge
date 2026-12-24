# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures for erpforge tests (zero AWS credentials)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from erpforge.aws.provider import MockAwsProvider

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = REPO_ROOT / "examples"
SCHEMA = EXAMPLES / "tenant.schema.json"
SAMPLE_TENANT = EXAMPLES / "tenant.yaml"


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def schema_path() -> Path:
    return SCHEMA


@pytest.fixture
def sample_tenant_path() -> Path:
    return SAMPLE_TENANT


@pytest.fixture
def hipaa_tenant_yaml(tmp_path: Path) -> Path:
    """Write a HIPAA-compliant tenant.yaml with Phase 3 guardrail fields."""
    data = yaml.safe_load(SAMPLE_TENANT.read_text(encoding="utf-8"))
    guard = data["spec"].setdefault("agent_guardrails", {})
    guard["allow_prod_write"] = False
    guard["allow_prod_phi_read"] = False
    guard["allow_staging_shell"] = True
    data["spec"]["staging"]["disable_crons"] = True
    data["spec"]["staging"]["mail_capture"] = "mailpit"
    path = tmp_path / "tenant.yaml"
    path.write_text(yaml.dump(data, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture
def compliant_aws() -> MockAwsProvider:
    return MockAwsProvider(
        keys={
            "arn:aws:kms:us-east-1:123:key/cmk": {
                "KeyId": "cmk",
                "KeyManager": "CUSTOMER",
                "KeyRotationEnabled": True,
            }
        },
        db_instances={
            "acme-db": {
                "DBInstanceIdentifier": "acme-db",
                "StorageEncrypted": True,
                "PubliclyAccessible": False,
                "BackupRetentionPeriod": 35,
                "DBParameterGroups": [{"DBParameterGroupName": "acme-pg"}],
            }
        },
        db_parameters={"acme-db": {"rds.force_ssl": "1"}},
        instances={
            "i-abc": {
                "InstanceId": "i-abc",
                "MetadataOptions": {"HttpTokens": "required"},
                "SecurityGroups": [{"GroupId": "sg-app"}],
            }
        },
        security_groups={
            "sg-app": {
                "GroupId": "sg-app",
                "IpPermissions": [
                    {
                        "IpProtocol": "tcp",
                        "FromPort": 443,
                        "ToPort": 443,
                        "IpRanges": [{"CidrIp": "0.0.0.0/0"}],
                    }
                ],
            }
        },
        buckets={
            "acme-backups": {
                "encryption": {
                    "ServerSideEncryptionConfiguration": {
                        "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}}]
                    }
                },
                "public_access_block": {
                    "BlockPublicAcls": True,
                    "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True,
                    "RestrictPublicBuckets": True,
                },
                "policy": json_tls_policy(),
            }
        },
        secrets={
            "acme/db": {"Name": "acme/db", "KmsKeyId": "arn:aws:kms:us-east-1:123:key/cmk"}
        },
        trails=[{"Name": "acme-trail", "IsMultiRegionTrail": True}],
    )


@pytest.fixture
def noncompliant_aws() -> MockAwsProvider:
    return MockAwsProvider(
        keys={
            "aws/rds": {
                "KeyId": "aws/rds",
                "KeyManager": "AWS",
                "KeyRotationEnabled": False,
            }
        },
        db_instances={
            "bad-db": {
                "DBInstanceIdentifier": "bad-db",
                "StorageEncrypted": False,
                "PubliclyAccessible": True,
                "BackupRetentionPeriod": 7,
                "DBParameterGroups": [{"DBParameterGroupName": "bad-pg"}],
            }
        },
        db_parameters={"bad-db": {"rds.force_ssl": "0"}},
        instances={
            "i-bad": {
                "InstanceId": "i-bad",
                "MetadataOptions": {"HttpTokens": "optional"},
                "SecurityGroups": [{"GroupId": "sg-bad"}],
            }
        },
        security_groups={
            "sg-bad": {
                "GroupId": "sg-bad",
                "IpPermissions": [
                    {
                        "IpProtocol": "tcp",
                        "FromPort": 22,
                        "ToPort": 22,
                        "IpRanges": [{"CidrIp": "0.0.0.0/0"}],
                    }
                ],
            }
        },
        buckets={
            "open-bucket": {
                # missing encryption → KeyError → FAIL
                "public_access_block": {
                    "BlockPublicAcls": False,
                    "IgnorePublicAcls": False,
                    "BlockPublicPolicy": False,
                    "RestrictPublicBuckets": False,
                },
                "policy": None,
            }
        },
        secrets={"plain": {"Name": "plain"}},
        trails=[],
    )


def json_tls_policy() -> str:
    return (
        '{"Version":"2012-10-17","Statement":[{'
        '"Effect":"Deny","Principal":"*","Action":"s3:*",'
        '"Resource":["arn:aws:s3:::acme-backups","arn:aws:s3:::acme-backups/*"],'
        '"Condition":{"Bool":{"aws:SecureTransport":"false"}}'
        "}]}"
    )
