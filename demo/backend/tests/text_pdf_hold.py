"""Isolate pre-existing parser/policy regressions from the independent D10-b hold.

Opt in only in tests of another predicate, just like resident_hold_off. Production
has no environment bypass. test_nonresident_text_pdf and independent/audit corpora
exercise the default-on hold, reuse gating, normal-review cost and certain FAIL.
"""
import pytest
from engine_v2.pipeline import text_layer_trust


@pytest.fixture
def text_pdf_hold_off(monkeypatch):
    monkeypatch.setattr(text_layer_trust, "AUTO_PASS_HOLD", False)
