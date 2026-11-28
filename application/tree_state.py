"""Persistent runtime state for felled scene trees."""

from __future__ import annotations

from collections.abc import Iterable


class TreeStateError(ValueError):
    """Invalid tree state or tree identity."""


class FelledTreeRegistry:
    """Track permanently felled tree object IDs for one gameplay session."""

    def __init__(self, felled_tree_ids: Iterable[str] = ()) -> None:
        self._felled_tree_ids: set[str] = set()
        for tree_id in felled_tree_ids:
            self.mark_felled(tree_id)

    @staticmethod
    def _validate_id(tree_id: str) -> str:
        if not isinstance(tree_id, str) or not tree_id.strip():
            raise TreeStateError("tree_id must be a non-empty string.")
        return tree_id

    def mark_felled(self, tree_id: str) -> bool:
        """Mark a tree as felled; return False when it was already felled."""
        normalized = self._validate_id(tree_id)
        if normalized in self._felled_tree_ids:
            return False
        self._felled_tree_ids.add(normalized)
        return True

    def is_felled(self, tree_id: str) -> bool:
        return self._validate_id(tree_id) in self._felled_tree_ids

    def snapshot(self) -> tuple[str, ...]:
        """Return a stable, immutable representation suitable for saving."""
        return tuple(sorted(self._felled_tree_ids))

    def restore(self, tree_ids: Iterable[str]) -> None:
        """Replace state from persisted IDs after validating the full input."""
        if isinstance(tree_ids, (str, bytes)):
            raise TreeStateError("tree_ids must be an iterable of tree ID strings.")
        normalized = tuple(self._validate_id(tree_id) for tree_id in tree_ids)
        if len(normalized) != len(set(normalized)):
            raise TreeStateError("tree_ids must not contain duplicates.")
        self._felled_tree_ids = set(normalized)

    def __len__(self) -> int:
        return len(self._felled_tree_ids)


__all__ = ["FelledTreeRegistry", "TreeStateError"]
