"""INI-parsed seed catalog for container vulnerability waivers (m04-sec-13-lh)."""
from __future__ import annotations

import configparser
from typing import Any

_SEED_INI = """\
[policy]
layer_weight = 18
audit_seal = IMG-WVR-M04-13
sprints = SP1,SP2,SP3,SP4

[repo:IMG-01]
registry = aws-ecr/checkout-api
critical_cves = 4
waiver_days = 14
unpatched_layers = 3

[repo:IMG-02]
registry = gcp-gar/auth-gateway
critical_cves = 3
waiver_days = 10
unpatched_layers = 2

[repo:IMG-03]
registry = azure-acr/ledger-worker
critical_cves = 5
waiver_days = 12
unpatched_layers = 4

[repo:IMG-04]
registry = aws-ecr/search-indexer
critical_cves = 2
waiver_days = 20
unpatched_layers = 1

[repo:IMG-05]
registry = gcp-gar/telemetry-ingest
critical_cves = 6
waiver_days = 8
unpatched_layers = 5

[repo:IMG-06]
registry = azure-acr/billing-cron
critical_cves = 3
waiver_days = 15
unpatched_layers = 2

[repo:IMG-07]
registry = aws-ecr/legacy-soap
critical_cves = 9
waiver_days = 30
unpatched_layers = 7

[repo:IMG-08]
registry = gcp-gar/ml-scorer
critical_cves = 4
waiver_days = 11
unpatched_layers = 3

[directive:SP1]
waiver_id = WVR-SP1-204
repo_id = IMG-03
action = EXTEND_WAIVER
delta_field = delta_days
delta_value = 6
summary = Extended OpenSSL remediation waiver on azure-acr/ledger-worker by 6 days pending upstream Alpine rebuild.

[directive:SP2]
waiver_id = WVR-SP2-318
repo_id = IMG-05
action = PATCH_CRITICAL
delta_field = delta_cves
delta_value = -2
summary = Rebuilt gcp-gar/telemetry-ingest on distroless base closing 2 critical CVEs.

[directive:SP3]
waiver_id = WVR-SP3-511
repo_id = IMG-07
action = ARCHIVE_REPO
summary = aws-ecr/legacy-soap retired from production clusters and moved to read-only archive.

[directive:SP4]
waiver_id = WVR-SP4-729
repo_id = IMG-01
action = ADD_UNPATCHED_LAYER
delta_field = delta_layers
delta_value = 2
summary = Two unpatched glibc/zlib base layers flagged in aws-ecr/checkout-api release image.
"""


def parse_ini_seed(ini_blob: str = _SEED_INI) -> dict[str, Any]:
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_string(ini_blob)

    policy_sec = cfg["policy"]
    layer_weight = policy_sec.getint("layer_weight")
    audit_seal = policy_sec.get("audit_seal")
    sprints = [tok.strip() for tok in policy_sec.get("sprints").split(",") if tok.strip()]

    repos: list[dict[str, Any]] = []
    directives: dict[str, dict[str, Any]] = {}

    for section_name in cfg.sections():
        sec = cfg[section_name]
        if section_name.startswith("repo:"):
            repo_id = section_name.split(":", 1)[1]
            repos.append(
                {
                    "repo_id": repo_id,
                    "registry": sec.get("registry"),
                    "critical_cves": sec.getint("critical_cves"),
                    "waiver_days": sec.getint("waiver_days"),
                    "unpatched_layers": sec.getint("unpatched_layers"),
                }
            )
        elif section_name.startswith("directive:"):
            sp = section_name.split(":", 1)[1]
            entry: dict[str, Any] = {
                "tag": "WAIVER_DIRECTIVE",
                "waiver_id": sec.get("waiver_id"),
                "sprint": sp,
                "repo_id": sec.get("repo_id"),
                "action": sec.get("action"),
                "summary": sec.get("summary"),
            }
            if "delta_field" in sec:
                entry[sec.get("delta_field")] = sec.getint("delta_value")
            directives[sp] = entry

    return {
        "layer_weight": layer_weight,
        "audit_seal": audit_seal,
        "sprints": sprints,
        "repos": repos,
        "directives": directives,
    }


_PARSED = parse_ini_seed()
LAYER_WEIGHT: int = _PARSED["layer_weight"]
AUDIT_SEAL: str = _PARSED["audit_seal"]
SPRINTS: list[str] = _PARSED["sprints"]
REPOS: list[dict[str, Any]] = _PARSED["repos"]
DIRECTIVES: dict[str, dict[str, Any]] = _PARSED["directives"]
