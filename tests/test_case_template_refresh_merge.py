import pytest
from fastapi import HTTPException

from app.services.case_template_completion import merge_template_changes


def test_unedited_document_refreshes():
    assert merge_template_changes("Name: Old", "Name: Old", "Name: New") == "Name: New"


def test_no_template_change_preserves_manual_content():
    assert merge_template_changes("Original", "Edited", "Original") == "Edited"


def test_missing_snapshot_blocks_refresh():
    with pytest.raises(HTTPException) as exc:
        merge_template_changes(None, "Edited", "Updated")
    assert exc.value.status_code == 409


def test_overlapping_manual_change_blocks_refresh():
    with pytest.raises(HTTPException) as exc:
        merge_template_changes("Name: Alice; end.", "Name: Carol; end.", "Name: Bob; end.")
    assert exc.value.status_code == 409


def test_unrelated_manual_change_is_preserved():
    previous = "<p>Client name: Alice.</p><p>Original closing statement.</p>"
    current = "<p>Client name: Alice.</p><p>Edited closing statement.</p>"
    updated = "<p>Client name: Bob.</p><p>Original closing statement.</p>"
    assert merge_template_changes(previous, current, updated) == "<p>Client name: Bob.</p><p>Edited closing statement.</p>"


def test_large_edited_document_blocks_comparison():
    previous = "a" * 100001
    with pytest.raises(HTTPException) as exc:
        merge_template_changes(previous, previous + "edit", previous + "update")
    assert exc.value.status_code == 409
