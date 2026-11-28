"""Persistence contract for felled scene-tree state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .tree_state import FelledTreeRegistry, TreeStateError

TREE_STATE_SCHEMA = "rpg-felled-tree-state"
TREE_STATE_SCHEMA_VERSION = 1


class TreePersistenceError(ValueError):
    """Invalid persisted felled-tree state."""


@dataclass(frozen=True)
class FelledTreeSnapshot:
    """Immutable, deterministic save representation of felled tree IDs."""

    felled_tree_ids: tuple[str, ...]
    schema: str = TREE_STATE_SCHEMA
    schema_version: int = TREE_STATE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema != TREE_STATE_SCHEMA:
            raise TreePersistenceError("Unknown tree-state schema.")
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != TREE_STATE_SCHEMA_VERSION
        ):
            raise TreePersistenceError("Unsupported tree-state schema version.")
        try:
            registry = FelledTreeRegistry()
            registry.restore(self.felled_tree_ids)
        except (TreeStateError, TypeError) as error:
            raise TreePersistenceError("Invalid felled-tree IDs.") from error
        if not isinstance(self.felled_tree_ids, tuple):
            raise TreePersistenceError("felled_tree_ids must be an immutable tuple.")
        if registry.snapshot() != self.felled_tree_ids:
            raise TreePersistenceError("Felled-tree IDs must be sorted and unique.")

    @classmethod
    def from_registry(cls, registry: FelledTreeRegistry) -> "FelledTreeSnapshot":
        if not isinstance(registry, FelledTreeRegistry):
            raise TypeError("registry must be FelledTreeRegistry.")
        return cls(registry.snapshot())

    def restore(self) -> FelledTreeRegistry:
        return FelledTreeRegistry(self.felled_tree_ids)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "felled_tree_ids": list(self.felled_tree_ids),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "FelledTreeSnapshot":
        if not isinstance(data, Mapping):
            raise TreePersistenceError("Tree-state snapshot must be an object.")
        if set(data) != {"schema", "schema_version", "felled_tree_ids"}:
            raise TreePersistenceError("Tree-state snapshot has missing or unknown fields.")
        ids = data.get("felled_tree_ids")
        if not isinstance(ids, list):
            raise TreePersistenceError("felled_tree_ids must be a list.")
        try:
            return cls(tuple(ids), data.get("schema"), data.get("schema_version"))
        except (TypeError, ValueError) as error:
            if isinstance(error, TreePersistenceError):
                raise
            raise TreePersistenceError("Invalid tree-state snapshot.") from error


__all__ = [
    "TREE_STATE_SCHEMA",
    "TREE_STATE_SCHEMA_VERSION",
    "TreePersistenceError",
    "FelledTreeSnapshot",
]
