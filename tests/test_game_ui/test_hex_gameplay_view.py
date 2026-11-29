from types import SimpleNamespace
import math
from unittest.mock import patch

import pytest
import pygame

from core.domain.movement import MovementConfig, MovementIntent
from core.domain.physics import Vector2
from application.hex_map_definition import parse_hex_map
from application.hex_world_runtime import HexMovableEntity
from core.domain.spatial import EntityPosition, LocalHexPosition, MovementProfile, WorldPoint, world_point_to_hex
from core.domain.spatial import HexDirection
from game_ui.input import InputState
from game_ui.world_rendering.hex_gameplay_view import HexGameplayView
from game_ui.game_window import GameWindow
from game_ui.screens.main_screen import MainScreen


class FakePhysicsSnapshot:
    map_id = "village"

    def cell_center(self, cell):
        return WorldPoint(cell.q * 55.42562584220407, cell.r * 48.0)

    def can_reach_cell(self, _source, _target, _body):
        return True


class RecordingActorBinding:
    def __init__(self):
        self.moves = []
        self.transitions = []
        self.toward = []
        self.continuous_directions = []
        self.continuous_toward = []
        self.physics_snapshot = FakePhysicsSnapshot()
        self.player_body = object()

    def move_toward(self, actor_id, goal):
        self.toward.append((actor_id, goal))
        return SimpleNamespace(
            success=True,
            position=EntityPosition("village", LocalHexPosition(1, 0)),
        )

    def move(self, actor_id, direction):
        self.moves.append((actor_id, direction))
        source = LocalHexPosition(0, 0)
        target = LocalHexPosition.from_hex_coord(source.to_hex_coord().neighbor(direction))
        return SimpleNamespace(
            success=True,
            position=EntityPosition("village", target),
        )

    def transition(self, actor_id, transition_id):
        self.transitions.append((actor_id, transition_id))
        return SimpleNamespace(success=True)


class FakeRuntime:
    def __init__(self, transitions=()):
        self.transitions = transitions
        self.path_queries = 0

    def entity(self, _actor_id):
        return SimpleNamespace(
            position=EntityPosition("village", LocalHexPosition(0, 0)),
            profile=MovementProfile(),
        )

    def continuous_position(self, _actor_id):
        return SimpleNamespace(point=WorldPoint(0.0, 0.0))

    def path_to(self, actor_id, goal, *, edge_validator=None):
        self.path_queries += 1
        source = self.entity(actor_id).position.cell
        if edge_validator is not None and not edge_validator(source, goal):
            return None
        return (source, goal)

    def map_definition(self, _map_id):
        return SimpleNamespace(
            transitions=self.transitions,
            has_cell=lambda _cell: True,
        )


class FakeService:
    def __init__(self):
        self.hex_world_runtime = FakeRuntime()
        self.hex_actor_binding = RecordingActorBinding()
        self.player_actor_id = "hero"
        self.continuous_directions = []
        self.continuous_toward = []

    def move_player_directions(self, directions, delta_seconds):
        self.continuous_directions.append((tuple(directions), delta_seconds))
        return SimpleNamespace(success=True)

    def move_player_toward(self, goal, delta_seconds):
        self.continuous_toward.append((goal, delta_seconds))
        return SimpleNamespace(success=True)

    def world_target_at_world_point(self, map_id, point):
        return None

    def transition_at_world_point(self, map_id, point):
        return None

    def npc_at_world_point(self, map_id, point):
        if not isinstance(point, WorldPoint):
            raise TypeError("point must be a WorldPoint")
        runtime = self.hex_world_runtime
        if runtime is None or not hasattr(runtime, "entities"):
            return None
        coord = world_point_to_hex(point, 32.0)
        cell = LocalHexPosition.from_hex_coord(coord)
        matches = sorted(
            entity.entity_id
            for entity in runtime.entities()
            if entity.kind == "npc"
            and entity.position.map_id == map_id
            and entity.position.cell == cell
        )
        return matches[0] if matches else None


