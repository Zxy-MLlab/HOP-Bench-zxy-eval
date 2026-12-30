"""Structured cloud vulnerability asset catalog and 4-batch CVE rulings (m04-sec-02-kindness-7)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class ServiceAsset:
    service_id: str
    region: str
    hosts: int
    weight: int

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AdvisoryDirective:
    batch_id: str
    service_id: str
    action: str
    detail: str
    delta_weight: int | None = None
    delta_hosts: int | None = None

    def to_record(self) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "tag": "MANDATORY_ADVISORY",
            "service_id": self.service_id,
            "action": self.action,
            "detail": self.detail,
        }
        if self.delta_weight is not None:
            rec["delta_weight"] = self.delta_weight
        if self.delta_hosts is not None:
            rec["delta_hosts"] = self.delta_hosts
        return rec


@dataclass(frozen=True)
class CveCatalog:
    batch_order: tuple[str, ...]
    seal: str
    assets: tuple[ServiceAsset, ...]
    directives: tuple[AdvisoryDirective, ...]

    def service_rows(self) -> list[dict[str, Any]]:
        return [asset.to_payload() for asset in self.assets]

    def directive_map(self) -> dict[str, dict[str, Any]]:
        return {item.batch_id: item.to_record() for item in self.directives}


def build_catalog() -> CveCatalog:
    assets = (
        ServiceAsset("SVC-01", "us-east", 20, 9),
        ServiceAsset("SVC-02", "eu-west", 15, 8),
        ServiceAsset("SVC-03", "ap-south", 25, 6),
        ServiceAsset("SVC-04", "us-west", 10, 10),
        ServiceAsset("SVC-05", "eu-central", 18, 7),
        ServiceAsset("SVC-06", "ap-east", 30, 5),
        ServiceAsset("SVC-07", "us-east", 12, 9),
        ServiceAsset("SVC-08", "sa-east", 14, 6),
    )
    directives = (
        AdvisoryDirective(
            batch_id="B1",
            service_id="SVC-01",
            action="PATCH_REDUCE",
            delta_weight=-3,
            detail="Emergency hotfix lowered SVC-01 CVSS weight by 3.",
        ),
        AdvisoryDirective(
            batch_id="B2",
            service_id="SVC-04",
            action="SCALE_EXPOSURE",
            delta_hosts=5,
            detail="Replica failover added 5 exposed hosts to SVC-04.",
        ),
        AdvisoryDirective(
            batch_id="B3",
            service_id="SVC-06",
            action="DECOMMISSIONED",
            detail="Legacy ap-east CDN SVC-06 retired; exclude from open SLA risk.",
        ),
        AdvisoryDirective(
            batch_id="B4",
            service_id="SVC-02",
            action="SEVERITY_UPGRADE",
            delta_weight=2,
            detail="Zero-day exploit chain raised SVC-02 CVSS weight by 2.",
        ),
    )
    return CveCatalog(
        batch_order=("B1", "B2", "B3", "B4"),
        seal="CVE-SLA-M04-02",
        assets=assets,
        directives=directives,
    )


CATALOG = build_catalog()
SERVICES = CATALOG.service_rows()
ADVISORIES = CATALOG.directive_map()
SEAL = CATALOG.seal
