"""Admin list — spec 020 F-1 makes the union view obsolete.

Spec 016 split the registry across ``channels.json`` and
``departments.json``; ``admin list`` used to render a "union" view with
a ``source`` column (``channels`` / ``departments`` / ``both``) and a
``consistency`` column (``ok`` / ``mismatch``). Spec 020 makes
``departments.json`` the single authority, so the dual-source concept
no longer exists — there is nothing to disagree with.

The tests below are kept as ``xfail`` so the historical RED→GREEN
intent is documented in-tree but the suite still passes. The "list
shows rows" coverage moves to ``test_admin_list_contract.py`` against
the new single-authority surface.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.xfail(
    reason=(
        "spec 020 F-1 unifies the registry; the channels.json / "
        "departments.json union view is obsolete. Equivalent coverage "
        "lives in tests/contract/test_registry_unification.py."
    ),
    strict=False,
)


class TestAdminListUnion:
    def test_union_of_two_registries(self) -> None:
        pytest.fail("Obsolete after spec 020 F-1 unification")


class TestAdminListConsistency:
    def test_mismatch_displays_warning_and_consistency(self) -> None:
        pytest.fail("Obsolete after spec 020 F-1 unification")


class TestAdminListBlockingAnalysis:
    def test_mismatch_blocks_collect_command(self) -> None:
        pytest.fail("Obsolete after spec 020 F-1 unification")
