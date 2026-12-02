"""@brief CAD Studio/SolidWorks Skill 的能力真源读取与门禁工具。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping


MANIFEST_PATH = Path(__file__).resolve().parents[1] / "capabilities.yaml"
VALID_LEVELS = {"verified", "pilot", "reference_only", "not_implemented"}
_YEAR_PATTERN = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
VALID_ROUTE_SEMANTICS = {
    "automation_equivalent",
    "exact_automation",
    "exact_managed_addin",
    "exact_managed_plugin",
    "exact_native",
    "exact_native_addin",
    "open_format",
    "solver_native",
}


def manifest_path(path: str | Path | None = None) -> Path:
    """@brief 返回能力清单路径。"""
    return Path(path).expanduser().resolve() if path else MANIFEST_PATH


def load_capabilities(path: str | Path | None = None) -> dict[str, Any]:
    """@brief 读取 JSON-compatible YAML 能力清单并校验能力与多语言路由。"""
    source = manifest_path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("capabilities"), list):
        raise ValueError(f"能力清单格式无效: {source}")
    for item in payload["capabilities"]:
        if not isinstance(item, dict) or not item.get("id") or item.get("level") not in VALID_LEVELS:
            raise ValueError(f"能力清单条目无效: {item!r}")
    backends = payload.get("backend_catalog", {})
    routes = payload.get("operation_routes", [])
    if not isinstance(backends, dict) or not all(isinstance(item, dict) for item in backends.values()):
        raise ValueError("backend_catalog 必须是对象映射")
    if not isinstance(routes, list):
        raise ValueError("operation_routes 必须是数组")
    route_ids: set[str] = set()
    capability_ids = {str(item["id"]) for item in payload["capabilities"]}
    for route in routes:
        if not isinstance(route, dict) or not route.get("id") or route["id"] in route_ids:
            raise ValueError(f"操作路由 ID 无效或重复: {route!r}")
        route_ids.add(str(route["id"]))
        unknown_capabilities = set(route.get("capability_ids", [])) - capability_ids
        if unknown_capabilities:
            raise ValueError(f"路由 {route['id']} 引用了未知能力: {sorted(unknown_capabilities)}")
        candidates = route.get("candidates", [])
        if not isinstance(candidates, list):
            raise ValueError(f"路由 {route['id']} 的 candidates 必须是数组")
        for candidate in candidates:
            backend_id = candidate.get("backend") if isinstance(candidate, dict) else None
            semantics = candidate.get("semantics") if isinstance(candidate, dict) else None
            if backend_id not in backends:
                raise ValueError(f"路由 {route['id']} 引用了未知后端: {backend_id!r}")
            if semantics not in VALID_ROUTE_SEMANTICS:
                raise ValueError(f"路由 {route['id']} 的语义类型无效: {semantics!r}")
            if not isinstance(candidate.get("priority"), int):
                raise ValueError(f"路由 {route['id']} 的优先级必须是整数")
        unknown_diagnostics = set(route.get("diagnostic_backends", [])) - set(backends)
        if unknown_diagnostics:
            raise ValueError(f"路由 {route['id']} 引用了未知诊断后端: {sorted(unknown_diagnostics)}")
    return payload


def capability_index(payload: Mapping[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """@brief 返回能力 ID 到条目的索引。"""
    source = payload or load_capabilities()
    return {str(item["id"]): dict(item) for item in source.get("capabilities", [])}


def backend_index(payload: Mapping[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """@brief 返回执行后端 ID 到定义的索引。"""
    source = payload or load_capabilities()
    return {str(key): dict(value) for key, value in source.get("backend_catalog", {}).items()}


def operation_route_index(payload: Mapping[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """@brief 返回原子操作 ID 到多语言后端路由的索引。"""
    source = payload or load_capabilities()
    return {str(item["id"]): dict(item) for item in source.get("operation_routes", [])}


def resolve_operation_backend(
    operation_id: str,
    *,
    available_backends: Iterable[str] | None = None,
    available_requirements: Iterable[str] | None = None,
    solidworks_revision: str | None = None,
    exact_api: bool = False,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """@brief 按语义、版本、依赖和可用运行时选择最合适的语言后端。

    ``exact_api=False`` 允许优先选择官方 Automation 等价接口；只有调用者明确
    要求原始 ``I*`` 指针语义时，才会跳过 ``automation_equivalent`` 候选。
    """
    source = payload or load_capabilities()
    backends = backend_index(source)
    route = operation_route_index(source).get(operation_id)
    if route is None:
        return {
            "status": "blocked",
            "operation_id": operation_id,
            "error_code": "UNKNOWN_OPERATION_ROUTE",
            "reason": "能力矩阵中不存在该原子操作路由",
        }

    revision = str(solidworks_revision or "").strip()
    blocked_revisions = route.get("blocked_revisions", {})
    if revision and revision in blocked_revisions:
        return {
            "status": "blocked",
            "operation_id": operation_id,
            "error_code": "KNOWN_HOST_REVISION_BLOCKER",
            "reason": str(blocked_revisions[revision]),
            "solidworks_revision": revision,
            "diagnostic_backends": list(route.get("diagnostic_backends", [])),
            "review_required": True,
        }

    supplied_requirements = {str(item) for item in (available_requirements or [])}
    missing_requirements = [
        str(item) for item in route.get("requires", []) if str(item) not in supplied_requirements
    ]
    if missing_requirements:
        return {
            "status": "blocked",
            "operation_id": operation_id,
            "error_code": "MISSING_RUNTIME_REQUIREMENT",
            "reason": "缺少与编程语言无关的运行条件，切换语言不能解除阻塞",
            "missing_requirements": missing_requirements,
            "review_required": True,
        }

    candidates = sorted(route.get("candidates", []), key=lambda item: item["priority"])
    if not candidates:
        return {
            "status": "blocked",
            "operation_id": operation_id,
            "error_code": "NO_LANGUAGE_SUBSTITUTION",
            "reason": str(route.get("blocked_reason") or "该操作没有可用执行后端"),
            "review_required": bool(route.get("review_required", True)),
        }

    available = {str(item) for item in (available_backends or [])}
    considered: list[dict[str, Any]] = []
    for candidate in candidates:
        backend_id = str(candidate["backend"])
        semantics = str(candidate["semantics"])
        if exact_api and semantics == "automation_equivalent":
            considered.append({
                "backend": backend_id,
                "accepted": False,
                "reason": "调用者要求原始接口语义，不能使用 Automation 等价接口",
            })
            continue
        if backend_id not in available:
            considered.append({"backend": backend_id, "accepted": False, "reason": "运行时不可用"})
            continue
        backend = backends[backend_id]
        considered.append({"backend": backend_id, "accepted": True, "reason": "按优先级选中"})
        return {
            "status": "ready",
            "operation_id": operation_id,
            "backend": backend_id,
            "language": backend.get("language"),
            "runtime": backend.get("runtime"),
            "semantics": semantics,
            "exact_api_requested": exact_api,
            "review_required": bool(route.get("review_required", True)),
            "considered": considered,
            "notes": list(route.get("notes", [])),
        }

    return {
        "status": "unavailable",
        "operation_id": operation_id,
        "error_code": "NO_COMPATIBLE_BACKEND_AVAILABLE",
        "reason": "已知后端均不可用或不满足请求的接口语义",
        "exact_api_requested": exact_api,
        "considered": considered,
        "diagnostic_backends": list(route.get("diagnostic_backends", [])),
        "review_required": bool(route.get("review_required", True)),
    }


def backend_route_snapshot(payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """@brief 生成技能矩阵的语言、运行时与操作路由摘要。"""
    source = payload or load_capabilities()
    backends = backend_index(source)
    routes = operation_route_index(source)
    return {
        "schema_version": source.get("backend_schema_version", "1.0"),
        "backend_count": len(backends),
        "route_count": len(routes),
        "languages": sorted({str(item.get("language", "")) for item in backends.values()}),
        "backend_ids": sorted(backends),
        "operation_ids": sorted(routes),
    }


def capability_level(capability_id: str, payload: Mapping[str, Any] | None = None) -> str:
    """@brief 返回能力等级，未知能力按未实现处理。"""
    return capability_index(payload).get(capability_id, {}).get("level", "not_implemented")


def verified_years(values: Iterable[Any] | None) -> set[int]:
    """@brief 从 "2026"、"SOLIDWORKS 2026 SP1.1" 等版本串中提取四位年份。"""
    years: set[int] = set()
    for value in values or []:
        years.update(int(token) for token in _YEAR_PATTERN.findall(str(value)))
    return years


def solidworks_host_year(payload: Mapping[str, Any] | None = None) -> int | None:
    """@brief 从显式主机信息中解析 SolidWorks 年份；缺省返回 None。

    支持 ``solidworks_year`` / ``host_year`` / ``solidworks_version`` 以及
    ``solidworks_revision``（如 ``35.0.0`` → 2027）。
    """
    if not isinstance(payload, Mapping):
        return None
    for key in ("solidworks_year", "host_year"):
        value = payload.get(key)
        if value is None:
            continue
        try:
            return int(str(value).strip())
        except ValueError:
            pass
    version = payload.get("solidworks_version")
    if version is not None:
        years = verified_years([version])
        if years:
            return sorted(years)[0]
    revision = payload.get("solidworks_revision")
    if revision is not None:
        try:
            return int(str(revision).split(".")[0]) - 8 + 2000
        except (TypeError, ValueError):
            return None
    return None


def capability_host_verified(
    capability_id: str,
    solidworks_year: int | None,
    payload: Mapping[str, Any] | None = None,
) -> bool | None:
    """@brief 判断主机年份是否在该能力（或清单默认）已验证年份内；未知返回 None。"""
    if solidworks_year is None:
        return None
    source = payload or load_capabilities()
    item = capability_index(source).get(capability_id)
    if item is None:
        return None
    years = verified_years(item.get("verified_versions"))
    if not years:
        years = verified_years(source.get("verified_versions", {}).get("solidworks", []))
    return int(solidworks_year) in years if years else None


def unattended_allowed(
    capability_ids: Iterable[str],
    payload: Mapping[str, Any] | None = None,
    *,
    solidworks_year: int | None = None,
) -> bool:
    """@brief 判断一组能力是否允许无人值守执行；主机版本未验证时一律拒绝。"""
    year = solidworks_year if solidworks_year is not None else solidworks_host_year(payload)
    for capability_id in capability_ids:
        if capability_level(capability_id, payload) != "verified":
            return False
        if capability_host_verified(capability_id, year, payload) is False:
            return False
    return True


def capability_snapshot(capability_ids: Iterable[str] | None = None, payload: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """@brief 生成可写入任务证据的能力快照。"""
    index = capability_index(payload)
    selected = list(capability_ids) if capability_ids is not None else list(index)
    return [dict(index.get(capability_id, {"id": capability_id, "level": "not_implemented"})) for capability_id in selected]