def test_hex_gameplay_view_maps_six_keyboard_actions_to_axial_directions():
    service = FakeService()
    view = HexGameplayView(service)
    state = InputState(actions={
        "right", "left", "up", "down",
        "hex_north_west", "hex_south_west",
    })

    view.handle(state)

    assert view._manual_directions == (
        HexDirection.EAST, HexDirection.WEST, HexDirection.NORTH_EAST,
        HexDirection.SOUTH_EAST, HexDirection.NORTH_WEST, HexDirection.SOUTH_WEST,
    )
    assert service.hex_actor_binding.moves == []


def test_click_route_keeps_facing_synced_to_authoritative_motion():
    service = FakeService()
    view = HexGameplayView(service)
    view._move_goal = WorldPoint(100.0, 0.0)
    view._last_runtime_position = WorldPoint(0.0, 0.0)
    service.hex_world_runtime.continuous_position = lambda _actor_id: SimpleNamespace(
        point=WorldPoint(10.0, 0.0)
    )

    view._sync_continuous_visual()

    assert view._visual_position == (10.0, 0.0)
    assert view._visual_moving is True
    assert view._player_facing != "south"


def test_hex_gameplay_view_mouse_wheel_changes_only_presentation_zoom():
    service = FakeService()
    view = HexGameplayView(service)

    view.handle(InputState(mouse_wheel=2, mouse_pos=(100, 120)))

    assert view.zoom == pytest.approx(1.16)
    assert view.mouse_position == (100, 120)
    assert service.hex_actor_binding.moves == []


def test_hex_gameplay_view_zoom_is_clamped():
    service = FakeService()
    view = HexGameplayView(service)

    view.handle(InputState(mouse_wheel=100))
    assert view.zoom == view.MAX_ZOOM

    view.handle(InputState(mouse_wheel=-1000))
    assert view.zoom == view.MIN_ZOOM


def test_hex_gameplay_view_does_not_issue_moves_without_runtime():
    service = FakeService()
    service.hex_world_runtime = None
    view = HexGameplayView(service)

    view.handle(InputState(actions={"right"}))

    assert service.hex_actor_binding.moves == []

def test_hex_gameplay_view_renders_runtime_map_without_mutating_entity_position():
    map_definition = parse_hex_map({
        "schema_version": 2,
        "map_id": "village",
        "name": "Village",
        "geometry": {
            "type": "hex_axial",
            "orientation": "pointy_top",
            "coordinate_system": "axial",
        },
        "terrain_ids": ["grass"],
        "default_terrain": "grass",
        "valid_cells": [[0, 0], [1, 0], [0, 1]],
        "cell_overrides": [],
    })
    player = HexMovableEntity(
        "hero",
        "player",
        EntityPosition("village", LocalHexPosition(0, 0)),
        MovementProfile(),
    )
    container = SimpleNamespace(
        entity_id="village_chest_entity",
        kind="object",
        position=EntityPosition("village", LocalHexPosition(1, 0)),
        continuous_position=None,
    )

    class Runtime:
        def entity(self, _entity_id):
            return player

        def entities(self):
            return (player, container)

        def map_definition(self, _map_id):
            return map_definition

    service = FakeService()
    service.hex_world_runtime = Runtime()
    service.container_for_entity = lambda entity_id: (
        "village_chest" if entity_id == "village_chest_entity" else None
    )
    view = HexGameplayView(service)
    surface = pygame.Surface((800, 600))
    renderer = SimpleNamespace(
        pg=pygame,
        surface=surface,
        width=800,
        height=600,
        text=lambda *_args, **_kwargs: None,
    )
    # The click destination is a continuous world point, not an axial cell.
    view._move_goal = WorldPoint(24.0, 40.0)
    view._move_map_id = "village"

    assert view.render(renderer) is True
    assert player.position == EntityPosition(
        "village", LocalHexPosition(0, 0),
    )
    assert view.render_stats["player_body_triangles"] == 1192
    assert view.render_stats["player_body_cache"]["entries"] == 1
    assert view.render_stats["total_containers"] == 1
    assert view.render_stats["drawn_containers"] == 1

