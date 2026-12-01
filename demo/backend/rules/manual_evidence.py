"""Unsupported evidence needs original review, not title/date-only approval.

This is a reader coverage boundary, not a new eligibility/rejection policy.
Keep each program's applicable types separate. See test_manual_evidence_review.
"""
from .doc_types import DocType

MANUAL_TYPES = {DocType.FARM_BIZ_CERT, DocType.FISHERY_BIZ_CERT, DocType.LABOR_CONTRACT}


def requires_manual_evidence(doc_type, tier):
    return tier != "fixture" and doc_type in MANUAL_TYPES
