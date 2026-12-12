"""Click logical-to-hardware mapping layer."""

from __future__ import annotations

from ._errors import (
    OldCommentFormError,
    SkippedAddressesWarning,
    SystemNicknameRepair,
    SystemNicknameRepairRequired,
)
from ._map import TagMap
from ._migrations import (
    MIGRATIONS,
    CommentMigration,
    comment_needs_upgrade,
    old_form_tokens,
    pending_migrations,
    upgrade_comment,
)
from ._parsers import QUIET_FLAGS, TagMeta, format_tag_meta, parse_tag_meta
from ._types import MappedSlot, OwnerInfo, StructuredImport

__all__ = [
    "TagMap",
    "OldCommentFormError",
    "SkippedAddressesWarning",
    "SystemNicknameRepair",
    "SystemNicknameRepairRequired",
    "MappedSlot",
    "OwnerInfo",
    "StructuredImport",
    "QUIET_FLAGS",
    "TagMeta",
    "parse_tag_meta",
    "format_tag_meta",
    "MIGRATIONS",
    "CommentMigration",
    "comment_needs_upgrade",
    "old_form_tokens",
    "pending_migrations",
    "upgrade_comment",
]