def test_hex_gameplay_view_renders_player_and_npc_with_shared_3d_humanoid_pipeline():
    map_definition = parse_hex_map({
        "schema_version": 2,
        "map_id": "village",
        "name": "Village",
        "geometry": {
            "type": "hex_axial",
            "orientation": "pointy_top",
            "coordinate_system": "axial",
        },
        "terrain_ids": ["grass"],
        "default_terrain": "grass",
        "valid_cells": [[0, 0], [1, 0], [0, 1]],
        "cell_overrides": [],
    })
    player = HexMovableEntity(
        "hero",
        "player",
        EntityPosition("village", LocalHexPosition(0, 0)),
        MovementProfile(),
    )
    npc = SimpleNamespace(
        entity_id="npc-1",
        kind="npc",
        position=EntityPosition("village", LocalHexPosition(1, 0)),
        continuous_position=SimpleNamespace(
            point=WorldPoint(55.42562584220407, 0.0),
        ),
    )
    offscreen_npc = SimpleNamespace(
        entity_id="npc-offscreen",
        kind="npc",
        position=EntityPosition("village", LocalHexPosition(0, 1)),
        continuous_position=SimpleNamespace(
            point=WorldPoint(100000.0, 100000.0),
        ),
    )

    class Runtime:
        def entity(self, _entity_id):
            return player

        def entities(self):
            return player, npc, offscreen_npc

        def continuous_position(self, entity_id):
            for actor in (npc, offscreen_npc):
                if entity_id == actor.entity_id:
                    return actor.continuous_position
            return None

        def map_definition(self, _map_id):
            return map_definition

    service = FakeService()
    service.hex_world_runtime = Runtime()
    view = HexGameplayView(service)
    view.update(1.0 / 60.0)
    surface = pygame.Surface((800, 600))
    renderer = SimpleNamespace(
        pg=pygame,
        surface=surface,
        width=800,
        height=600,
        text=lambda *_args, **_kwargs: None,
    )

    assert view.render(renderer) is True
    assert view.render_stats["drawn_actors"] == 2
    assert view.render_stats["culled_actors"] == 1
    assert view.render_stats["player_body_triangles"] > 0
    assert view.render_stats["npc_body_triangles"] > 0
    assert view.render_stats["npc_body_animators"] == 2


def test_hex_gameplay_view_click_selects_continuous_world_destination():
    service = FakeService()
    view = HexGameplayView(service)
    view._panel = pygame.Rect(24, 96, 752, 480)
    view.transform.configure(
        camera_x=0,
        camera_y=0,
        viewport_center=(400, 336),
        zoom=1,
    )

    view.handle(InputState(mouse_clicked=True, mouse_pos=view.transform.axial_to_screen(LocalHexPosition(1, 0).to_hex_coord())))

    assert view._move_goal == view.transform.screen_to_world_point(*view.mouse_position)
    assert isinstance(view._move_goal, WorldPoint)
    assert service.hex_actor_binding.toward == []


def test_hex_gameplay_view_requires_square_grid_runtime_for_click_route():
    service = FakeService()
    view = HexGameplayView(service)
    view._move_goal = WorldPoint(64.0, 0.0)
    view._move_map_id = "village"

    intent = view.click_move_intent()

    assert not intent.is_moving
    assert service.continuous_toward == []


def test_hex_gameplay_view_uses_authored_map_transition_at_exit_cell():
    transition = SimpleNamespace(
        active=True,
        exit_direction=HexDirection.EAST,
        source_cells=(LocalHexPosition(0, 0),),
        transition_id="village_to_forest",
    )
    service = FakeService()
    service.hex_world_runtime = FakeRuntime((transition,))
    view = HexGameplayView(service)

    view.handle(InputState(actions={"right"}))

    assert service.hex_actor_binding.transitions == [
        ("hero", "village_to_forest"),
    ]
    assert service.hex_actor_binding.moves == []


