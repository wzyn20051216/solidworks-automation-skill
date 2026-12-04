"""@brief Capability Facade 单元测试（读取真实 capabilities.yaml，不依赖 SolidWorks）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from core.capability import (  # noqa: E402
    capability_gap,
    get_backend_candidates,
    get_capability,
    get_capability_status,
    get_operation_route,
    load_capabilities,
    requires_review,
    resolve_backend,
)


def test_load_capabilities_reads_existing_yaml():
    payload = load_capabilities()
    assert payload["schema_version"] == "1.0"
    assert isinstance(payload["capabilities"], list)
    assert len(payload["capabilities"]) > 0


def test_get_capability_reads_verified_capability():
    item = get_capability("part_and_features")
    assert item is not None
    assert item["level"] == "verified"
    assert item["backends"] == ["solidworks-com"]


def test_get_capability_missing_returns_none():
    assert get_capability("does_not_exist") is None


def test_get_capability_status_verified():
    status = get_capability_status("part_and_features")
    assert status["status"] == "verified"
    assert status["review_required"] is False
    assert status["unattended_allowed"] is True


def test_get_capability_status_pilot():
    status = get_capability_status("sheet_metal")
    assert status["status"] == "pilot"
    assert status["review_required"] is True
    assert status["unattended_allowed"] is False


def test_get_capability_status_unknown():
    status = get_capability_status("does_not_exist")
    assert status["status"] == "unknown"
    assert status["review_required"] is None
    assert status["capability"] is None


def test_requires_review_capability():
    assert requires_review(capability_id="part_and_features") is False
    assert requires_review(capability_id="sheet_metal") is True
    assert requires_review(capability_id="does_not_exist") is None


def test_requires_review_operation():
    assert requires_review(operation_id="solidworks_standard_automation") is True
    assert requires_review(operation_id="does_not_exist") is None


def test_resolve_backend_reuses_existing_router():
    result = resolve_backend(
        "solidworks_standard_automation",
        available_backends=["solidworks-com-pywin32"],
    )
    assert result["status"] == "ready"
    assert result["backend"] == "solidworks-com-pywin32"
    assert result["review_required"] is True


def test_resolve_backend_no_backend_available():
    result = resolve_backend("solidworks_standard_automation", available_backends=[])
    assert result["status"] == "unavailable"
    assert result["error_code"] == "NO_COMPATIBLE_BACKEND_AVAILABLE"


def test_resolve_backend_unknown_operation():
    result = resolve_backend("does_not_exist", available_backends=["solidworks-com-pywin32"])
    assert result["status"] == "blocked"
    assert result["error_code"] == "UNKNOWN_OPERATION_ROUTE"


def test_get_backend_candidates_sorted():
    candidates = get_backend_candidates("solidworks_standard_automation")
    assert candidates
    priorities = [candidate["priority"] for candidate in candidates]
    assert priorities == sorted(priorities)
    assert candidates[0]["backend"] == "solidworks-com-pywin32"


def test_get_operation_route():
    route = get_operation_route("solidworks_standard_automation")
    assert route is not None
    assert route["review_required"] is True
    assert get_operation_route("does_not_exist") is None


def test_capability_gap_shape():
    gap = capability_gap("fancy_gear", "no tool and no backend")
    assert gap["status"] == "capability_gap"
    assert gap["requested_capability"] == "fancy_gear"
    assert gap["reason"] == "no tool and no backend"
    assert gap["searched_existing_tools"] is True
    assert gap["searched_backends"] is True
    assert gap["recommended_action"] == "agent_resolution_required"


def test_verified_years_extracts_four_digit_years():
    import capabilities as caps

    assert caps.verified_years(["2026", "SOLIDWORKS 2026 SP1.1", "2024"]) == {2024, 2026}
    assert caps.verified_years(None) == set()
    assert caps.verified_years(["SW2026", "2024x"]) == {2024, 2026}
    assert caps.verified_years(["12345"]) == set()


def test_solidworks_host_year_from_payload_fields():
    import capabilities as caps

    assert caps.solidworks_host_year({"solidworks_year": 2027}) == 2027
    assert caps.solidworks_host_year({"host_year": "2026"}) == 2026
    assert caps.solidworks_host_year({"solidworks_version": "SOLIDWORKS 2027 SP0"}) == 2027
    assert caps.solidworks_host_year({"solidworks_revision": "35.0.0"}) == 2027
    assert caps.solidworks_host_year({}) is None
    assert caps.solidworks_host_year(None) is None


def test_unattended_allowed_blocks_unverified_host_year():
    import capabilities as caps

    assert caps.unattended_allowed(["holes_and_finishing"], solidworks_year=2027) is False
    assert caps.unattended_allowed(["holes_and_finishing"], solidworks_year=2026) is True
    assert caps.unattended_allowed(["sheet_metal"], solidworks_year=2026) is False


def test_get_capability_status_exposes_unverified_host():
    status = get_capability_status("holes_and_finishing", solidworks_year=2027)
    assert status["host_version"] == 2027
    assert status["host_version_verified"] is False
    assert status["host_version_unverified"] is True
    assert status["unattended_allowed"] is False


def test_get_capability_status_verified_host():
    status = get_capability_status("holes_and_finishing", solidworks_year=2026)
    assert status["host_version_verified"] is True
    assert status["host_version_unverified"] is False
    assert status["unattended_allowed"] is True


def test_get_capability_status_without_host_does_not_claim_verification():
    status = get_capability_status("holes_and_finishing")
    assert status["host_version"] is None
    assert status["host_version_verified"] is None
    assert status["host_version_unverified"] is False
