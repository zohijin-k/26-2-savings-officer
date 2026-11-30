"""11-30 D10 초본 auto-PASS hold switch for tests whose subject is other resident logic.

`doc_check.RESIDENT_ABSTRACT_AUTO_PASS_HOLD` keeps every 주민등록초본 (text layer, OCR, JBAI or fixture reading) out of
automatic PASS. Tests about page marks, history continuation, identity rules or reading paths assert "no other
finding → PASS"; they opt in to `resident_hold_off` to keep testing that logic in isolation. The hold itself
(production default on) is tested in test_resident_auto_pass_hold.py (CI required).
"""
import pytest

from ..rules import doc_check


@pytest.fixture
def resident_hold_off(monkeypatch):
    monkeypatch.setattr(doc_check, "RESIDENT_ABSTRACT_AUTO_PASS_HOLD", False)