def test_hex_gameplay_view_ignores_inactive_map_transitions():
    transition = SimpleNamespace(
        active=False,
        exit_direction=HexDirection.EAST,
        source_cells=(LocalHexPosition(0, 0),),
        transition_id="inactive_exit",
    )
    service = FakeService()
    service.hex_world_runtime = FakeRuntime((transition,))
    view = HexGameplayView(service)

    view.handle(InputState(actions={"right"}))

    assert service.hex_actor_binding.transitions == []
    assert view._manual_directions == (HexDirection.EAST,)
    assert service.hex_actor_binding.moves == []




def _interaction_service():
    player = HexMovableEntity(
        "hero",
        "player",
        EntityPosition("village", LocalHexPosition(0, 0)),
        MovementProfile(),
    )
    npc = HexMovableEntity(
        "guard_eren",
        "npc",
        EntityPosition("village", LocalHexPosition(1, 0)),
        MovementProfile(),
    )

    class Runtime:
        def entity(self, entity_id):
            return {"hero": player, "guard_eren": npc}[entity_id]

        def entities(self):
            return (player, npc)

        def map_definition(self, _map_id):
            return SimpleNamespace(
                transitions=(),
                has_cell=lambda _cell: True,
            )

    service = FakeService()
    service.hex_world_runtime = Runtime()
    return service


def _configure_interaction_view(view):
    view._panel = pygame.Rect(24, 96, 752, 480)
    view.transform.configure(
        camera_x=0,
        camera_y=0,
        viewport_center=(400, 336),
        zoom=1,
    )


def test_left_clicking_npc_selects_it_and_requests_dialogue():
    service = _interaction_service()
    view = HexGameplayView(service)
    _configure_interaction_view(view)

    result = view.handle(InputState(mouse_clicked=True, mouse_pos=view.transform.axial_to_screen(LocalHexPosition(1, 0).to_hex_coord())))

    assert result == "dialogue"
    assert view.selected_npc_id == "guard_eren"
    assert view._move_goal is None


def test_right_clicking_npc_opens_empty_context_menu_without_actions():
    service = _interaction_service()
    view = HexGameplayView(service)
    _configure_interaction_view(view)

    view.handle(InputState(mouse_right_clicked=True, mouse_pos=view.transform.axial_to_screen(LocalHexPosition(1, 0).to_hex_coord())))

    assert view.context_menu_npc_id == "guard_eren"
    assert view.context_menu_position == view.transform.axial_to_screen(LocalHexPosition(1, 0).to_hex_coord())
    assert service.hex_actor_binding.moves == []
    assert service.hex_actor_binding.toward == []


def test_right_clicking_empty_cell_closes_npc_context_menu():
    service = _interaction_service()
    view = HexGameplayView(service)
    _configure_interaction_view(view)
    view.context_menu_npc_id = "guard_eren"
    view.context_menu_position = view.transform.axial_to_screen(LocalHexPosition(1, 0).to_hex_coord())

    view.handle(InputState(mouse_right_clicked=True, mouse_pos=view.transform.axial_to_screen(LocalHexPosition(2, 0).to_hex_coord())))

    assert view.context_menu_npc_id is None
    assert view.context_menu_position is None



def test_main_screen_forwards_selected_npc_to_dialogue_navigation():
    service = FakeService()
    screen = MainScreen(service)
    screen._hex_view = SimpleNamespace(
        selected_npc_id="guard_eren",
        handle=lambda _state: "dialogue",
    )

    assert screen.handle(InputState()) == "dialogue"
    assert screen.selected_npc_id == "guard_eren"


