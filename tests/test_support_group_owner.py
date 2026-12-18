"""Virtual group-owner authorization for the fixed Foxora support ID.

Run with ``python tests/test_support_group_owner.py`` or pytest. These tests
use isolated monkeypatches and never read credentials or edit persisted group
owner records.
"""
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules import support_access, admin_tools, group_admin_manager
from modules.manage_features import access, command_restrict, reports, two_factor

CHAT = -10012345678901
STORED_OWNER = 41234567
SUPPORT = support_access.SUPPORT_USER_ID
STRANGER = 49876543
GLOBAL = 12345678


def test_support_has_group_owner_authority_without_changing_owner_identity():
    stored_owner = {"id": STORED_OWNER}
    get_owner = lambda _chat: stored_owner["id"]
    with (
        patch.object(admin_tools, "get_group_owner", side_effect=get_owner),
        patch.object(admin_tools, "is_admin", return_value=False),
        patch.object(admin_tools, "is_global_owner",
                     side_effect=lambda uid: str(uid) == str(GLOBAL)),
        patch.object(group_admin_manager, "get_group_owner", side_effect=get_owner),
    ):
        assert support_access.is_support_group_owner(CHAT, SUPPORT)
        assert not support_access.is_support_group_owner(None, SUPPORT)
        assert not support_access.is_support_group_owner(CHAT, STRANGER)

        # Permission checks see support as the effective group owner, while
        # identity/display/storage APIs continue to return the actual owner.
        assert access.is_group_owner(CHAT, SUPPORT)
        assert access.is_group_owner(CHAT, STORED_OWNER)
        assert not access.is_group_owner(CHAT, STRANGER)
        assert access.owner_id(CHAT) == STORED_OWNER
        assert admin_tools.has_admin_permission(CHAT, SUPPORT)
        assert admin_tools.has_zero_permission(CHAT, SUPPORT)
        assert not admin_tools.is_global_owner(SUPPORT)
        assert group_admin_manager.is_registered_group_owner(CHAT, SUPPORT)
        assert group_admin_manager.require_owner(CHAT, SUPPORT) is None
        assert two_factor.is_registered_owner(CHAT, SUPPORT)
        assert command_restrict.is_any_owner(CHAT, SUPPORT)
        assert stored_owner["id"] == STORED_OWNER


def test_report_decision_accepts_support_but_keeps_report_owner():
    case = {
        "case_id": "case-1",
        "owner_id": str(STORED_OWNER),
        "reporter_id": "90001",
        "target_id": "90002",
        "state": "pending",
    }
    with (
        patch.object(reports, "get_case", return_value=case),
        patch.object(reports, "_set_state",
                     side_effect=lambda _chat, _case_id, state, **extra:
                     {**case, **extra, "state": state}),
    ):
        result = reports.reject(CHAT, "case-1", actor_id=SUPPORT)
    assert result["state"] == "rejected"
    assert case["owner_id"] == str(STORED_OWNER)
    assert result["decided_by"] == str(SUPPORT)


def test_support_can_register_directly_but_transfer_command_stays_restricted():
    from modules import owner_transfer

    changed = []
    with (
        patch.object(owner_transfer, "_load", return_value={"users": {}, "groups": {}}),
        patch.object(owner_transfer, "set_group_owner",
                     side_effect=lambda *args: changed.append(args)),
    ):
        ok, reason = owner_transfer._commit_transfer(CHAT, SUPPORT, STRANGER)
    assert (ok, reason) == (False, "support_cannot_change_owner")
    assert changed == []
    assert support_access.can_assign_registered_owner(SUPPORT, STRANGER)


def test_non_support_user_does_not_get_the_virtual_owner_role():
    assert not support_access.is_support(STRANGER)
    assert not support_access.is_support_group_owner(CHAT, STRANGER)
    assert not support_access.is_support_group_owner(CHAT, "support_fox")


if __name__ == "__main__":
    for test in (
        test_support_has_group_owner_authority_without_changing_owner_identity,
        test_report_decision_accepts_support_but_keeps_report_owner,
        test_support_can_register_directly_but_transfer_command_stays_restricted,
        test_non_support_user_does_not_get_the_virtual_owner_role,
    ):
        test()
    print("support group-owner authorization: 4 passed")
