import pytest

from application.tree_state import FelledTreeRegistry, TreeStateError


def test_felled_tree_registry_starts_empty():
    registry = FelledTreeRegistry()

    assert len(registry) == 0
    assert registry.snapshot() == ()


def test_mark_felled_is_idempotent():
    registry = FelledTreeRegistry()

    assert registry.mark_felled("woodland-oak-west-01") is True
    assert registry.mark_felled("woodland-oak-west-01") is False
    assert registry.snapshot() == ("woodland-oak-west-01",)


def test_snapshot_is_sorted_and_immutable():
    registry = FelledTreeRegistry(
        ("woodland-oak-east-02", "woodland-oak-west-01")
    )

    assert registry.snapshot() == (
        "woodland-oak-east-02",
        "woodland-oak-west-01",
    )
    assert isinstance(registry.snapshot(), tuple)


def test_restore_replaces_existing_state():
    registry = FelledTreeRegistry(("old-tree",))

    registry.restore(("new-tree",))

    assert registry.snapshot() == ("new-tree",)


def test_restore_rejects_duplicate_ids_without_partial_mutation():
    registry = FelledTreeRegistry(("existing-tree",))

    with pytest.raises(TreeStateError, match="duplicates"):
        registry.restore(("new-tree", "new-tree"))

    assert registry.snapshot() == ("existing-tree",)


@pytest.mark.parametrize("invalid_id", ["", "   ", None, 1])
def test_registry_rejects_invalid_tree_ids(invalid_id):
    with pytest.raises(TreeStateError):
        FelledTreeRegistry((invalid_id,))


def test_restore_rejects_string_instead_of_id_collection():
    registry = FelledTreeRegistry()

    with pytest.raises(TreeStateError, match="iterable"):
        registry.restore("woodland-oak-west-01")