def test_player_click_to_move_stores_world_target_for_square_grid_routing():
    service = FakeService()
    view = HexGameplayView(service)
    view._panel = pygame.Rect(24, 96, 752, 480)
    view.transform.configure(
        camera_x=0, camera_y=0, viewport_center=(400, 336), zoom=1,
    )
    goal = LocalHexPosition(1, 0)
    view.handle(InputState(mouse_clicked=True, mouse_pos=view.transform.axial_to_screen(goal.to_hex_coord())))

    assert view._move_goal == view.transform.screen_to_world_point(
        *view.transform.axial_to_screen(goal.to_hex_coord())
    )
    assert isinstance(view._move_goal, WorldPoint)


def test_player_keyboard_input_uses_fixed_step_continuous_physics():
    service = FakeService()
    view = HexGameplayView(service)
    view.handle(InputState(actions={"right"}))

    view.update(HexGameplayView.PHYSICS_STEP_SECONDS)

    assert service.continuous_directions == [
        ((HexDirection.EAST,), HexGameplayView.PHYSICS_STEP_SECONDS),
    ]



def test_npc_visual_update_reuses_runtime_entity_position_snapshot():
    from application.hex_world_runtime import HexWorldRuntime
    from application.npc_simulation_metrics import NPCSimulationMetrics

    map_definition = parse_hex_map({
        "schema_version": 2,
        "map_id": "village",
        "name": "Village",
        "geometry": {
            "type": "hex_axial",
            "orientation": "pointy_top",
            "coordinate_system": "axial",
        },
        "terrain_ids": ["grass"],
        "default_terrain": "grass",
        "valid_cells": [[0, 0], [1, 0]],
        "cell_overrides": [],
        "transitions": [],
    })
    metrics = NPCSimulationMetrics()
    runtime = HexWorldRuntime({"village": map_definition}, metrics=metrics)
    runtime.register_entity(
        "hero", "player",
        EntityPosition("village", LocalHexPosition(0, 0)),
        MovementProfile(),
    )
    runtime.register_entity(
        "guard", "npc",
        EntityPosition("village", LocalHexPosition(1, 0)),
        MovementProfile(),
    )
    service = FakeService()
    service.hex_world_runtime = runtime
    view = HexGameplayView(service)
    metrics.reset()

    view._advance_npc_visuals(1.0 / 60.0)

    assert metrics.snapshot()["counts"]["runtime_entity_validation_queries"] == 2


def test_manual_keyboard_action_cancels_click_goal_and_ignores_same_frame_click():
    service = FakeService()
    view = HexGameplayView(service)
    _configure_interaction_view(view)
    view._move_goal = WorldPoint(100.0, 0.0)
    view._move_map_id = "village"
    clicked_cell = LocalHexPosition(1, 0)

    view.handle(InputState(
        actions={"right"},
        mouse_clicked=True,
        mouse_pos=view.transform.axial_to_screen(clicked_cell.to_hex_coord()),
    ))

    assert view._move_goal is None
    assert view._move_map_id is None


def test_click_move_route_is_cached_across_repeated_fixed_step_intents():
    service = FakeService()
    view = HexGameplayView(service)
    class RouteStub:
        active = True

        def __init__(self):
            self.goals = []

        def intent(self, _runtime, _actor_id, goal, _snapshot, _body):
            self.goals.append(goal)
            return MovementIntent(Vector2(1.0, 0.0))

        def consume_movement_target(self):
            return None

        def cancel(self, _reason="cancelled"):
            self.active = False

    view._click_move_route = RouteStub()
    view._move_goal = WorldPoint(64.0, 0.0)
    view._move_map_id = "village"

    first = view.click_move_intent()
    second = view.click_move_intent()

    assert first.is_moving and second.is_moving
    assert view._click_move_route.goals == [WorldPoint(64.0, 0.0)] * 2


