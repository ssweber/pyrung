"""Click logical-to-hardware mapping layer."""

from __future__ import annotations

from ._errors import (
    OldCommentFormError,
    SkippedAddressesWarning,
    SystemNicknameRepair,
    SystemNicknameRepairRequired,
)
from ._map import TagMap
from ._merge import merge_nickname_records
from ._migrations import (
    MIGRATIONS,
    CommentMigration,
    comment_needs_upgrade,
    old_form_tokens,
    pending_migrations,
    upgrade_comment,
)
from ._parsers import TagMeta, format_tag_meta, parse_tag_meta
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
    "TagMeta",
    "parse_tag_meta",
    "format_tag_meta",
    "merge_nickname_records",
    "MIGRATIONS",
    "CommentMigration",
    "comment_needs_upgrade",
    "old_form_tokens",
    "pending_migrations",
    "upgrade_comment",
]
