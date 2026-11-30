"""删除本地正文之前的四项校验。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VerifyReport:
    nas_accepted: bool
    manifest_matches: bool
    local_index_cold: bool
    local_hash_equals_manifest: bool


def may_release_local(report: VerifyReport) -> bool:
    return bool(
        report.nas_accepted
        and report.manifest_matches
        and report.local_index_cold
        and report.local_hash_equals_manifest
    )