def test_multiple_fixed_steps_in_one_frame_reuse_one_click_path():
    service = FakeService()
    service.npc_physics_bodies = {}
    view = HexGameplayView(service)
    view._move_goal = WorldPoint(64.0, 0.0)
    view._move_map_id = "village"
    calls = []

    class RouteStub:
        active = True

        def __init__(self):
            self.intent_calls = 0

        def intent(self, *_args, **_kwargs):
            self.intent_calls += 1
            return MovementIntent(Vector2(1.0, 0.0))

        def consume_movement_target(self):
            return None

        def cancel(self, _reason="cancelled"):
            self.active = False

    route_stub = RouteStub()
    view._click_move_route = route_stub

    class Clock:
        step_seconds = 1.0 / 60.0

        def advance(self, _elapsed, *, active):
            return 4 if active else 0

    class Controller:
        def __init__(self, *_args, **_kwargs):
            pass

        def step(self, actor_id, intent, delta_seconds, *, target=None):
            calls.append((actor_id, intent, delta_seconds))

    window = SimpleNamespace(
        service=service,
        _movement_configs={"hero": MovementConfig(max_speed=100.0)},
        movement_input=SimpleNamespace(focused=True),
        _movement_clock=Clock(),
        screens={"main": view},
        gameplay_screen="main",
    )

    with patch("game_ui.game_window.ContinuousPlayerMovementController", Controller):
        GameWindow._advance_continuous_player_movement(
            window,
            1.0 / 60.0,
            MovementIntent(),
            active=True,
            click_to_move=True,
        )

    assert len(calls) == 4
    assert route_stub.intent_calls == 4



def test_npc_visual_tracks_runtime_continuous_position_and_selects_run():
    from types import SimpleNamespace

    entity = SimpleNamespace(
        kind="npc",
        entity_id="npc-runner",
        continuous_position=SimpleNamespace(
            point=SimpleNamespace(x=0.0, y=0.0)
        ),
    )

    class Runtime:
        def entities(self):
            return (entity,)

        def continuous_position(self, _entity_id):
            return entity.continuous_position

    service = FakeService()
    service.hex_world_runtime = Runtime()
    view = HexGameplayView(service)
    view.elapsed_seconds = 0.1

    view._advance_npc_visuals(0.1)
    view._advance_npc_body_animations()
    entity.continuous_position = SimpleNamespace(
        point=SimpleNamespace(x=10.0, y=0.0)
    )
    view._advance_npc_visuals(0.1)
    visual = view._npc_visual_states["npc-runner"]

    assert visual["current"] == (10.0, 0.0)
    assert visual["moving"] is True
    assert visual["speed"] == 100.0

    view._advance_npc_body_animations()
    assert view._npc_body_animators["npc-runner"].state == "run"


def test_npcs_use_the_shared_world_aware_humanoid_animator():
    view = HexGameplayView(FakeService())
    view._npc_visual_states["npc-1"] = {
        "current": (10.0, 20.0),
        "moving": False,
        "direction": "south",
    }

    view._advance_npc_body_animations()
    animator = view._npc_body_animators["npc-1"]
    assert animator.state == "idle"
    assert animator.pose

    initial_phase = animator.phase
    view.elapsed_seconds = 0.1
    view._npc_visual_states["npc-1"]["current"] = (14.0, 20.0)
    view._npc_visual_states["npc-1"]["moving"] = True
    view._advance_npc_body_animations()

    assert animator.state == "walk"
    assert animator.phase != initial_phase
    assert "pelvis" in animator.translations


def test_player_body_gait_advances_only_by_measured_visual_travel():
    service = FakeService()

    class MovingRuntime(FakeRuntime):
        point = WorldPoint(0.0, 0.0)

        def continuous_position(self, _actor_id):
            return SimpleNamespace(point=self.point)

        def entities(self):
            return ()

    runtime = MovingRuntime()
    service.hex_world_runtime = runtime
    view = HexGameplayView(service)

    view.update(1.0 / 60.0)
    assert view._humanoid_body_animator.phase == 0.0

    runtime.point = WorldPoint(14.0, 0.0)
    view.update(1.0 / 60.0)
    phase_after_motion = view._humanoid_body_animator.phase
    assert phase_after_motion == pytest.approx(
        math.tau * 14.0 / view._humanoid_body_animator.WALK_CYCLE_DISTANCE
    )
    assert view._player_body_travel_distance == pytest.approx(14.0)

    view.update(1.0 / 60.0)
    assert view._humanoid_body_animator.phase == phase_after_motion
    assert view._player_body_travel_distance == 0.0


