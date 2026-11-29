"""End-to-end GameApplication save/load coverage for authoritative hex state."""

import json

import pytest

from application import (
    GameApplication,
    GameplayService,
    HexWorldPersistenceError,
)
from application.content_loader import load_content_package
from application.hex_world_runtime import HexWorldRuntime
from core.domain.spatial import (
    ConstructionPosition, EntityPosition, HexCoord, LocalHexPosition,
    MovementProfile, axial_to_world_point,
)
from application.hex_world_runtime import HexWorldStructurePlacement
from core.foundation import WorldId
from npc import NPC
from resources import Quantity, ResourceType, ResourceUnit, WorldResourceNode


def create_content_package(tmp_path):
    root = tmp_path / "hex-save-package"
    maps = root / "maps"
    maps.mkdir(parents=True)
    (root / "manifest.json").write_text(json.dumps({
        "schema_version": 1,
        "package_id": "hex-save-test",
        "package_version": "1.0.0",
        "files": {"starter": "starter.json"},
        "maps": "maps",
        "world_map": "world-map.json",
    }), encoding="utf-8")
    (root / "starter.json").write_text(
        json.dumps({"schema_version": 1}),
        encoding="utf-8",
    )
    (maps / "field.json").write_text(json.dumps({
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
    }), encoding="utf-8")
    (root / "world-map.json").write_text(json.dumps({
        "schema_version": 1,
        "id": "test-world-map",
        "name": "Test World Map",
        "maps": [{
            "map_id": "field",
            "position": {"q": 0, "r": 0},
        }],
    }), encoding="utf-8")
    return root


def make_application(tmp_path):
    app = GameApplication.create_default()
    app._content_package_path = create_content_package(tmp_path)
    bundle = app.holder.current
    world = bundle.session.worlds.create("Save World", world_id="save-world")
    bundle.session.worlds.set_active(world.world_id)

    service = GameplayService(app)
    service.configure_player_context("hero", "player", "hero")
    service.register_actor("hero", "player")
    service.register_npc(NPC("guard", "Guard"))
    service.register_actor("guard", "npc")
    bundle = app.holder.current
    bundle.resource_nodes.add(WorldResourceNode(
        "iron-node",
        world.world_id,
        ResourceType("iron"),
        Quantity(8, ResourceUnit.ITEM),
        Quantity(10, ResourceUnit.ITEM),
        Quantity(1, ResourceUnit.ITEM),
    ))

    package = load_content_package(app._content_package_path)
    runtime = HexWorldRuntime(
        package.hex_map_definitions,
        world_map_definition=package.world_map_definition,
        world_id=WorldId(world.world_id),
    )
    service.hex_world_runtime_owner.get_or_create(lambda: runtime)
    service.hex_actor_binding.register_spatial(
        "hero",
        "player",
        EntityPosition("field", LocalHexPosition(0, 0)),
    )
    service.npc_hex_binding.register_spatial(
        "guard",
        EntityPosition("field", LocalHexPosition(1, 0)),
    )
    service.resource_node_hex_binding.register_spatial(
        "iron-node",
        EntityPosition("field", LocalHexPosition(0, 0)),
    )
    runtime.restore_patrol_indices({"guard": 2})
    return app, bundle, runtime


def test_game_application_save_load_round_trips_hex_runtime_and_domain_owners(tmp_path):
    app, _bundle, source_runtime = make_application(tmp_path)
    save_path = tmp_path / "hex-save.json"

    app.save(save_path)
    loaded_bundle = app.load(save_path)
    restored_runtime = loaded_bundle.hex_world_runtime

    assert restored_runtime is not None
    assert restored_runtime.world_id == WorldId("save-world")
    assert restored_runtime.entities() == source_runtime.entities()
    assert restored_runtime.occupancy.snapshot() == source_runtime.occupancy.snapshot()
    assert dict(restored_runtime.patrol_indices) == {"guard": 2}
    assert loaded_bundle.actors.get("hero").world_id == "save-world"
    assert loaded_bundle.social.npcs.get("guard") is not None
    assert loaded_bundle.resource_nodes.get("iron-node") is not None


def test_game_application_save_rejects_unowned_spatial_objects(tmp_path):
    app, _bundle, runtime = make_application(tmp_path)
    runtime.register_entity(
        "unknown-object",
        "object",
        EntityPosition("field", LocalHexPosition(2, 0)),
        MovementProfile(can_move=False),
    )

    with pytest.raises(HexWorldPersistenceError, match="no resource/container owner"):
        app.save(tmp_path / "invalid-save.json")


def test_game_application_load_rejects_hex_snapshot_for_another_world_atomically(tmp_path):
    app, original_bundle, _runtime = make_application(tmp_path)
    save_path = tmp_path / "hex-save.json"
    app.save(save_path)

    data = json.loads(save_path.read_text(encoding="utf-8"))
    data["hex_world"]["world_id"] = "other-world"
    save_path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(HexWorldPersistenceError, match="actor belongs to another world"):
        app.load(save_path)

    assert app.holder.current is original_bundle


def test_game_application_save_rejects_runtime_outside_active_world(tmp_path):
    app, bundle, _runtime = make_application(tmp_path)
    other = bundle.session.worlds.create("Other", world_id="other-world")
    bundle.session.worlds.set_active(other.world_id)

    with pytest.raises(ValueError, match="scoped to the active Core world"):
        app.save(tmp_path / "wrong-world-save.json")


