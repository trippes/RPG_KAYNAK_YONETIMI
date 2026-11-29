"""NPC line-of-sight behavior against authoritative structure placements."""
from application.hex_map_definition import parse_hex_map
from application.hex_world_runtime import HexWorldRuntime, HexWorldStructurePlacement
from core.domain.spatial import (
    ConstructionPosition,
    EntityPosition,
    HexCoord,
    LocalHexPosition,
    MovementProfile,
    axial_to_world_point,
)


def make_runtime():
    definition = parse_hex_map({
        "schema_version": 2,
        "map_id": "field",
        "name": "Field",
        "geometry": {
            "type": "hex_axial",
            "orientation": "pointy_top",
            "coordinate_system": "axial",
        },
        "terrain_ids": ["grass"],
        "default_terrain": "grass",
        "valid_cells": [[0, 0], [1, 0], [2, 0]],
        "cell_overrides": [],
        "transitions": [],
    })
    runtime = HexWorldRuntime({"field": definition})
    runtime.register_entity(
        "guard", "npc", EntityPosition("field", LocalHexPosition(0, 0)),
        MovementProfile(),
    )
    runtime.register_entity(
        "hero", "player", EntityPosition("field", LocalHexPosition(2, 0)),
        MovementProfile(),
    )
    return runtime


def place_wall(runtime, *, blocks_npc_vision=True):
    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "wall-1",
            "wooden_wall_panel",
            ConstructionPosition(
                "field", axial_to_world_point(HexCoord(1, 0), runtime.HEX_SIZE),
            ),
            (HexCoord(1, 0),),
            "hero",
            "structure",
            True,
            True,
            False,
            blocks_npc_vision,
        ),
    ))


def test_npc_line_of_sight_is_clear_without_vision_blocking_structure():
    runtime = make_runtime()

    assert runtime.npc_has_line_of_sight("guard", "hero") is True


def test_wall_blocks_npc_line_of_sight():
    runtime = make_runtime()
    place_wall(runtime)

    assert runtime.npc_has_line_of_sight("guard", "hero") is False


def test_non_vision_blocking_structure_does_not_block_npc_line_of_sight():
    runtime = make_runtime()
    place_wall(runtime, blocks_npc_vision=False)

    assert runtime.npc_has_line_of_sight("guard", "hero") is True


def test_line_of_sight_observer_must_be_an_npc():
    runtime = make_runtime()

    try:
        runtime.npc_has_line_of_sight("hero", "guard")
    except ValueError as error:
        assert "NPC" in str(error)
    else:
        raise AssertionError("Player entities must not be accepted as NPC observers.")