def test_player_body_gait_tracks_click_move_runtime_even_when_visual_goal_is_active():
    service = FakeService()

    class MovingRuntime(FakeRuntime):
        point = WorldPoint(0.0, 0.0)

        def continuous_position(self, _actor_id):
            return SimpleNamespace(point=self.point)

        def entities(self):
            return ()

    runtime = MovingRuntime()
    service.hex_world_runtime = runtime
    view = HexGameplayView(service)
    view._move_goal = WorldPoint(55.0, 0.0)
    view._move_map_id = "village"

    view.update(1.0 / 60.0)
    runtime.point = WorldPoint(20.0, 0.0)
    view.update(1.0 / 60.0)

    assert view._player_body_travel_distance == pytest.approx(20.0)
    assert view._humanoid_body_animator.state == "walk"
    assert view._humanoid_body_animator.phase == pytest.approx(
        math.tau * 20.0 / view._humanoid_body_animator.WALK_CYCLE_DISTANCE
    )


def test_humanoid_body_yaw_uses_inverse_world_projection():
    view = HexGameplayView(FakeService())
    for facing in view._humanoid_body_animator.DIRECTIONS:
        yaw = view._humanoid_body_yaw(facing)
        assert 0.0 <= yaw < math.tau


def test_player_actor_uses_foreground_render_layer():
    from types import SimpleNamespace

    assert HexGameplayView._actor_render_layer(
        SimpleNamespace(kind="player")
    ) > HexGameplayView._actor_render_layer(
        SimpleNamespace(kind="npc")
    )


def test_gameplay_view_draws_placed_wall_before_persistent_player():
    from application.hex_world_runtime import (
        HexWorldRuntime,
        HexWorldStructurePlacement,
    )
    from core.domain.spatial import (
        ConstructionPosition,
        axial_to_world_point,
        HexCoord,
    )

    map_definition = parse_hex_map({
        "schema_version": 2,
        "map_id": "village",
        "name": "Village",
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
    runtime = HexWorldRuntime({"village": map_definition})
    runtime.register_entity(
        "hero",
        "player",
        EntityPosition("village", LocalHexPosition(0, 0)),
        MovementProfile(),
    )
    runtime.restore_structure_placements((
        HexWorldStructurePlacement(
            "wall-1",
            "wooden_wall_panel",
            ConstructionPosition(
                "village",
                axial_to_world_point(HexCoord(1, 0), runtime.HEX_SIZE),
            ),
            (HexCoord(1, 0),),
            "hero",
            "structure",
            True,
            True,
            False,
            True,
        ),
    ))
    service = FakeService()
    service.hex_world_runtime = runtime
    service._content_package_path = None
    view = HexGameplayView(service)
    definition = SimpleNamespace(
        geometry=SimpleNamespace(width=2.0, depth=0.2, height=2.0),
    )
    view._structure_catalog = SimpleNamespace(
        part=lambda part_id: definition if part_id == "wooden_wall_panel" else None,
    )
    view._structure_catalog_loaded = True
    draw_order = []
    view._structure_renderer.draw = lambda *_args: draw_order.append("wall") or True
    view._humanoid_body_renderer.draw = (
        lambda *_args, **_kwargs: draw_order.append("player") or 0
    )
    renderer = SimpleNamespace(
        pg=pygame,
        surface=pygame.Surface((800, 600)),
        width=800,
        height=600,
        text=lambda *_args, **_kwargs: None,
    )

    assert view.render(renderer) is True

    assert draw_order == ["wall", "player"]
    assert view.render_stats["visible_structures"] == 1
    assert view.render_stats["drawn_structures"] == 1
