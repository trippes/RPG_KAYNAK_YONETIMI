"""Main Pygame presentation adapter for the authoritative HexWorldRuntime."""

from __future__ import annotations

import math
from time import perf_counter_ns

from core.domain.movement import MovementIntent
from application.square_grid_cache import SquareGridChunkCache
from application.square_grid_click_move_route import SquareGridClickMoveRouteController
from core.domain.spatial import HexDirection, LocalHexPosition, WorldPoint, world_point_to_hex
from game_ui.click_move_diagnostics import record_click_move_event
from game_ui.world_transform import WorldTransform

from .camera import HexCamera
from .character_renderer import HexCharacterRenderer
from .depth_sorter import DepthSorter
from .terrain_renderer import HexTerrainRenderer
from .scene_object_pipeline import SceneObjectPipeline
from .structure_renderer import StructureRenderer
from .character_sprite_factory import ProceduralCharacterSpriteFactory
from .humanoid_body_3d import DEFAULT_HUMANOID_BODY
from .humanoid_body_animation_3d import HumanoidBodyAnimator3D
from .humanoid_body_renderer_3d import HumanoidBodyRenderer3D
from .humanoid_rig_3d import DEFAULT_HUMANOID_RIG, project_point_orthographic


class HexGameplayView:
    """Render and control one map without owning gameplay position or identity."""

    HEX_SIZE = 32.0
    MIN_ZOOM = 0.55
    MAX_ZOOM = 1.8
    ZOOM_STEP = 0.08
    MOVE_ANIMATION_SECONDS = 0.18
    # Temporary integration default; final grid resolution remains undecided.
    SQUARE_GRID_CELL_SIZE = 16.0
    PHYSICS_STEP_SECONDS = 1.0 / 60.0
    NPC_RUN_SPEED_THRESHOLD = 95.0
    NPC_BODY_PALETTE = {
        "skin": (178, 132, 96),
        "tunic": (105, 83, 59),
        "trousers": (59, 70, 76),
        "boots": (57, 43, 34),
    }

    DIRECTIONS = (
        ("right", HexDirection.EAST),
        ("left", HexDirection.WEST),
        ("up", HexDirection.NORTH_EAST),
        ("down", HexDirection.SOUTH_EAST),
        # Retained as internal action compatibility only. InputMapper no
        # longer binds Z/X to these actions, so they are not keyboard controls.
        ("hex_north_west", HexDirection.NORTH_WEST),
        ("hex_south_west", HexDirection.SOUTH_WEST),
    )

    def __init__(self, service) -> None:
        self.service = service
        self.camera = HexCamera()
        self.transform = WorldTransform(hex_size=self.HEX_SIZE)
        self.terrain = HexTerrainRenderer()
        self.characters = HexCharacterRenderer()
        self._scene_pipeline = None
        self._structure_renderer = StructureRenderer()
        self._structure_catalog = None
        self._structure_catalog_loaded = False
        self._character_sprite_factory = None
        self._player_animator = None
        self._humanoid_body_renderer = HumanoidBodyRenderer3D()
        self._humanoid_body_animator = HumanoidBodyAnimator3D()
        self._player_body_travel_distance = 0.0
        self._player_body_triangle_count = 0
        self._last_body_runtime_position = None
        self._last_body_runtime_map_id = None
        self._npc_animators = {}
        self._npc_visual_states = {}
        self._npc_body_animators = {}
        self._npc_body_last_positions = {}
        self._npc_body_triangle_count = 0
        self._player_facing = "south"
        self._character_sprite_cache = {}
        self._last_render_stats = {}
        self._path_query_count = 0
        self._path_query_ms = 0.0
        self._last_update_ms = 0.0
        self._last_npc_update_ms = 0.0
        self.zoom = 1.0
        self.elapsed_seconds = 0.0
        self.mouse_position = None
        self._camera_map_id = None
        self._panel = None
        self._move_goal = None
        self._move_map_id = None
        self._square_grid_cache = SquareGridChunkCache()
        self._click_move_route = SquareGridClickMoveRouteController(
            self._square_grid_cache,
            cell_size=getattr(
                service, "square_grid_cell_size", self.SQUARE_GRID_CELL_SIZE,
            ),
        )
        self._physics_accumulator = 0.0
        self._manual_directions = ()
        self._floor_placement_active = False
        self._floor_placement_position = None
        self._floor_placement_result = None
        self._structure_placement_active = False
        self._structure_placement_part_id = None
        self._structure_placement_position = None
        self._structure_placement_result = None
        self.placement_message = ""
        self._visual_map_id = None
        self._visual_cell = None
        self._visual_position = None
        self._visual_start = None
        self._visual_target = None
        self._visual_elapsed = 0.0
        self._visual_moving = False
        self._continuous_motion_active = False
        self._runtime_motion_elapsed = 0.0
        self._last_runtime_position = None
        self.context_menu_npc_id = None
        self.context_menu_position = None
        self.context_menu_is_companion = False
        self.context_menu_target_id = None
        self.context_menu_target_kind = None
        self.selected_interaction_target_id = None
        self.selected_npc_id = None
        self.selected_scene_object_id = None
        self.debug_overlay_enabled = False

    @property
    def render_stats(self):
        """Return the latest deterministic renderer counters."""
        return dict(self._last_render_stats)

    def _draw_container(self, renderer, foot):
        """Draw a compact isometric wooden chest at its world-depth position."""
        pg = renderer.pg
        surface = renderer.surface
        cx, cy = round(foot[0]), round(foot[1])
        scale = self.zoom
        half_width = max(9, round(20 * scale))
        half_depth = max(5, round(10 * scale))
        body_height = max(7, round(12 * scale))
        lid_height = max(6, round(10 * scale))

        left = (cx - half_width, cy - body_height - half_depth)
        front = (cx, cy - body_height)
        right = (cx + half_width, cy - body_height - half_depth)

        pg.draw.ellipse(
            surface,
            (28, 31, 25),
            pg.Rect(
                cx - half_width - 3,
                cy - 4,
                2 * half_width + 6,
                max(5, round(9 * scale)),
            ),
        )
        # Lower chest body: two visible faces and their dark outlines.
        left_bottom = (cx - half_width, cy - 2)
        front_bottom = (cx, cy + half_depth - 2)
        right_bottom = (cx + half_width, cy - 2)
        pg.draw.polygon(
            surface, (91, 53, 29),
            (left, front, front_bottom, left_bottom),
        )
        pg.draw.polygon(
            surface, (119, 72, 35),
            (front, right, right_bottom, front_bottom),
        )
        pg.draw.polygon(
            surface, (43, 29, 22),
            (left, front, front_bottom, left_bottom), 2,
        )
        pg.draw.polygon(
            surface, (43, 29, 22),
            (front, right, right_bottom, front_bottom), 2,
        )

        # Closed domed lid, rendered as a separate isometric volume.
        lid_front = (cx, cy - body_height - 2)
        lid_left = (cx - half_width, cy - body_height - half_depth - 2)
        lid_right = (cx + half_width, cy - body_height - half_depth - 2)
        lid_back = (cx, cy - body_height - 2 * half_depth - lid_height)
        pg.draw.polygon(
            surface, (151, 94, 45),
            (lid_left, lid_front, lid_back, lid_right),
        )
        pg.draw.polygon(
            surface, (190, 129, 65),
            (lid_left, lid_front, lid_back, lid_right), 2,
        )
        pg.draw.line(
            surface, (91, 55, 30), lid_left, lid_front, max(1, round(2 * scale)),
        )
        pg.draw.line(
            surface, (91, 55, 30), lid_front, lid_right, max(1, round(2 * scale)),
        )

        # Iron reinforcing straps and a central brass latch make it read as a chest.
        strap_width = max(1, round(3 * scale))
        pg.draw.line(
            surface, (67, 70, 68),
            (cx - round(half_width * 0.58), cy - body_height - half_depth // 2),
            (cx - round(half_width * 0.58), cy - 4),
            strap_width,
        )
        pg.draw.line(
            surface, (67, 70, 68),
            (cx + round(half_width * 0.58), cy - body_height - half_depth // 2),
            (cx + round(half_width * 0.58), cy - 4),
            strap_width,
        )
        latch = pg.Rect(
            cx - max(2, round(3 * scale)),
            cy - max(7, round(8 * scale)),
            max(4, round(6 * scale)),
            max(6, round(8 * scale)),
        )
        pg.draw.rect(surface, (190, 151, 73), latch, border_radius=2)
        pg.draw.rect(surface, (72, 51, 31), latch, 1, border_radius=2)

    def _npc_at_screen_position(self, runtime, position, map_id):
        if position is None or self._panel is None or not self._panel.collidepoint(position):
            return None
        world_point = self.transform.screen_to_world_point(*position)
        return self.service.npc_at_world_point(map_id, world_point)

    def _cell_world_position(self, cell):
        return self.transform.axial_to_world(cell.to_hex_coord())

    def _ensure_visual_position(self, map_id, cell, continuous_position=None):
        position = (
            (continuous_position.x, continuous_position.y)
            if continuous_position is not None
            else self._cell_world_position(cell)
        )
        if self._visual_map_id != map_id or (
            self._visual_cell != cell and not self._visual_moving
        ):
            self._visual_map_id = map_id
            self._visual_cell = cell
            self._visual_position = position
            self._visual_start = position
            self._visual_target = position
            self._visual_elapsed = 0.0
            self._visual_moving = False
        elif self._visual_position is None:
            self._visual_map_id = map_id
            self._visual_cell = cell
            self._visual_position = position
            self._visual_start = position
            self._visual_target = position
        elif not self._visual_moving and continuous_position is not None:
            self._visual_cell = cell
            self._visual_position = position
            self._visual_start = position
            self._visual_target = position

    def _begin_visual_move(self, map_id, source_cell, target_cell):
        if source_cell == target_cell:
            return
        if self._visual_map_id != map_id:
            self._ensure_visual_position(map_id, source_cell)
        if self._visual_position is None:
            self._visual_position = self._cell_world_position(source_cell)
        target = self._cell_world_position(target_cell)
        self._visual_start = self._visual_position
        self._visual_target = target
        self._continuous_motion_active = False
        self._set_player_facing_from_world_delta(
            target[0] - self._visual_position[0],
            target[1] - self._visual_position[1],
        )
        self._visual_elapsed = 0.0
        self._visual_cell = target_cell
        self._visual_map_id = map_id
        self._visual_moving = self._visual_start != target

    def _advance_visual_position(self, elapsed_seconds):
        if not self._visual_moving or self._continuous_motion_active:
            return
        self._visual_elapsed = min(
            self.MOVE_ANIMATION_SECONDS,
            self._visual_elapsed + max(0.0, elapsed_seconds),
        )
        progress = min(1.0, self._visual_elapsed / self.MOVE_ANIMATION_SECONDS)
        start_x, start_y = self._visual_start
        target_x, target_y = self._visual_target
        self._visual_position = (
            start_x + (target_x - start_x) * progress,
            start_y + (target_y - start_y) * progress,
        )
        if progress >= 1.0:
            self._visual_position = self._visual_target
            self._visual_moving = False

    def _record_move_result(self, map_id, source_cell, result):
        if result is not None and result.success:
            self._begin_visual_move(map_id, source_cell, result.position.cell)

    def _advance_npc_visuals(self, delta_seconds):
        """Follow the runtime's continuous NPC positions without a second easing layer."""
        runtime = getattr(self.service, "hex_world_runtime", None)
        entities_method = getattr(runtime, "entities", None)
        if not callable(entities_method):
            return
        active_ids = set()
        safe_delta = max(0.0, float(delta_seconds))
        for entity in entities_method():
            if entity.kind != "npc":
                continue
            active_ids.add(entity.entity_id)
            continuous = entity.continuous_position
            if continuous is None:
                try:
                    continuous = runtime.continuous_position(entity.entity_id)
                except (AttributeError, KeyError):
                    continue
            if continuous is None:
                continue
            target = (continuous.point.x, continuous.point.y)
            state = self._npc_visual_states.get(entity.entity_id)
            if state is None:
                state = {
                    "start": target,
                    "target": target,
                    "current": target,
                    "elapsed": 0.18,
                    "moving": False,
                    "speed": 0.0,
                    "direction": "south",
                }
                self._npc_visual_states[entity.entity_id] = state
                continue

            current = state["current"]
            dx = target[0] - current[0]
            dy = target[1] - current[1]
            traveled = math.hypot(dx, dy)
            state["start"] = target
            state["target"] = target
            state["current"] = target
            state["elapsed"] = 0.18
            state["moving"] = traveled > 1e-6
            state["speed"] = traveled / safe_delta if safe_delta > 1e-6 else 0.0
            if traveled > 1e-6:
                state["direction"] = self._direction_from_world_delta(dx, dy)

        for stale_id in set(self._npc_visual_states) - active_ids:
            self._npc_visual_states.pop(stale_id, None)

    def _advance_npc_body_animations(self):
        """Drive NPCs through the same world-aware humanoid locomotion core."""
        active_ids = set()
        for npc_id, visual in self._npc_visual_states.items():
            active_ids.add(npc_id)
            position = tuple(visual["current"])
            previous = self._npc_body_last_positions.get(npc_id, position)
            traveled_distance = math.dist(previous, position)
            self._npc_body_last_positions[npc_id] = position

            animator = self._npc_body_animators.get(npc_id)
            if animator is None:
                animator = HumanoidBodyAnimator3D(
                    direction=visual["direction"], state="idle",
                )
                stable_phase = sum(ord(character) for character in str(npc_id))
                animator.phase = (
                    stable_phase % animator.PHASE_STEPS
                ) * math.tau / animator.PHASE_STEPS
                self._npc_body_animators[npc_id] = animator

            state = (
                "idle" if not visual["moving"] or traveled_distance <= 1e-6
                else "run" if visual.get("speed", 0.0) >= self.NPC_RUN_SPEED_THRESHOLD
                else "walk"
            )
            direction = visual["direction"]
            animator.select(direction=direction, state=state)
            animator.advance(
                traveled_distance,
                self.elapsed_seconds,
                world_position=position,
                yaw=self._humanoid_body_yaw(direction),
                world_scale=54.0 * self.zoom,
            )

        for stale_id in set(self._npc_body_animators) - active_ids:
            self._npc_body_animators.pop(stale_id, None)
            self._npc_body_last_positions.pop(stale_id, None)

    def update(self, elapsed_seconds: float = 0.0) -> None:
        update_started = perf_counter_ns()
        npc_started = perf_counter_ns()
        self.elapsed_seconds = max(0.0, float(elapsed_seconds))
        previous_visual_position = self._visual_position
        previous_visual_map_id = self._visual_map_id
        self._sync_continuous_visual()
        self._advance_visual_position(self.elapsed_seconds)
        self._advance_npc_visuals(self.elapsed_seconds)
        self._advance_npc_body_animations()
        self._last_npc_update_ms = (perf_counter_ns() - npc_started) / 1_000_000.0

        # Measure the same presentation position used to draw the player. This
        # covers both continuous keyboard motion and click-route interpolation,
        # without writing to the authoritative runtime position.
        traveled_distance = self._measure_player_travel_distance(
            previous_visual_position, previous_visual_map_id,
        )
        self._player_body_travel_distance = traveled_distance
        self._humanoid_body_animator.select(
            direction=self._player_facing,
            state=self._player_animation_state(traveled_distance > 1e-6),
        )
        body_yaw = self._humanoid_body_yaw(self._player_facing)
        self._humanoid_body_animator.advance(
            traveled_distance,
            self.elapsed_seconds,
            world_position=self._visual_position,
            yaw=body_yaw,
            world_scale=54.0 * self.zoom,
        )

        if self._player_animator is not None:
            state = self._player_animation_state(self._visual_moving)
            self._player_animator.select(
                direction=self._player_facing, state=state,
            )
            self._player_animator.update(self.elapsed_seconds)
        for npc_id, animator in self._npc_animators.items():
            visual = self._npc_visual_states.get(npc_id)
            animator.select(
                direction=visual["direction"] if visual else animator.direction,
                state="walk" if visual and visual["moving"] else "idle",
            )
            animator.update(self.elapsed_seconds)
        self._advance_player_physics()
        self._last_update_ms = (perf_counter_ns() - update_started) / 1_000_000.0

    @property
    def has_click_move_goal(self) -> bool:
        return self._move_goal is not None

    def click_move_intent(self) -> MovementIntent:
        """Return the cached route's next waypoint intent for the shared controller."""
        if self._move_goal is None:
            return MovementIntent()
        runtime = self.service.hex_world_runtime
        if runtime is None:
            self._clear_move_goal("runtime_unavailable")
            return MovementIntent()
        try:
            binding = self.service.hex_actor_binding
            snapshot = binding.physics_snapshot
            body = binding.player_body
        except (KeyError, RuntimeError, ValueError):
            self._clear_move_goal("physics_unavailable")
            return MovementIntent()
        if (
            snapshot is None
            or body is None
            or snapshot.map_id != self._move_map_id
        ):
            self._clear_move_goal("map_or_physics_changed")
            return MovementIntent()

        intent = self._click_move_route.intent(
            runtime,
            self.service.player_actor_id,
            self._move_goal,
            snapshot,
            body,
        )
        record_click_move_event(
            "view.route_result",
            goal=self._move_goal,
            intent=intent,
            route_active=getattr(self._click_move_route, "active", None),
            route_status=getattr(self._click_move_route, "status", None),
            movement_target=getattr(
                self._click_move_route, "movement_target", None,
            ),
        )
        if not self._click_move_route.active:
            self._move_goal = None
            self._move_map_id = None
        return intent

    def click_move_target(self):
        """Expose the route's current physical waypoint to the movement domain."""
        return self._click_move_route.consume_movement_target()

    def _advance_player_physics(self) -> None:
        """Fallback fixed-step input for views hosted without the native loop."""
        if not self._manual_directions:
            self._physics_accumulator = 0.0
            return
        self._physics_accumulator += min(self.elapsed_seconds, 0.25)
        steps = 0
        while self._physics_accumulator >= self.PHYSICS_STEP_SECONDS and steps < 8:
            self.service.move_player_directions(
                self._manual_directions, self.PHYSICS_STEP_SECONDS,
            )
            self._physics_accumulator -= self.PHYSICS_STEP_SECONDS
            steps += 1

    def _measure_player_travel_distance(
        self, previous_visual_position, previous_visual_map_id
    ):
        """Measure authoritative actor travel, with visual interpolation as fallback."""
        runtime = getattr(self.service, "hex_world_runtime", None)
        if runtime is not None:
            try:
                entity = runtime.entity(self.service.player_actor_id)
                continuous = runtime.continuous_position(
                    self.service.player_actor_id,
                )
            except (AttributeError, KeyError, RuntimeError):
                continuous = None
                entity = None
            if continuous is not None and entity is not None:
                current = (continuous.point.x, continuous.point.y)
                map_id = entity.position.map_id
                distance = 0.0
                if (
                    self._last_body_runtime_position is not None
                    and self._last_body_runtime_map_id == map_id
                ):
                    distance = math.dist(
                        self._last_body_runtime_position, current,
                    )
                self._last_body_runtime_position = current
                self._last_body_runtime_map_id = map_id
                return distance

        self._last_body_runtime_position = None
        self._last_body_runtime_map_id = None
        if (
            previous_visual_position is not None
            and self._visual_position is not None
            and previous_visual_map_id == self._visual_map_id
        ):
            return math.dist(previous_visual_position, self._visual_position)
        return 0.0

    def _sync_continuous_visual(self):
        """Track fixed-step keyboard motion for facing and walk animation."""
        if self._visual_moving and self._visual_target != self._visual_start:
            return
        runtime = getattr(self.service, "hex_world_runtime", None)
        if runtime is None:
            return
        try:
            entity = runtime.entity(self.service.player_actor_id)
            continuous = runtime.continuous_position(self.service.player_actor_id)
        except KeyError:
            return
        if continuous is None:
            return
        current = continuous.point
        if self._last_runtime_position is not None:
            dx = current.x - self._last_runtime_position.x
            dy = current.y - self._last_runtime_position.y
            if abs(dx) + abs(dy) > 1e-7:
                self._set_player_facing_from_world_delta(dx, dy)
                self._visual_moving = True
                self._continuous_motion_active = True
                self._runtime_motion_elapsed = 0.0
            elif self._continuous_motion_active:
                self._runtime_motion_elapsed += self.elapsed_seconds
                if self._runtime_motion_elapsed >= 0.10:
                    self._visual_moving = False
                    self._continuous_motion_active = False
        self._last_runtime_position = current
        self._visual_map_id = entity.position.map_id
        self._visual_cell = entity.position.cell
        self._visual_position = (current.x, current.y)
        self._visual_start = self._visual_position
        self._visual_target = self._visual_position

    def _clear_move_goal(self, reason: str = "cancelled") -> None:
        self._click_move_route.cancel(reason)
        self._move_goal = None
        self._move_map_id = None

    def _set_move_goal(self, goal: WorldPoint, map_id: str) -> None:
        if self._move_goal == goal and self._move_map_id == map_id:
            return
        self._clear_move_goal("new_goal")
        self._move_goal = goal
        self._move_map_id = map_id

    def _draw_debug_collision_bounds(self, renderer, map_id, panel) -> None:
        """Draw the exact scene-object hit areas used by right-click picking."""
        if self._scene_pipeline is None:
            return
        draw = renderer.pg.draw
        for obj in self._scene_pipeline.objects_for_map(map_id):
            # A felled tree has no remaining hit target or debug collider.
            if obj.kind == "tree" and self.service.is_tree_felled(obj.object_id):
                continue
            if obj.collision_box is not None:
                left, top, width, height = obj.collision_box
            else:
                left = -obj.visual_width * obj.anchor_x
                top = -obj.visual_height * obj.anchor_y
                width = obj.visual_width
                height = obj.visual_height
            corners = (
                (left, top),
                (left + width, top),
                (left + width, top + height),
                (left, top + height),
            )
            polygon = [
                tuple(round(value) for value in self.transform.world_to_screen(
                    obj.world_x + x, obj.world_y + y,
                ))
                for x, y in corners
            ]
            color = (80, 235, 120) if obj.kind == "tree" else (245, 175, 65)
            draw.polygon(renderer.surface, color, polygon, 2)
            anchor = self.transform.world_to_screen(obj.world_x, obj.world_y)
            draw.circle(
                renderer.surface, color,
                (round(anchor[0]), round(anchor[1])), 3,
            )

    def _draw_debug_humanoid_skeleton(
        self, renderer, foot, yaw, rotations=None, translations=None,
    ) -> None:
        """Project the live humanoid rig joints and bones over the rendered body."""
        rig = DEFAULT_HUMANOID_RIG
        pose = rig.resolve_pose(rotations, translations)
        projected = {}
        for name, joint in pose.items():
            local = tuple(
                joint.position[index] - rig.ground_anchor[index]
                for index in range(3)
            )
            projected[name] = project_point_orthographic(
                local, yaw=yaw, scale=54.0 * self.zoom, origin=foot,
            )
        draw = renderer.pg.draw
        for bone in rig.bones:
            start = projected[bone.start_joint]
            end = projected[bone.end_joint]
            draw.line(
                renderer.surface, (75, 225, 255),
                (round(start[0]), round(start[1])),
                (round(end[0]), round(end[1])), 2,
            )
        for point in projected.values():
            draw.circle(
                renderer.surface, (255, 245, 125),
                (round(point[0]), round(point[1])), 2,
            )

    def _draw_debug_overlay(self, renderer, map_id, panel, ordered_items) -> None:
        """Render opt-in collision and humanoid-rig diagnostics."""
        self._draw_debug_collision_bounds(renderer, map_id, panel)
        for _, _, _, item_type, item, foot, _moving in ordered_items:
            if item_type != "actor" or item.kind not in {"player", "npc"}:
                continue
            if item.kind == "player":
                rotations = self._humanoid_body_animator.pose
                translations = self._humanoid_body_animator.translations
                yaw = self._humanoid_body_yaw(self._player_facing)
            else:
                animator = self._npc_body_animators.get(item.entity_id)
                if animator is None:
                    continue
                visual = self._npc_visual_states.get(item.entity_id)
                direction = visual["direction"] if visual else animator.direction
                rotations = animator.pose
                translations = animator.translations
                yaw = self._humanoid_body_yaw(direction)
            self._draw_debug_humanoid_skeleton(
                renderer, foot, yaw, rotations, translations,
            )
        renderer.text("DEBUG F3: Çarpışma alanları + iskeletler", panel.x + 16, panel.y + 34)

    def begin_wooden_floor_placement(self):
        """Enter the single-item wooden floor placement mode."""
        self._floor_placement_active = True
        self._floor_placement_position = None
        self._floor_placement_result = None
        self.placement_message = ""

    def _update_floor_placement_preview(self, position):
        from core.domain.spatial import ConstructionPosition, axial_to_world_point

        runtime = self.service.hex_world_runtime
        player = runtime.entity(self.service.player_actor_id)
        snapshot = runtime.construction_snapshot(player.position.map_id)
        cell = self.transform.screen_to_axial(*position)
        construction_position = ConstructionPosition(
            player.position.map_id,
            axial_to_world_point(cell, snapshot.hex_size, snapshot.origin),
        )
        self._floor_placement_position = construction_position
        self._floor_placement_result = self.service.preview_wooden_floor_placement(
            self.service.player_actor_id, construction_position,
        )

    def begin_structure_placement(self, part_definition_id: str):
        """Enter placement mode for a catalog-backed structure part."""
        if part_definition_id != "wooden_wall_panel":
            raise ValueError(f"Unsupported interactive structure part: {part_definition_id}")
        self._structure_placement_active = True
        self._structure_placement_part_id = part_definition_id
        self._structure_placement_position = None
        self._structure_placement_result = None
        self.placement_message = ""

    def _update_structure_placement_preview(self, position):
        from core.domain.spatial import ConstructionPosition, axial_to_world_point

        runtime = self.service.hex_world_runtime
        player = runtime.entity(self.service.player_actor_id)
        snapshot = runtime.construction_snapshot(player.position.map_id)
        cell = self.transform.screen_to_axial(*position)
        construction_position = ConstructionPosition(
            player.position.map_id,
            axial_to_world_point(cell, snapshot.hex_size, snapshot.origin),
        )
        self._structure_placement_position = construction_position
        self._structure_placement_result = self.service.preview_structure_part_placement(
            self.service.player_actor_id,
            self._structure_placement_part_id,
            construction_position,
        )

    def handle(self, state) -> str | None:
        self._manual_directions = ()
        runtime = self.service.hex_world_runtime
        if runtime is None:
            return
        try:
            runtime.entity(self.service.player_actor_id)
        except KeyError:
            return
        if state.mouse_wheel:
            self.zoom = max(
                self.MIN_ZOOM,
                min(self.MAX_ZOOM, self.zoom + state.mouse_wheel * self.ZOOM_STEP),
            )
        self.mouse_position = state.mouse_pos
        if self._floor_placement_active:
            if state.pressed("back") or state.mouse_right_clicked:
                self._floor_placement_active = False
                self._floor_placement_position = None
                self._floor_placement_result = None
                return None
            if state.mouse_pos is not None and self._panel is not None and self._panel.collidepoint(state.mouse_pos):
                try:
                    self._update_floor_placement_preview(state.mouse_pos)
                except (KeyError, RuntimeError, ValueError) as error:
                    self._floor_placement_result = None
                    self.placement_message = str(error)
            if state.mouse_clicked and state.mouse_pos is not None and self._panel is not None and self._panel.collidepoint(state.mouse_pos):
                if self._floor_placement_position is None:
                    return None
                try:
                    result = self.service.place_wooden_floor(
                        self.service.player_actor_id,
                        self.service.player_inventory_id,
                        self._floor_placement_position,
                    )
                    if result.valid:
                        self._floor_placement_active = False
                        self._floor_placement_position = None
                        self._floor_placement_result = None
                        return "floor_placed"
                    self.placement_message = "Bu altıgen hücreye zemin yerleştirilemez: " + ", ".join(reason.value for reason in result.reasons)
                    return "floor_placement_failed"
                except (KeyError, RuntimeError, ValueError) as error:
                    self.placement_message = str(error)
                    return "floor_placement_failed"
            return None
        if self._structure_placement_active:
            if state.pressed("back") or state.mouse_right_clicked:
                self._structure_placement_active = False
                self._structure_placement_part_id = None
                self._structure_placement_position = None
                self._structure_placement_result = None
                return None
            if state.mouse_pos is not None and self._panel is not None and self._panel.collidepoint(state.mouse_pos):
                try:
                    self._update_structure_placement_preview(state.mouse_pos)
                except (KeyError, RuntimeError, ValueError) as error:
                    self._structure_placement_result = None
                    self.placement_message = str(error)
            if state.mouse_clicked and state.mouse_pos is not None and self._panel is not None and self._panel.collidepoint(state.mouse_pos):
                if self._structure_placement_position is None:
                    return None
                try:
                    result = self.service.place_structure_part(
                        self.service.player_actor_id,
                        self.service.player_inventory_id,
                        self._structure_placement_part_id,
                        self._structure_placement_position,
                    )
                    if result.valid:
                        self._structure_placement_active = False
                        self._structure_placement_part_id = None
                        self._structure_placement_position = None
                        self._structure_placement_result = None
                        return "structure_placed"
                    self.placement_message = "Bu hücreye yapı parçası yerleştirilemez: " + ", ".join(reason.value for reason in result.reasons)
                    return "structure_placement_failed"
                except (KeyError, RuntimeError, ValueError) as error:
                    self.placement_message = str(error)
                    return "structure_placement_failed"
            return None
        if state.pressed("debug_view"):
            self.debug_overlay_enabled = not self.debug_overlay_enabled

        if state.mouse_right_clicked:
            self._clear_move_goal()
            self.context_menu_npc_id = None
            self.context_menu_position = None
            self.context_menu_is_companion = False
            self.context_menu_target_id = None
            self.context_menu_target_kind = None
            if state.mouse_pos is None:
                return
            player = runtime.entity(self.service.player_actor_id)
            npc_id = self._npc_at_screen_position(
                runtime, state.mouse_pos, player.position.map_id,
            )
            if npc_id is not None:
                companion_service = getattr(
                    self.service, "companion_command_service", None,
                )
                companion_registry = getattr(companion_service, "registry", None)
                self.context_menu_is_companion = (
                    companion_registry is not None
                    and companion_registry.get(npc_id) is not None
                )
                self.context_menu_npc_id = npc_id
                menu_x, menu_y = state.mouse_pos
                if self._panel is not None:
                    menu_x = min(
                        max(self._panel.left, menu_x),
                        max(self._panel.left, self._panel.right - 176),
                    )
                    menu_y = min(
                        max(self._panel.top, menu_y),
                        max(self._panel.top, self._panel.bottom - 56),
                    )
                self.context_menu_position = (menu_x, menu_y)
                return (
                    "companion_menu" if self.context_menu_is_companion
                    else "npc_menu"
                )

            if (
                self._panel is None
                or not self._panel.collidepoint(state.mouse_pos)
            ):
                return
            world_point = self.transform.screen_to_world_point(*state.mouse_pos)
            scene_object = (
                self._scene_pipeline.object_at_world_point(
                    player.position.map_id, world_point,
                )
                if self._scene_pipeline is not None else None
            )
            # Keep visual, debug and interaction state consistent after felling.
            if (
                scene_object is not None
                and scene_object.kind == "tree"
                and self.service.is_tree_felled(scene_object.object_id)
            ):
                scene_object = None
            if scene_object is not None and scene_object.kind == "structure":
                structure_cell = LocalHexPosition.from_hex_coord(
                    world_point_to_hex(
                        WorldPoint(scene_object.world_x, scene_object.world_y),
                        runtime.HEX_SIZE,
                    )
                )
                actor_cell = player.position.cell
                distance = (
                    abs(actor_cell.q - structure_cell.q)
                    + abs(actor_cell.r - structure_cell.r)
                    + abs(
                        actor_cell.q + actor_cell.r
                        - structure_cell.q - structure_cell.r
                    )
                ) // 2
                if distance <= 1:
                    self.context_menu_target_kind = "structure"
                    self.context_menu_target_id = scene_object.object_id
                else:
                    self.selected_scene_object_id = scene_object.object_id
                    return "inspect"
            elif scene_object is not None and scene_object.kind == "tree":
                if self.service.is_tree_felled(scene_object.object_id):
                    self.selected_scene_object_id = scene_object.object_id
                    return "inspect"
                tree_cell = LocalHexPosition.from_hex_coord(
                    world_point_to_hex(
                        WorldPoint(scene_object.world_x, scene_object.world_y),
                        runtime.HEX_SIZE,
                    )
                )
                actor_cell = player.position.cell
                distance = (
                    abs(actor_cell.q - tree_cell.q)
                    + abs(actor_cell.r - tree_cell.r)
                    + abs(
                        actor_cell.q + actor_cell.r
                        - tree_cell.q - tree_cell.r
                    )
                ) // 2
                if distance <= 1:
                    self.context_menu_target_kind = "tree"
                    self.context_menu_target_id = scene_object.object_id
                else:
                    self.selected_scene_object_id = scene_object.object_id
                    return "inspect"
            elif scene_object is not None:
                self.selected_scene_object_id = scene_object.object_id
                return "inspect"
            else:
                target = self.service.world_target_at_world_point(
                    player.position.map_id, world_point,
                )
                if target is not None:
                    self.context_menu_target_kind, self.context_menu_target_id = target
                else:
                    transition_id = self.service.transition_at_world_point(
                        player.position.map_id, world_point,
                    )
                    if transition_id is not None:
                        self.context_menu_target_kind = "door"
                        self.context_menu_target_id = transition_id
            if self.context_menu_target_id is not None:
                menu_x, menu_y = state.mouse_pos
                menu_x = min(
                    max(self._panel.left, menu_x),
                    max(self._panel.left, self._panel.right - 176),
                )
                menu_y = min(
                    max(self._panel.top, menu_y),
                    max(self._panel.top, self._panel.bottom - 56),
                )
                self.context_menu_position = (menu_x, menu_y)
                return "world_target_menu"
            return

        manual_move = False
        manual_directions = []
        for action, direction in self.DIRECTIONS:
            if state.pressed(action):
                manual_move = True
                actor_id = self.service.player_actor_id
                entity = runtime.entity(actor_id)
                map_definition = runtime.map_definition(entity.position.map_id)
                transition = next(
                    (
                        candidate
                        for candidate in map_definition.transitions
                        if (
                            candidate.active
                            and candidate.exit_direction == direction
                            and entity.position.cell in candidate.source_cells
                        )
                    ),
                    None,
                )
                if transition is not None:
                    result = self.service.hex_actor_binding.transition(
                        actor_id, transition.transition_id,
                    )
                    if result.success:
                        self._visual_map_id = None
                        self._visual_cell = None
                        self._visual_position = None
                        self._visual_moving = False
                else:
                    manual_directions.append(direction)
        self._manual_directions = tuple(manual_directions)
        if manual_move:
            self._clear_move_goal("manual_keyboard_override")
        elif state.mouse_clicked and state.mouse_pos is not None:
            record_click_move_event(
                "view.click_received",
                mouse_pos=state.mouse_pos,
                panel=self._panel,
                inside_panel=(self._panel.collidepoint(state.mouse_pos) if self._panel is not None else None),
            )
            if (
                self.context_menu_target_kind is not None
                and self.context_menu_target_id is not None
                and self.context_menu_position is not None
            ):
                menu_x, menu_y = self.context_menu_position
                mouse_x, mouse_y = state.mouse_pos
                target_kind = self.context_menu_target_kind
                target_id = self.context_menu_target_id
                if menu_x <= mouse_x <= menu_x + 176 and menu_y <= mouse_y <= menu_y + 56:
                    first_option = mouse_y < menu_y + 28
                    self.context_menu_target_kind = None
                    self.context_menu_target_id = None
                    self.context_menu_position = None
                    if not first_option:
                        self.selected_interaction_target_id = target_id
                        return "inspect_target"
                    if target_kind == "resource_node":
                        self.selected_interaction_target_id = target_id
                        return "gather"
                    if target_kind == "tree":
                        self.selected_interaction_target_id = target_id
                        return "tree_fell"
                    if target_kind == "container":
                        return f"container:{target_id}"
                    if target_kind == "door":
                        return f"door:{target_id}"
                    if target_kind == "structure":
                        return f"structure:{target_id}"
                self.context_menu_target_kind = None
                self.context_menu_target_id = None
                self.context_menu_position = None
            if self.context_menu_npc_id is not None and self.context_menu_position is not None:
                menu_x, menu_y = self.context_menu_position
                mouse_x, mouse_y = state.mouse_pos
                if menu_x <= mouse_x <= menu_x + 176 and menu_y <= mouse_y <= menu_y + 56:
                    first_option = mouse_y < menu_y + 28
                    npc_id = self.context_menu_npc_id
                    is_companion = self.context_menu_is_companion
                    self.context_menu_npc_id = None
                    self.context_menu_position = None
                    self.context_menu_is_companion = False
                    if is_companion:
                        self.service.command_companion(
                            npc_id, "follow" if first_option else "wait",
                        )
                        return "companion_command"
                    self.selected_npc_id = npc_id
                    return "dialogue" if first_option else "inspect_npc"
                self.context_menu_npc_id = None
                self.context_menu_position = None
                self.context_menu_is_companion = False
            player = runtime.entity(self.service.player_actor_id)
            npc_id = self._npc_at_screen_position(
                runtime, state.mouse_pos, player.position.map_id,
            )
            self.context_menu_npc_id = None
            self.context_menu_position = None
            if npc_id is not None:
                self._clear_move_goal()
                self.selected_npc_id = npc_id
                self.selected_scene_object_id = None
                self.context_menu_npc_id = None
                self.context_menu_position = None
                return "dialogue"
            if self._panel is None or not self._panel.collidepoint(state.mouse_pos):
                record_click_move_event(
                    "view.click_rejected", reason="outside_gameplay_panel",
                    mouse_pos=state.mouse_pos, panel=self._panel,
                )
                return None
            actor_id = self.service.player_actor_id
            entity = runtime.entity(actor_id)
            if self._scene_pipeline is not None:
                world_point = self.transform.screen_to_world_point(*state.mouse_pos)
                scene_object = self._scene_pipeline.object_at_world_point(
                    entity.position.map_id, world_point, self.transform,
                )
                if scene_object is not None:
                    self._clear_move_goal()
                    self.selected_scene_object_id = scene_object.object_id
                    return "inspect"
            self.selected_scene_object_id = None
            world_point = self.transform.screen_to_world_point(*state.mouse_pos)
            binding = self.service.hex_actor_binding
            snapshot = binding.physics_snapshot
            hex_size = getattr(snapshot, "hex_size", getattr(runtime, "HEX_SIZE", 32.0))
            origin = getattr(snapshot, "origin", WorldPoint(0.0, 0.0))
            goal_hex = LocalHexPosition.from_hex_coord(
                world_point_to_hex(world_point, hex_size, origin=origin)
            )
            map_definition = runtime.map_definition(entity.position.map_id)
            if map_definition.has_cell(goal_hex):
                self._set_move_goal(world_point, entity.position.map_id)
                self._physics_accumulator = 0.0
                record_click_move_event(
                    "view.goal_accepted", mouse_pos=state.mouse_pos,
                    world_point=world_point, goal_hex=goal_hex,
                    map_id=entity.position.map_id,
                )
            else:
                record_click_move_event(
                    "view.goal_rejected", reason="target_outside_map",
                    mouse_pos=state.mouse_pos, world_point=world_point,
                    goal_hex=goal_hex, map_id=entity.position.map_id,
                )

    def _ensure_character_animators(self, renderer):
        """Create directional sprite sets lazily after Pygame is initialized."""
        if self._character_sprite_factory is not None:
            return
        if not callable(getattr(renderer.pg, "Surface", None)) or not hasattr(renderer.pg, "SRCALPHA"):
            return
        self._character_sprite_factory = ProceduralCharacterSpriteFactory()
        self._player_animator = self._character_sprite_factory.create_animator(
            renderer.pg, palette="player",
        )

    def _animator_for_actor(self, renderer, actor_id, *, player=False):
        self._ensure_character_animators(renderer)
        if player:
            return self._player_animator
        animator = self._npc_animators.get(actor_id)
        if animator is None:
            animator = self._character_sprite_factory.create_animator(
                renderer.pg, palette="npc",
            )
            self._npc_animators[actor_id] = animator
        return animator

    def _player_animation_state(self, moving):
        if not moving:
            return "idle"
        mode = getattr(self.service, "_player_movement_mode", None)
        return "run" if getattr(mode, "value", None) == "running" else "walk"

    def _direction_from_world_delta(self, dx, dy):
        screen_dx, screen_dy = self.transform.project_vector(dx, dy)
        if abs(screen_dx) + abs(screen_dy) < 1e-8:
            return "south"
        angle = math.degrees(math.atan2(screen_dy, screen_dx))
        directions = (
            "east", "south_east", "south", "south_west",
            "west", "north_west", "north", "north_east",
        )
        return directions[int(round(angle / 45.0)) % 8]

    def _set_player_facing_from_world_delta(self, dx, dy):
        direction = self._direction_from_world_delta(dx, dy)
        if direction:
            self._player_facing = direction

    def _humanoid_body_yaw(self, facing):
        """Convert the screen-facing octant back to the rig's +Y forward axis."""
        screen_vectors = {
            "east": (1.0, 0.0),
            "south_east": (math.sqrt(0.5), math.sqrt(0.5)),
            "south": (0.0, 1.0),
            "south_west": (-math.sqrt(0.5), math.sqrt(0.5)),
            "west": (-1.0, 0.0),
            "north_west": (-math.sqrt(0.5), -math.sqrt(0.5)),
            "north": (0.0, -1.0),
            "north_east": (math.sqrt(0.5), -math.sqrt(0.5)),
        }
        if facing not in screen_vectors:
            raise ValueError(f"Unsupported player facing: {facing!r}.")
        world_dx, world_dy = self.transform.unproject_vector(
            *screen_vectors[facing],
        )
        return math.atan2(world_dx, world_dy) % math.tau

    def _ensure_scene_pipeline(self, renderer):
        """Load validated map-authored presentation props once per gameplay view."""
        if self._scene_pipeline is not None:
            return
        package_path = getattr(self.service, "_content_package_path", None)
        if package_path is None:
            return
        self._scene_pipeline = SceneObjectPipeline(
            package_path, renderer.pg, self.HEX_SIZE,
        )

    def _ensure_structure_catalog(self):
        """Load the active package's immutable structure-part definitions once."""
        if self._structure_catalog_loaded:
            return self._structure_catalog
        self._structure_catalog_loaded = True
        from application.content_pack import load_structure_part_catalog

        package_path = getattr(self.service, "_content_package_path", None)
        try:
            self._structure_catalog = load_structure_part_catalog(
                package_path=package_path,
            )
        except (OSError, TypeError, ValueError):
            # A view without a configured content package can still render
            # terrain and actors; placed structures simply have no visual data.
            self._structure_catalog = None
        return self._structure_catalog

    def _is_container_entity(self, entity) -> bool:
        """Resolve container presentation from its capability, not runtime kind.

        Containers are registered in HexWorldRuntime as generic object
        entities; GameplayService retains the authoritative entity-to-container
        association.
        """
        if entity.kind == "container":
            return True
        if entity.kind != "object":
            return False
        lookup = getattr(self.service, "container_for_entity", None)
        return callable(lookup) and lookup(entity.entity_id) is not None

    @staticmethod
    def _actor_render_layer(entity) -> int:
        """Keep the controlled player above props; depth-sort other actors."""
        return 3 if entity.kind == "player" else 1

    def render(self, renderer) -> bool:
        frame_started = perf_counter_ns()
        runtime = self.service.hex_world_runtime
        if runtime is None:
            return False
        try:
            player = runtime.entity(self.service.player_actor_id)
        except (KeyError, RuntimeError):
            return False

        map_definition = runtime.map_definition(player.position.map_id)
        # Keep the world viewport between the persistent top HUD and the
        # bottom resource strip so neither overlay obscures terrain or hints.
        panel = renderer.pg.Rect(
            24,
            124,
            max(1, renderer.width - 48),
            max(1, renderer.height - 212),
        )
        surface = renderer.surface
        get_clip = getattr(surface, "get_clip", None)
        set_clip = getattr(surface, "set_clip", None)
        previous_clip = get_clip() if callable(get_clip) else None

        try:
            if callable(set_clip):
                set_clip(panel)
            renderer.pg.draw.rect(surface, (31, 49, 43), panel)
            renderer.pg.draw.rect(surface, (80, 103, 83), panel, 2)
            self._panel = panel

            world_centers = tuple(
                self.transform.axial_to_world(position.to_hex_coord())
                for position in map_definition.valid_cells
            )
            min_x = min(point[0] for point in world_centers) - self.HEX_SIZE
            min_y = min(point[1] for point in world_centers) - self.HEX_SIZE
            max_x = max(point[0] for point in world_centers) + self.HEX_SIZE
            max_y = max(point[1] for point in world_centers) + self.HEX_SIZE
            self._ensure_visual_position(
                player.position.map_id,
                player.position.cell,
                player.continuous_position.point if player.continuous_position is not None else None,
            )
            target = self._visual_position
            local_mouse = None
            if self.mouse_position is not None:
                mx, my = self.mouse_position
                if panel.collidepoint((mx, my)):
                    local_mouse = (mx - panel.x, my - panel.y)

            camera_started = perf_counter_ns()
            camera_x, camera_y = self.camera.update(
                target,
                local_mouse,
                (panel.width, panel.height),
                (min_x, min_y, max_x, max_y),
                self.zoom,
                self.elapsed_seconds,
                projection=self.transform.projection,
            )
            camera_ms = (perf_counter_ns() - camera_started) / 1_000_000.0
            if self._camera_map_id != player.position.map_id:
                self.camera.x, self.camera.y = target
                self._camera_map_id = player.position.map_id
                camera_x, camera_y = target
            self.transform.configure(
                camera_x=camera_x,
                camera_y=camera_y,
                viewport_center=(panel.centerx, panel.centery),
                zoom=self.zoom,
            )

            visible_cell_count = 0
            visible_scene_count = 0
            culled_scene_count = 0
            drawn_scene_count = 0
            drawn_actor_count = 0
            drawn_container_count = 0
            visible_structure_count = 0
            culled_structure_count = 0
            drawn_structure_count = 0
            cells = sorted(
                map_definition.valid_cells,
                key=lambda position: (position.r, position.q),
            )
            radius = self.HEX_SIZE * self.zoom
            terrain_started = perf_counter_ns()
            for position in cells:
                cell = map_definition.get_cell(position)
                center = self.transform.axial_to_screen(
                    position.to_hex_coord()
                )
                if self.terrain.is_visible(
                    center, radius * 1.35, renderer.width, renderer.height,
                ):
                    visible_cell_count += 1
                    self.terrain.draw_cell(
                        renderer,
                        position,
                        cell,
                        center,
                        radius,
                    )
            # Constructed wooden floor panels are ground surfaces, not
            # blocking scene props. Draw them over terrain and beneath actors.
            floor_draw = renderer.pg.draw
            floor_radius = self.HEX_SIZE * self.zoom
            get_structure_placements = getattr(runtime, "structure_placements", None)
            placed_structures = (
                get_structure_placements(player.position.map_id)
                if callable(get_structure_placements) else ()
            )
            for placement in placed_structures:
                if placement.part_definition_id != "wooden_floor_panel":
                    continue
                for cell in placement.footprint_cells:
                    center = self.transform.axial_to_screen(cell)
                    if not self.terrain.is_visible(
                        center, floor_radius * 1.35, renderer.width, renderer.height,
                    ):
                        continue
                    polygon = [
                        (
                            round(center[0] + math.cos(math.radians(30 + index * 60)) * floor_radius),
                            round(center[1] + math.sin(math.radians(30 + index * 60)) * floor_radius),
                        )
                        for index in range(6)
                    ]
                    floor_draw.polygon(surface, (105, 72, 43), polygon)
                    floor_draw.polygon(surface, (174, 132, 82), polygon, 2)

            if self._floor_placement_active and self._floor_placement_result is not None:
                valid = self._floor_placement_result.valid
                preview_color = (75, 190, 105) if valid else (205, 70, 65)
                for cell in self._floor_placement_result.footprint_cells:
                    center = self.transform.axial_to_screen(cell)
                    preview_radius = self.HEX_SIZE * self.zoom
                    polygon = [
                        (
                            round(center[0] + math.cos(math.radians(30 + index * 60)) * preview_radius),
                            round(center[1] + math.sin(math.radians(30 + index * 60)) * preview_radius),
                        )
                        for index in range(6)
                    ]
                    floor_draw.polygon(surface, preview_color, polygon, 3)

            if self._structure_placement_active and self._structure_placement_result is not None:
                valid = self._structure_placement_result.valid
                preview_color = (75, 190, 105) if valid else (205, 70, 65)
                for cell in self._structure_placement_result.footprint_cells:
                    center = self.transform.axial_to_screen(cell)
                    preview_radius = self.HEX_SIZE * self.zoom
                    polygon = [
                        (
                            round(center[0] + math.cos(math.radians(30 + index * 60)) * preview_radius),
                            round(center[1] + math.sin(math.radians(30 + index * 60)) * preview_radius),
                        )
                        for index in range(6)
                    ]
                    floor_draw.polygon(surface, preview_color, polygon, 3)
            terrain_ms = (perf_counter_ns() - terrain_started) / 1_000_000.0

            self._ensure_scene_pipeline(renderer)
            self._ensure_character_animators(renderer)
            draw_items = []
            culled_actor_count = 0
            actor_margin_x = 72.0 * self.zoom
            actor_margin_y = 126.0 * self.zoom
            entities = tuple(
                entity for entity in runtime.entities()
                if entity.position.map_id == player.position.map_id
            )
            for entity in entities:
                if entity.kind == "player":
                    foot = self.transform.world_to_screen(*self._visual_position)
                    moving = self._visual_moving
                elif entity.continuous_position is not None:
                    visual = self._npc_visual_states.get(entity.entity_id)
                    world_position = (
                        visual["current"] if visual else (
                            entity.continuous_position.point.x,
                            entity.continuous_position.point.y,
                        )
                    )
                    foot = self.transform.world_to_screen(*world_position)
                    moving = bool(visual and visual["moving"])
                else:
                    foot = self.transform.axial_to_screen(
                        entity.position.cell.to_hex_coord()
                    )
                    moving = False
                if entity.kind != "player" and not (
                    panel.left - actor_margin_x <= foot[0] <= panel.right + actor_margin_x
                    and panel.top - actor_margin_y <= foot[1] <= panel.bottom + actor_margin_y
                ):
                    culled_actor_count += 1
                    continue
                # The player is a persistent focal point: never cull it and
                # render it after world props so foreground art cannot hide it.
                draw_items.append((
                    self._actor_render_layer(entity),
                    foot[1],
                    f"actor:{entity.entity_id}",
                    "actor",
                    entity,
                    foot,
                    moving,
                ))

            if self._scene_pipeline is not None:
                for scene_object in self._scene_pipeline.objects_for_map(
                    player.position.map_id
                ):
                    if (
                        scene_object.kind == "tree"
                        and self.service.is_tree_felled(scene_object.object_id)
                    ):
                        continue
                    foot = self.transform.world_to_screen(
                        scene_object.world_x, scene_object.world_y
                    )
                    if not self._scene_pipeline.is_visible(
                        scene_object, foot, panel, self.zoom
                    ):
                        culled_scene_count += 1
                        continue
                    visible_scene_count += 1
                    layer_group = (
                        0 if scene_object.layer == "underlay"
                        else 2 if scene_object.layer == "overlay"
                        else 1
                    )
                    draw_items.append((
                        layer_group,
                        foot[1] + scene_object.depth_offset * self.zoom,
                        f"scene:{scene_object.object_id}",
                        "scene",
                        scene_object,
                        foot,
                        False,
                    ))

            structure_placements = getattr(runtime, "structure_placements", None)
            if callable(structure_placements):
                placements = structure_placements(player.position.map_id)
                if any(item.placement_layer != "ground" for item in placements):
                    catalog = self._ensure_structure_catalog()
                    if catalog is not None:
                        for placement in placements:
                            if placement.placement_layer == "ground":
                                continue
                            definition = catalog.part(placement.part_definition_id)
                            if definition is None:
                                continue
                            foot = self.transform.world_point_to_screen(
                                placement.position.point,
                            )
                            if not self._structure_renderer.is_visible(
                                placement, definition, self.transform, panel, self.zoom,
                            ):
                                culled_structure_count += 1
                                continue
                            visible_structure_count += 1
                            draw_items.append((
                                1,
                                foot[1],
                                f"structure:{placement.structure_id}",
                                "structure",
                                (placement, definition),
                                foot,
                                False,
                            ))

            ordered_items = DepthSorter.sort_by_depth(
                draw_items,
                lambda item: (item[0], item[1]),
                lambda item: item[2],
            )
            self._player_body_triangle_count = 0
            self._npc_body_triangle_count = 0
            for _, _, _, item_type, item, foot, moving in ordered_items:
                if item_type == "structure":
                    placement, definition = item
                    self._structure_renderer.draw(
                        renderer, placement, definition, self.transform, self.zoom,
                    )
                    drawn_structure_count += 1
                    continue
                if item_type == "scene":
                    if not self._scene_pipeline.draw(
                        renderer, item, foot, self.zoom
                    ):
                        self._scene_pipeline.draw_fallback(
                            renderer, item, foot, self.zoom,
                        )
                    drawn_scene_count += 1
                    continue
                if self._is_container_entity(item):
                    self._draw_container(renderer, foot)
                    drawn_container_count += 1
                    continue
                if item.kind == "player":
                    self._player_body_triangle_count = self._humanoid_body_renderer.draw(
                        surface,
                        DEFAULT_HUMANOID_BODY,
                        DEFAULT_HUMANOID_RIG,
                        foot,
                        54.0 * self.zoom,
                        yaw=self._humanoid_body_yaw(self._player_facing),
                        local_rotations=self._humanoid_body_animator.pose,
                        local_translations=self._humanoid_body_animator.translations,
                        detail_level="high",
                    )
                    drawn_actor_count += 1
                    continue
                if item.kind == "npc":
                    body_animator = self._npc_body_animators.get(item.entity_id)
                    if body_animator is not None:
                        npc_visual = self._npc_visual_states.get(item.entity_id)
                        direction = (
                            npc_visual["direction"] if npc_visual
                            else body_animator.direction
                        )
                        self._npc_body_triangle_count += self._humanoid_body_renderer.draw(
                            surface,
                            DEFAULT_HUMANOID_BODY,
                            DEFAULT_HUMANOID_RIG,
                            foot,
                            54.0 * self.zoom,
                            yaw=self._humanoid_body_yaw(direction),
                            local_rotations=body_animator.pose,
                            local_translations=body_animator.translations,
                            palette=self.NPC_BODY_PALETTE,
                            detail_level="low",
                        )
                        drawn_actor_count += 1
                        continue

                    # Compatibility fallback for NPCs without a continuous
                    # presentation position; normal NPCs use the shared 3D rig.
                    sprite_animator = self._animator_for_actor(
                        renderer, item.entity_id, player=False,
                    )
                    if sprite_animator is None:
                        self.characters.draw(
                            renderer, foot, max(18.0, radius * 1.25),
                            self.elapsed_seconds, moving=moving,
                        )
                    else:
                        sprite_animator.select(
                            direction=sprite_animator.direction,
                            state="walk" if moving else "idle",
                        )
                        self.characters.draw_sprite(
                            renderer, sprite_animator.current_frame, foot,
                            64.0 * self.zoom, (0.5, 1.0),
                            self._character_sprite_cache,
                        )
                    drawn_actor_count += 1
                else:
                    renderer.pg.draw.circle(
                        surface,
                        (174, 147, 92),
                        (round(foot[0]), round(foot[1])),
                        max(5, round(radius * 0.22)),
                    )

            if self.debug_overlay_enabled:
                self._draw_debug_overlay(
                    renderer, player.position.map_id, panel, ordered_items,
                )

            if self._move_goal is not None and self._move_map_id == player.position.map_id:
                goal_screen = self.transform.world_point_to_screen(
                    self._move_goal
                )
                renderer.pg.draw.circle(
                    surface,
                    (244, 207, 124),
                    (round(goal_screen[0]), round(goal_screen[1])),
                    max(8, round(radius * 0.38)),
                    2,
                )

            renderer.text(
                f"{map_definition.name}  ·  {player.position.cell.q}, {player.position.cell.r}",
                panel.x + 16,
                panel.y + 12,
            )
            renderer.text(
                "Hareket: WASD / yön tuşları   Yakınlaştırma: fare tekerleği",
                panel.x + 16,
                panel.bottom - 28,
            )
            if self.context_menu_npc_id is not None and self.context_menu_position is not None:
                menu_width, menu_height = 220, 76
                menu_x = min(
                    max(panel.x, self.context_menu_position[0]),
                    max(panel.x, panel.right - menu_width),
                )
                menu_y = min(
                    max(panel.y, self.context_menu_position[1]),
                    max(panel.y, panel.bottom - menu_height),
                )
                menu_rect = renderer.pg.Rect(menu_x, menu_y, menu_width, menu_height)
                renderer.panel(menu_rect, (23, 29, 43), (145, 118, 70))
                renderer.text("Eylemler", menu_x + 12, menu_y + 9)
                renderer.text(
                    self.context_menu_npc_id,
                    menu_x + 12,
                    menu_y + 39,
                    max_width=menu_width - 24,
                )
            self._last_render_stats = {
                "render_ms": (perf_counter_ns() - frame_started) / 1_000_000.0,
                "terrain_ms": terrain_ms,
                "camera_ms": camera_ms,
                "total_cells": len(map_definition.valid_cells),
                "visible_cells": visible_cell_count,
                "drawn_cells": visible_cell_count,
                "total_actors": len(entities),
                "total_npcs": sum(1 for entity in entities if entity.kind == "npc"),
                "drawn_actors": drawn_actor_count,
                "drawn_containers": drawn_container_count,
                "visible_structures": visible_structure_count,
                "culled_structures": culled_structure_count,
                "drawn_structures": drawn_structure_count,
                "total_containers": sum(
                    1 for entity in entities if self._is_container_entity(entity)
                ),
                "culled_actors": culled_actor_count,
                "visible_scene_objects": visible_scene_count,
                "culled_scene_objects": culled_scene_count,
                "drawn_scene_objects": drawn_scene_count,
                "path_queries": self._path_query_count,
                "path_query_ms": self._path_query_ms,
                "world_update_ms": self._last_update_ms,
                "npc_visual_update_ms": self._last_npc_update_ms,
                "player_body_triangles": self._player_body_triangle_count,
                "npc_body_triangles": self._npc_body_triangle_count,
                "npc_body_animators": len(self._npc_body_animators),
                "npc_foot_lock": {
                    npc_id: animator.foot_lock_diagnostics
                    for npc_id, animator in self._npc_body_animators.items()
                },
                "player_body_travel_distance": self._player_body_travel_distance,
                "player_body_cache": self._humanoid_body_renderer.cache_info(),
                "player_foot_lock": self._humanoid_body_animator.foot_lock_diagnostics,
            }
            self._path_query_count = 0
            self._path_query_ms = 0.0
            return True
        finally:
            if callable(set_clip):
                set_clip(previous_clip)


__all__ = ["HexGameplayView"]