def test_game_application_save_load_round_trips_placed_structure_records(tmp_path):
    app, _bundle, runtime = make_application(tmp_path)
    anchor = axial_to_world_point(HexCoord(2, 0), runtime.HEX_SIZE)
    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "structure-00000007",
            "wooden_floor_panel",
            ConstructionPosition("field", anchor),
            (HexCoord(2, 0),),
            "hero",
        ),
    ))

    save_path = tmp_path / "placed-floor-save.json"
    app.save(save_path)
    loaded_bundle = app.load(save_path)

    assert loaded_bundle.hex_world_runtime is not None
    assert loaded_bundle.hex_world_runtime.structure_placements() == runtime.structure_placements()

def test_restoring_wooden_floor_allows_actor_to_stand_on_its_cell(tmp_path):
    _app, _bundle, runtime = make_application(tmp_path)
    anchor = axial_to_world_point(HexCoord(0, 0), runtime.HEX_SIZE)

    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "structure-00000008",
            "wooden_floor_panel",
            ConstructionPosition("field", anchor),
            (HexCoord(0, 0),),
            "hero",
        ),
    ))

    assert len(runtime.structure_placements("field")) == 1
    assert runtime.entity("hero").position.cell == LocalHexPosition(0, 0)

def test_game_application_save_load_keeps_actor_on_placed_wooden_floor(tmp_path):
    app, _bundle, runtime = make_application(tmp_path)
    anchor = axial_to_world_point(HexCoord(2, 0), runtime.HEX_SIZE)
    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "structure-00000009",
            "wooden_floor_panel",
            ConstructionPosition("field", anchor),
            (HexCoord(2, 0),),
            "hero",
        ),
    ))

    runtime.remove_entity("guard")
    assert runtime.move_to("hero", LocalHexPosition(1, 0)).success
    assert runtime.move_to("hero", LocalHexPosition(2, 0)).success

    save_path = tmp_path / "actor-on-floor-save.json"
    app.save(save_path)
    loaded_bundle = app.load(save_path)
    restored_runtime = loaded_bundle.hex_world_runtime

    assert restored_runtime is not None
    assert restored_runtime.entity("hero").position.cell == LocalHexPosition(2, 0)
    assert len(restored_runtime.structure_placements("field")) == 1



def test_structure_layers_allow_floor_and_rug_to_share_a_cell_with_actor(tmp_path):
    _app, _bundle, runtime = make_application(tmp_path)
    anchor = axial_to_world_point(HexCoord(0, 0), runtime.HEX_SIZE)
    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "structure-floor", "wooden_floor_panel",
            ConstructionPosition("field", anchor), (HexCoord(0, 0),), "hero",
            "ground", False, False, True,
        ),
        HexWorldStructurePlacement(
            "structure-rug", "test_rug",
            ConstructionPosition("field", anchor), (HexCoord(0, 0),), "hero",
            "surface", False, True, False,
        ),
    ))

    snapshot = runtime.construction_snapshot("field")
    assert snapshot.occupied_layers[HexCoord(0, 0)] == frozenset({"ground", "surface"})
    assert runtime.entity("hero").position.cell == LocalHexPosition(0, 0)


def test_blocking_structure_prevents_actor_movement(tmp_path):
    _app, _bundle, runtime = make_application(tmp_path)
    runtime.remove_entity("guard")
    anchor = axial_to_world_point(HexCoord(2, 0), runtime.HEX_SIZE)
    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "structure-wall", "wooden_wall_panel",
            ConstructionPosition("field", anchor), (HexCoord(2, 0),), "hero",
            "structure", True, True, False,
        ),
    ))

    assert runtime.move_to("hero", LocalHexPosition(1, 0)).success
    result = runtime.move_to("hero", LocalHexPosition(2, 0))
    assert not result.success
    assert runtime.entity("hero").position.cell == LocalHexPosition(1, 0)


def test_game_application_save_load_preserves_structure_layer_and_collision_flags(tmp_path):
    app, _bundle, runtime = make_application(tmp_path)
    anchor = axial_to_world_point(HexCoord(2, 0), runtime.HEX_SIZE)
    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "structure-00000010", "test_rug",
            ConstructionPosition("field", anchor), (HexCoord(2, 0),), "hero",
            "surface", False, True, False,
        ),
    ))

    save_path = tmp_path / "structure-behavior-save.json"
    app.save(save_path)
    loaded = app.load(save_path)
    restored = loaded.hex_world_runtime.structure_placements()[0]

    assert restored.placement_layer == "surface"
    assert restored.blocks_movement is False
    assert restored.blocks_placement is True
    assert restored.supports_placement is False


def test_game_application_save_load_preserves_structure_npc_vision_policy(tmp_path):
    app, _bundle, runtime = make_application(tmp_path)
    anchor = axial_to_world_point(HexCoord(2, 0), runtime.HEX_SIZE)
    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "structure-00000010",
            "wooden_wall_panel",
            ConstructionPosition("field", anchor),
            (HexCoord(2, 0),),
            "hero",
            "structure",
            True,
            True,
            False,
            True,
        ),
    ))

    save_path = tmp_path / "wall-vision-save.json"
    app.save(save_path)
    loaded_bundle = app.load(save_path)

    restored = loaded_bundle.hex_world_runtime.structure_placements()[0]
    assert restored.blocks_movement is True
    assert restored.blocks_npc_vision is True
