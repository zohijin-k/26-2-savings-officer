"""Select observed calendar dates by policy meaning, never by a legacy alias."""
from datetime import date
import re
from collections.abc import Mapping

DATE_FIELDS = {
    "issue_date": "발급일", "payment_date": "결제일",
    "interview_date": "면접일", "exam_date": "응시일",
}


def document_date(fields: Mapping, basis: str) -> date | None:
    """A document date is a full ISO calendar day, not an instant or a prefix."""
    label = DATE_FIELDS.get(basis)
    value = fields.get(label) if label else None
    if type(value) is date:
        return value
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def requires_date(req, declared: date | None = None) -> bool:
    return req.date_basis != "none" and (
        (req.check_declared_date and declared is not None)
        or req.min_issue_date is not None or req.max_issue_date is not None
    )


def decision_date_confidence(fields, basis, fallback_reason=""):
    """Only fresh value-bound source evidence can qualify a selected date.

    Legacy rows retain their scalar contract. Hidden/unshown text cannot acquire
    certainty via stored metadata; malformed or value-mismatched metadata is
    unverified. This never changes raw/global OCR confidence or date values.
    """
    import json
    import math
    from .ocr_trust import _VISIBILITY_REASON

    if "판정날짜신뢰도" not in fields or basis == "none":
        return None
    if _VISIBILITY_REASON.search(str(fallback_reason or "")):
        return 0.0
    value = document_date(fields, basis)
    if value is None:
        return None  # Absence remains governed by the selected date policy.
    try:
        entry = json.loads(fields["판정날짜신뢰도"])[DATE_FIELDS[basis]]
        score = entry["confidence"]
        if (entry["value"] != value.isoformat() or isinstance(score, bool)
                or not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= 1):
            return 0.0
        return float(score)
    except (ValueError,TypeError,KeyError):
        return 0.0
