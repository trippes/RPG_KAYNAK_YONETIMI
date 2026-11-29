"""Application-level playable gameplay loop orchestration.

This service deliberately owns no canonical gameplay state.  It resolves the
current SessionBundle for each operation and delegates mutations to the
resource, production and canonical simulation components that already own
those rules.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Callable, Iterable

from core.time import Tick
from core.domain.spatial import (
    EntityPosition, HexDirection, LocalHexPosition, MovementFailureReason,
    MovementResult, WorldPoint,
)
from core.actions import ActionType, action_tick_cost
from core.foundation import Identifier, WorldId
from core.entity import EntityType

from resources import Inventory, Quantity, Recipe, ResourceType, ResourceUnit
from containers import ContainerDefinition, ContainerInstance
from locks import ForceProfile, KeyDefinition, LockDefinition, LockInstance, LockpickProfile
from economy import Currency, MarketOffer, Money, TradeService, Merchant, MarketProfile

from .game_application import GameApplication
from .production_chain import ProductionChain, ProductionChainStage
from .actor_system import ActivityView, ActorView, WorldActor
from .hex_actor_binding import ActorHexBindingService
from .hex_physics_bridge import build_hex_physics_snapshot
from .scene_physics_adapter import build_scene_object_obstacles
from core.domain.physics import CircleShape, PhysicsBodyDefinition, Vector2

from .container_hex_binding import ContainerHexBindingService
from .gameplay_placement_catalog import GameplayPlacementCatalog
from .hex_world_runtime import HexMovableEntity
from .hex_interaction import HexInteractionService
from .npc_hex_binding import NPCSpatialBindingService
from .resource_node_hex_binding import ResourceNodeHexBindingService
from .market_hex_anchor import MarketHexAnchorService
from character import EquipmentSlot, ItemDefinition
from npc import Faction, NPC
from quests import Dialogue, Quest, QuestGraph, QuestGraphProgress
from .social_runtime import SocialRuntimeError
from .combat_runtime import Combatant

from core.errors import RPGError

class GameplayServiceError(RuntimeError, RPGError):
    """Controlled failure at the playable application boundary."""


@dataclass(frozen=True)
class GameplayChainStage:
    """Stable request for one application-level chain stage."""

    recipe_id: str
    inventory_id: str
    facility_id: str


@dataclass(frozen=True)
class InventoryView:
    inventory_id: str
    stocks: tuple[tuple[str, int, str], ...]
    items: tuple[tuple[str, int], ...] = ()
    weight: float = 0.0


@dataclass(frozen=True)
class ContainerView:
    container_id: str
    entity_id: str
    definition_id: str
    name: str
    items: tuple[tuple[str, int], ...]
    stocks: tuple[tuple[str, int, str], ...]
    contents_weight_kg: float
    contents_slots: int
    contents_volume_liters: float
    durability: float | None
    broken: bool
    custody_inventory_id: str | None = None
    max_contents_weight_kg: float | None = None
    max_slots: int | None = None
    max_contents_volume_liters: float | None = None


@dataclass(frozen=True)
class LockView:
    lock_id: str
    entity_id: str
    definition_id: str
    name: str
    locked: bool
    jammed: bool
    broken: bool
    required_key_id: str | None = None
    lockpick_profile_id: str | None = None
    force_profile_id: str | None = None
    lockpick_difficulty_class: int | None = None
    lockpick_allowed_tool_tags: tuple[str, ...] = ()
    lockpick_requires_tool: bool = False
    lockpick_minimum_skill: int = 0
    force_difficulty_class: int | None = None
    force_required_tool_tags: tuple[str, ...] = ()
    force_minimum_strength: int = 0


@dataclass(frozen=True)
class LockAttemptResult:
    action: str
    roll: int | None
    modifier: int
    difficulty_class: int | None
    total: int | None
    success: bool
    attempted: bool
    message: str


@dataclass(frozen=True)
class ResourceNodeView:
    node_id: str
    world_id: str
    resource_type: str
    quantity: tuple[int, str]
    capacity: tuple[int, str]
    regeneration_rate: tuple[int, str]
    last_simulation_tick: int


@dataclass(frozen=True)
class FacilityView:
    facility_id: str
    facility_type: str
    active: bool
    capabilities: tuple[str, ...]
    capacity: int
    reserved: int
    active_job_ids: tuple[str, ...]


@dataclass(frozen=True)
class RecipeView:
    """Immutable recipe catalog entry exposed to read-only consumers."""

    recipe_id: str
    inputs: tuple[tuple[ResourceType, Quantity], ...]
    outputs: tuple[tuple[ResourceType, Quantity], ...]
    processing_time: Tick
    facility_type: str | None
    required_capabilities: tuple[str, ...]
    item_inputs: tuple[tuple[str, int], ...] = ()
    item_outputs: tuple[tuple[str, int], ...] = ()
    structure_part_bindings: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class WorldView:
    world_id: str
    name: str


@dataclass(frozen=True)
class RaceOptionView:
    race_id: str
    name: str


@dataclass(frozen=True)
class ClassOptionView:
    class_id: str
    name: str


@dataclass(frozen=True)
class CharacterCreationStateView:
    character_id: str
    race_id: str
    class_id: str
    appearance: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class TradePartnerView:
    npc_id: str
    account_id: str


@dataclass(frozen=True)
class QuestObjectiveView:
    objective_id: str
    description: str
    completed: bool
    optional: bool
    progress: int
    required: int
    target_id: str | None = None


@dataclass(frozen=True)
class QuestRewardView:
    experience: int
    currency: int
    items: tuple[tuple[str, int], ...]
    reputation: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class QuestBranchView:
    group: str
    options: tuple[tuple[str, str], ...]
    selected_quest_id: str | None


@dataclass(frozen=True)
class QuestView:
    quest_id: str
    title: str
    state: str
    giver_name: str | None
    objectives: tuple[QuestObjectiveView, ...]
    reward: QuestRewardView
    branches: tuple[QuestBranchView, ...]
    target_name: str | None = None


@dataclass(frozen=True)
class DialogueSessionView:
    actor_id: str
    npc_id: str
    npc_name: str
    dialogue_id: str


@dataclass(frozen=True)
class JobView:
    job_id: str
    recipe_id: str
    inventory_id: str
    state: str
    start_tick: int
    end_tick: int


@dataclass(frozen=True)
class ChainView:
    chain_id: str
    state: str
    current_stage_index: int | None
    job_ids: tuple[str, ...]


@dataclass(frozen=True)
class CombatantView:
    combatant_id: str
    hit_points: int
    max_hit_points: int
    statuses: tuple[str, ...]


@dataclass(frozen=True)
class CombatEncounterView:
    encounter_id: str
    round_number: int
    active_combatant_id: str


@dataclass(frozen=True)
class CombatSnapshotView:
    combatants: tuple[CombatantView, ...]
    encounters: tuple[CombatEncounterView, ...]


@dataclass(frozen=True)
class GameplaySnapshotView:
    world_id: str | None
    simulation_tick: int
    inventories: tuple[InventoryView, ...]
    nodes: tuple[ResourceNodeView, ...]
    facilities: tuple[FacilityView, ...]
    jobs: tuple[JobView, ...]
    chains: tuple[ChainView, ...]
    actors: tuple[ActorView, ...] = ()
    activities: tuple[ActivityView, ...] = ()


class GameplayService:
    """Coordinate the existing gameplay components for a playable loop."""

    TREE_FELLING_DURATION_TICKS = 108_000  # 30 in-game minutes at 60 ticks/second.

    @property
    def tree_felling_duration_ticks(self) -> int:
        return self.TREE_FELLING_DURATION_TICKS

    def start_tree_felling(
        self,
        actor_id: str,
        tree_id: str,
        inventory_id: str,
        activity_id: str | None = None,
    ) -> ActivityView:
        """Start the standard 30-minute tree-felling activity."""
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        if not isinstance(tree_id, str) or not tree_id.strip():
            raise ValueError("tree_id must be a non-empty string.")
        self._inventory_for_actor(bundle, actor_id, inventory_id)
        if bundle.felled_trees.is_felled(tree_id):
            raise GameplayServiceError(f"Tree has already been felled: {tree_id}")
        return bundle.actor_activities.start_tree_felling(
            activity_id, actor_id, tree_id, inventory_id, self,
        )

    def complete_tree_felling(self, tree_id: str, inventory_id: str) -> None:
        """Commit the one-log reward and felled state exactly once."""
        bundle = self._current_bundle()
        inventory = self._inventory(bundle, inventory_id)
        if bundle.felled_trees.mark_felled(tree_id):
            inventory.add(ResourceType("log"), Quantity(1, ResourceUnit.ITEM))

    def is_tree_felled(self, tree_id: str) -> bool:
        return self._current_bundle().felled_trees.is_felled(tree_id)

    def _structure_part_placement_request(self, actor_id: str, part_definition_id: str, position):
        """Resolve one placeable inventory part into an authoritative request."""
        from .construction_placement import ConstructionPlacementRequest
        from .content_pack import load_structure_part_catalog

        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        runtime = bundle.hex_world_runtime
        if runtime is None:
            raise GameplayServiceError("An initialized hex world is required for construction.")
        catalog = load_structure_part_catalog(
            package_path=getattr(self, "_content_package_path", None)
        )
        part = catalog.part(part_definition_id)
        if part is None:
            raise GameplayServiceError(
                f"The active content package has no structure part '{part_definition_id}'."
            )
        return ConstructionPlacementRequest.from_part_definition(
            part, position, actor_id,
        )

    def preview_structure_part_placement(self, actor_id: str, part_definition_id: str, position):
        """Preview a structure part without consuming inventory or mutating the world."""
        from .construction_placement import ConstructionPlacementService

        bundle = self._current_bundle()
        request = self._structure_part_placement_request(
            actor_id, part_definition_id, position,
        )
        runtime = bundle.hex_world_runtime
        return ConstructionPlacementService(
            lambda: runtime.construction_snapshot(position.map_id),
            runtime,
        ).preview(request)

    def place_structure_part(
        self, actor_id: str, inventory_id: str, part_definition_id: str, position,
    ):
        """Consume one matching part only after its atomic world placement succeeds."""
        from .construction_placement import ConstructionPlacementService

        bundle = self._current_bundle()
        inventory = self._inventory_for_actor(bundle, actor_id, inventory_id)
        if inventory.item_quantity(part_definition_id) < 1:
            raise GameplayServiceError(
                f"An inventory item '{part_definition_id}' is required."
            )
        request = self._structure_part_placement_request(
            actor_id, part_definition_id, position,
        )
        runtime = bundle.hex_world_runtime
        item_state = inventory.item_snapshot()
        inventory.remove_item(part_definition_id, 1)
        try:
            result = ConstructionPlacementService(
                lambda: runtime.construction_snapshot(position.map_id),
                runtime,
            ).try_commit(request)
            if not result.valid:
                inventory._restore_item_snapshot(item_state)
            return result
        except Exception:
            inventory._restore_item_snapshot(item_state)
            raise

    def preview_wooden_wall_placement(self, actor_id: str, position):
        return self.preview_structure_part_placement(
            actor_id, "wooden_wall_panel", position,
        )

    def place_wooden_wall(self, actor_id: str, inventory_id: str, position):
        return self.place_structure_part(
            actor_id, inventory_id, "wooden_wall_panel", position,
        )

    def _wooden_floor_placement_request(self, actor_id: str, position):
        """Build a validated one-cell wooden-floor placement request."""
        from .construction_placement import ConstructionPlacementRequest
        from .content_pack import load_structure_part_catalog

        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        runtime = bundle.hex_world_runtime
        if runtime is None:
            raise GameplayServiceError("An initialized hex world is required for construction.")
        catalog = load_structure_part_catalog(
            package_path=getattr(self, "_content_package_path", None)
        )
        part = catalog.part("wooden_floor_panel")
        if part is None:
            raise GameplayServiceError("The active content package has no wooden floor definition.")
        return ConstructionPlacementRequest.from_part_definition(
            part, position, actor_id, requires_support=True,
        )

    def preview_wooden_floor_placement(self, actor_id: str, position):
        """Preview a wooden floor panel without changing inventory or world state."""
        from .construction_placement import ConstructionPlacementService

        bundle = self._current_bundle()
        request = self._wooden_floor_placement_request(actor_id, position)
        runtime = bundle.hex_world_runtime
        return ConstructionPlacementService(
            lambda: runtime.construction_snapshot(position.map_id),
            runtime,
        ).preview(request)

    def place_wooden_floor(
        self, actor_id: str, inventory_id: str, position,
    ):
        """Place one wooden floor panel; consume it only when the runtime commit succeeds."""
        from .construction_placement import ConstructionPlacementService

        bundle = self._current_bundle()
        inventory = self._inventory_for_actor(bundle, actor_id, inventory_id)
        if inventory.item_quantity("wooden_floor_panel") < 1:
            raise GameplayServiceError("A wooden floor panel is required.")
        request = self._wooden_floor_placement_request(actor_id, position)
        runtime = bundle.hex_world_runtime
        item_state = inventory.item_snapshot()
        inventory.remove_item("wooden_floor_panel", 1)
        try:
            result = ConstructionPlacementService(
                lambda: runtime.construction_snapshot(position.map_id),
                runtime,
            ).try_commit(request)
            if not result.valid:
                inventory._restore_item_snapshot(item_state)
            return result
        except Exception:
            inventory._restore_item_snapshot(item_state)
            raise


    def __init__(self, application: GameApplication) -> None:
        if not isinstance(application, GameApplication):
            raise TypeError("application must be GameApplication.")
        self._application = application
        self._player_actor_id: str | None = None
        self._player_inventory_id: str | None = None
        self._player_account_id: str | None = None
        self._consumable_effects: dict[str, int] = {}
        self._chains: dict[str, ProductionChain] = {}
        self._bundle = None
        self._character_factory = None
        self._quest_reward_accounts: dict[str, str] = {}
        self._quest_reward_inventories: dict[str, str] = {}
        self._dialogue_actions: dict[str, Callable[[str, str], None]] = {}
        self._quest_graph_definition: QuestGraph | None = None
        self._hex_physics_snapshots = {}
        self._companion_command_service = None
        self._npc_behavior_system = None
        self._npc_behavior_system_key = None
        self._npc_avoidance_system = None
        self._npc_avoidance_system_key = None

    @property
    def hex_world_runtime_owner(self):
        """Return the active session's owner for its lazily initialized hex runtime."""
        return self._current_bundle().hex_world_runtime_owner

    @property
    def hex_world_runtime(self):
        """Return the active session's hex runtime, when it has been initialized."""
        return self._current_bundle().hex_world_runtime

    def npc_at_world_point(self, map_id: str, point: WorldPoint) -> str | None:
        """Resolve an NPC target through the application interaction service."""
        runtime = self.hex_world_runtime
        if runtime is None:
            return None
        return HexInteractionService(runtime).npc_at_world_point(map_id, point)

    def world_target_at_world_point(self, map_id: str, point: WorldPoint):
        """Resolve a placed resource node or container through canonical owners."""
        runtime = self.hex_world_runtime
        if runtime is None:
            return None
        from .hex_interaction import HexInteractionService

        entity_id = HexInteractionService(runtime).object_at_world_point(
            map_id, point,
        )
        if entity_id is None:
            return None
        actor_entity = runtime.entity(self.player_actor_id)
        target_entity = runtime.entity(entity_id)
        actor_cell = actor_entity.position.cell
        target_cell = target_entity.position.cell
        distance = (
            abs(actor_cell.q - target_cell.q)
            + abs(actor_cell.r - target_cell.r)
            + abs(actor_cell.q + actor_cell.r - target_cell.q - target_cell.r)
        ) // 2
        if (
            actor_entity.position.map_id != target_entity.position.map_id
            or distance > 1
        ):
            return None
        bundle = self._current_bundle()
        if bundle.resource_nodes.get(entity_id) is not None:
            return ("resource_node", entity_id)
        container_id = self.container_for_entity(entity_id)
        if container_id is not None:
            return ("container", container_id)
        return None

    def transition_at_world_point(self, map_id: str, point: WorldPoint) -> str | None:
        """Resolve a map-authored door/portal transition at a world-space point."""
        runtime = self.hex_world_runtime
        if runtime is None:
            return None
        from .hex_interaction import HexInteractionService

        transition_id = HexInteractionService(runtime).transition_at_world_point(
            map_id, point,
        )
        if transition_id is None:
            return None
        actor = runtime.entity(self.player_actor_id)
        transition = next(
            item for item in runtime.map_definition(map_id).transitions
            if item.transition_id == transition_id
        )
        if actor.position.map_id != map_id or actor.position.cell not in transition.source_cells:
            return None
        return transition_id

    @property
    def hex_actor_binding(self) -> ActorHexBindingService:
        """Resolve the active world's actor-to-hex binding without owning state."""
        bundle = self._current_bundle()
        world = bundle.session.worlds.get_active()
        if world is None:
            raise GameplayServiceError(
                "An active world is required for hex actor movement."
            )
        runtime = bundle.hex_world_runtime
        if runtime is None:
            raise GameplayServiceError(
                "The active session has no initialized hex world runtime."
            )
        try:
            try:
                player = runtime.entity(self.player_actor_id)
            except KeyError:
                return ActorHexBindingService(
                    bundle.actors, runtime, WorldId(world.world_id),
                )
            map_definition = runtime.map_definition(player.position.map_id)
            cache_key = (world.world_id, player.position.map_id, id(map_definition))
            physics_snapshot = self._hex_physics_snapshots.get(cache_key)
            if physics_snapshot is None:
                object_obstacles = build_scene_object_obstacles(
                    getattr(self, "_content_package_path", None),
                    map_definition,
                    32.0,
                )
                physics_snapshot = build_hex_physics_snapshot(
                    WorldId(world.world_id),
                    map_definition,
                    32.0,
                    object_obstacles=object_obstacles,
                )
                self._hex_physics_snapshots[cache_key] = physics_snapshot
            player_body = PhysicsBodyDefinition(
                "eldoria-player-body",
                CircleShape(8.0, WorldPoint(0.0, 0.0)),
            )
            return ActorHexBindingService(
                bundle.actors,
                runtime,
                WorldId(world.world_id),
                physics_snapshot=physics_snapshot,
                player_body=player_body,
            )
        except (TypeError, ValueError) as error:
            raise GameplayServiceError(
                f"Hex runtime is not bound to the active world: {error}"
            ) from error

    PLAYER_MOVE_SPEED = 300.0

    def move_player_continuously(self, displacement: Vector2) -> MovementResult:
        """Resolve one fixed-step player displacement and commit all spatial owners.

        Static geometry is swept first (including contact sliding), then dynamic
        NPC bodies are pushed. HexWorldRuntime remains the sole writer of actor
        position, occupancy, and broadphase state.
        """
        if not isinstance(displacement, Vector2):
            raise TypeError("displacement must be a Vector2")
        binding = self.hex_actor_binding
        runtime = binding.runtime
        actor_id = self.player_actor_id
        actor = binding.actor(actor_id)
        entity = runtime.entity(actor_id)
        if not actor.active or not entity.active or not entity.profile.can_move:
            return MovementResult(
                False, entity.position, MovementFailureReason.MOVEMENT_NOT_ALLOWED,
                "Player movement is not allowed.",
            )
        snapshot = binding.physics_snapshot
        body = binding.player_body
        if snapshot is None or body is None:
            raise GameplayServiceError("Player continuous movement requires a physics snapshot and body.")
        start = runtime.continuous_position(actor_id).point
        static_resolution = snapshot.resolve_motion(start, displacement, body)
        if static_resolution.unresolved_penetration > 1e-7:
            raise GameplayServiceError("Player movement left unresolved static penetration.")
        proposed = WorldPoint(
            start.x + static_resolution.applied_displacement.x,
            start.y + static_resolution.applied_displacement.y,
        )
        if proposed == start:
            return MovementResult(
                False, entity.position, MovementFailureReason.PHYSICAL_COLLISION,
                "Static geometry blocked player movement.",
            )

        from .dynamic_actor_collision import DynamicActorCollisionResolver

        dynamic = DynamicActorCollisionResolver(runtime, snapshot).resolve_player_motion(
            actor_id, start, proposed, body, self.npc_physics_bodies,
        )
        target = dynamic.player_position
        if target == start:
            return MovementResult(
                False, entity.position, MovementFailureReason.PHYSICAL_COLLISION,
                "A dynamic actor blocked player movement.",
            )
        committed = runtime.set_continuous_position(actor_id, target)
        if not committed.success:
            # NPC pushes are provisional until the player position is accepted.
            # Restore them in reverse order so a failed player move is atomic.
            for push in reversed(dynamic.pushes):
                rollback = runtime.set_continuous_position(
                    push.entity_id, push.previous_position,
                )
                if not rollback.success:
                    raise GameplayServiceError(
                        f"Could not roll back NPC '{push.entity_id}' after player movement rejection."
                    )
            return committed
        return MovementResult(True, runtime.entity(actor_id).position)

    def move_player_directions(
        self, directions: Iterable[HexDirection], delta_seconds: float,
    ) -> MovementResult:
        """Convert one or more held axial directions into normalized world motion."""
        if isinstance(delta_seconds, bool) or not isinstance(delta_seconds, (int, float)):
            raise TypeError("delta_seconds must be a real number")
        if not math.isfinite(delta_seconds) or delta_seconds < 0 or delta_seconds > 0.25:
            raise ValueError("delta_seconds must be finite and between 0 and 0.25 seconds")
        normalized = tuple(dict.fromkeys(directions))
        if not normalized:
            entity = self.hex_world_runtime.entity(self.player_actor_id)
            return MovementResult(True, entity.position)
        if any(not isinstance(direction, HexDirection) for direction in normalized):
            raise TypeError("directions must contain HexDirection values")
        binding = self.hex_actor_binding
        runtime = binding.runtime
        entity = runtime.entity(self.player_actor_id)
        snapshot = binding.physics_snapshot
        if snapshot is None:
            raise GameplayServiceError("Player movement requires an initialized physics snapshot.")
        source = entity.position.cell
        source_point = snapshot.cell_center(source)
        dx = dy = 0.0
        for direction in normalized:
            target = LocalHexPosition.from_hex_coord(
                source.to_hex_coord().neighbor(direction),
            )
            target_point = snapshot.cell_center(target)
            dx += target_point.x - source_point.x
            dy += target_point.y - source_point.y
        length = (dx * dx + dy * dy) ** 0.5
        if length <= 1e-9 or delta_seconds == 0:
            return MovementResult(True, entity.position)
        distance = self.PLAYER_MOVE_SPEED * delta_seconds
        return self.move_player_continuously(
            Vector2(dx / length * distance, dy / length * distance),
        )

    def move_player_toward(
        self, goal: LocalHexPosition, delta_seconds: float,
    ) -> MovementResult:
        """Follow one deterministic path edge using continuous collision motion."""
        if not isinstance(goal, LocalHexPosition):
            raise TypeError("goal must be a LocalHexPosition")
        if isinstance(delta_seconds, bool) or not isinstance(delta_seconds, (int, float)):
            raise TypeError("delta_seconds must be a real number")
        if not math.isfinite(delta_seconds) or delta_seconds < 0 or delta_seconds > 0.25:
            raise ValueError("delta_seconds must be finite and between 0 and 0.25 seconds")
        binding = self.hex_actor_binding
        runtime = binding.runtime
        entity = runtime.entity(self.player_actor_id)
        snapshot = binding.physics_snapshot
        body = binding.player_body
        if snapshot is None or body is None:
            raise GameplayServiceError("Player path movement requires a physics snapshot and body.")
        current = runtime.continuous_position(self.player_actor_id).point
        if entity.position.cell == goal:
            target = snapshot.cell_center(goal)
        else:
            path = runtime.path_to(
                self.player_actor_id, goal,
                edge_validator=lambda source, destination: snapshot.can_reach_cell(
                    source, destination, body,
                ),
            )
            if path is None or len(path) < 2:
                return MovementResult(
                    False, entity.position, MovementFailureReason.INVALID_TARGET,
                    "No collision-free path to target.",
                )
            target = snapshot.cell_center(path[1])
        dx, dy = target.x - current.x, target.y - current.y
        distance = (dx * dx + dy * dy) ** 0.5
        if distance <= 1e-8 or delta_seconds == 0:
            return MovementResult(True, entity.position)
        step = min(distance, self.PLAYER_MOVE_SPEED * delta_seconds)
        return self.move_player_continuously(
            Vector2(dx / distance * step, dy / distance * step),
        )

    def _resolve_npc_body_overlaps(self) -> tuple[str, ...]:
        """Keep enabled NPC bodies separated after autonomous movement ticks."""
        binding = self.hex_actor_binding
        if binding.physics_snapshot is None:
            return ()
        from .dynamic_actor_collision import DynamicActorCollisionResolver

        resolver = DynamicActorCollisionResolver(
            binding.runtime, binding.physics_snapshot,
        )
        metrics = getattr(binding.runtime, "metrics", None)
        if metrics is not None:
            metrics.increment("overlap_resolver_calls")
        bodies = self.npc_physics_bodies
        separated = resolver.resolve_npc_pairs(bodies)
        player_contacts = resolver.resolve_npc_player_contacts(
            self.player_actor_id, binding.player_body, bodies,
        )
        return tuple(sorted(set(separated) | set(player_contacts)))

    @property
    def npc_hex_binding(self) -> NPCSpatialBindingService:
        """Resolve NPC spatial operations through the active world's actor binding."""
        bundle = self._current_bundle()
        return NPCSpatialBindingService(
            bundle.social.npcs,
            self.hex_actor_binding,
        )

    def advance_npc_patrols(self, delta_seconds: float):
        """Advance NPCs whose content-authored behavior state is PATROL."""
        runtime = self.hex_world_runtime
        if runtime is None:
            return ()
        bundle = self._current_bundle()
        try:
            binding = self.hex_actor_binding
        except GameplayServiceError:
            return ()
        from .npc_behavior_system import NPCBehaviorSystem

        key = (id(runtime), id(bundle.social.npcs), id(binding.physics_snapshot))
        if key != self._npc_behavior_system_key:
            self._npc_behavior_system = NPCBehaviorSystem(
                bundle.social.npcs, runtime, binding.physics_snapshot,
            )
            self._npc_behavior_system_key = key
        moved = self._npc_behavior_system.step(delta_seconds)
        separated = self._resolve_npc_body_overlaps()
        return tuple(sorted(set(moved) | set(separated)))

    def advance_npc_avoidance(self, delta_seconds: float):
        """Advance opt-in fleeing/spacing steering during the fixed gameplay step."""
        runtime = self.hex_world_runtime
        if runtime is None:
            return ()
        bundle = self._current_bundle()
        try:
            binding = self.hex_actor_binding
        except GameplayServiceError:
            return ()
        if binding.physics_snapshot is None:
            return ()
        from .npc_avoidance import NPCAvoidanceSystem

        key = (
            id(runtime),
            id(bundle.social.npcs),
            id(binding.physics_snapshot),
            self.player_actor_id,
        )
        if key != self._npc_avoidance_system_key:
            self._npc_avoidance_system = NPCAvoidanceSystem(
                bundle.social.npcs,
                runtime,
                binding.physics_snapshot,
                self.player_actor_id,
            )
            self._npc_avoidance_system_key = key
        moved = self._npc_avoidance_system.step(delta_seconds)
        contacts = self._resolve_npc_body_overlaps()
        return tuple(sorted(set(moved) | set(contacts)))

    @property
    def companion_command_service(self):
        """Resolve the active session's persisted companion command service."""
        bundle = self._current_bundle()
        runtime = bundle.hex_world_runtime
        if runtime is None:
            raise GameplayServiceError("The active session has no initialized hex world.")
        cached = self._companion_command_service
        if (
            cached is None
            or cached.runtime is not runtime
            or cached.registry is not bundle.social.companions
        ):
            from .companion_commands import CompanionCommandService

            binding = self.hex_actor_binding
            self._companion_command_service = CompanionCommandService(
                runtime,
                bundle.social.npcs,
                bundle.social.companions,
                self.player_actor_id,
                physics_snapshot=binding.physics_snapshot,
            )
        return self._companion_command_service

    def enlist_companion(self, npc_id: str):
        return self.companion_command_service.enlist(npc_id)

    def command_companion(self, npc_id: str, command):
        return self.companion_command_service.command(npc_id, command)

    def advance_companions(self, delta_seconds: float):
        if self.hex_world_runtime is None:
            return ()
        moved = self.companion_command_service.tick(delta_seconds)
        separated = self._resolve_npc_body_overlaps()
        return tuple(sorted(set(moved) | set(separated)))

    def advance_npc_simulation(self, delta_seconds: float):
        """Advance all autonomous NPC systems in their canonical fixed-step order."""
        moved = set()
        for advance in (
            self.advance_npc_patrols,
            self.advance_npc_avoidance,
            self.advance_companions,
        ):
            moved.update(advance(delta_seconds))
        return tuple(sorted(moved))

    @property
    def npc_physics_bodies(self):
        """Return the active NPC body definitions for dynamic collision queries."""
        bundle = self._current_bundle()
        return {
            npc.npc_id: npc.physics_body
            for npc in bundle.social.npcs.all()
            if npc.physics_body is not None
        }

    @property
    def resource_node_hex_binding(self) -> ResourceNodeHexBindingService:
        """Resolve fixed resource-node placements through the active hex runtime."""
        bundle = self._current_bundle()
        world = bundle.session.worlds.get_active()
        if world is None:
            raise GameplayServiceError(
                "An active world is required for resource-node hex binding."
            )
        runtime = bundle.hex_world_runtime
        if runtime is None:
            raise GameplayServiceError(
                "The active session has no initialized hex world runtime."
            )
        try:
            return ResourceNodeHexBindingService(
                bundle.resource_nodes,
                runtime,
                WorldId(world.world_id),
            )
        except (TypeError, ValueError) as error:
            raise GameplayServiceError(
                f"Hex runtime is not bound to the active world: {error}"
            ) from error

    @property
    def market_hex_anchor(self) -> MarketHexAnchorService:
        """Resolve market positions from their existing NPC spatial anchors."""
        bundle = self._current_bundle()
        return MarketHexAnchorService(
            bundle.economy.market,
            self.npc_hex_binding,
        )

    @property
    def container_hex_binding(self) -> ContainerHexBindingService:
        """Resolve world-placed container bindings through canonical session ownership."""
        bundle = self._current_bundle()
        world = bundle.session.worlds.get_active()
        if world is None:
            raise GameplayServiceError(
                "An active world is required for container hex placement."
            )
        runtime = bundle.hex_world_runtime
        if runtime is None:
            raise GameplayServiceError(
                "The active session has no initialized hex world runtime."
            )
        try:
            return ContainerHexBindingService(
                bundle.containers,
                bundle.session.membership,
                runtime,
                WorldId(world.world_id),
            )
        except (TypeError, ValueError) as error:
            raise GameplayServiceError(
                f"Hex runtime is not bound to the active world: {error}"
            ) from error

    def register_character_factory(self, factory) -> None:
        self._character_factory = factory

    @staticmethod
    def _require_player_context_id(value: str | None, kind: str) -> str:
        if value is None:
            raise GameplayServiceError(
                f"Player {kind} ID has not been configured."
            )
        return value

    @property
    def player_actor_id(self) -> str:
        return self._require_player_context_id(self._player_actor_id, "actor")

    @property
    def player_inventory_id(self) -> str:
        return self._require_player_context_id(self._player_inventory_id, "inventory")

    @property
    def player_account_id(self) -> str:
        return self._require_player_context_id(self._player_account_id, "account")

    @property
    def player_character_id(self) -> str | None:
        """Return the character ID linked to the configured player actor."""
        actor = self.actor(self.player_actor_id)
        return actor.character_id if actor is not None else None

    def configure_player_context(
        self,
        actor_id: str,
        inventory_id: str,
        account_id: str | None = None,
    ) -> None:
        required_values = (actor_id, inventory_id)
        if any(not isinstance(value, str) or not value.strip() for value in required_values):
            raise ValueError("Player actor and inventory IDs must be non-empty strings.")
        if account_id is not None and (
            not isinstance(account_id, str) or not account_id.strip()
        ):
            raise ValueError("Player account ID must be a non-empty string when provided.")
        self._player_actor_id = actor_id
        self._player_inventory_id = inventory_id
        self._player_account_id = account_id

    def configure_consumable_effects(self, effects: dict[str, int]) -> None:
        if not isinstance(effects, dict):
            raise TypeError("Consumable effects must be a mapping.")
        validated = {}
        for resource_id, healing in effects.items():
            if not isinstance(resource_id, str) or not resource_id.strip():
                raise ValueError("Consumable resource IDs must be non-empty strings.")
            if isinstance(healing, bool) or not isinstance(healing, int) or healing < 0:
                raise ValueError("Consumable healing effects must be non-negative integers.")
            validated[resource_id] = healing
        self._consumable_effects = validated

    def collect(self, node_id: str, inventory_id: str, quantity: Quantity) -> None:
        """Atomically extract from an active-world node into a registered inventory."""
        bundle = self._current_bundle()
        world = bundle.session.worlds.get_active()
        if world is None:
            raise GameplayServiceError("An active world is required for collection.")
        inventory = self._inventory(bundle, inventory_id)
        node = bundle.resource_nodes.get(node_id)
        if node is None:
            raise KeyError(f"Resource node not found: {node_id}")
        if node.world_id != world.world_id:
            raise GameplayServiceError(
                f"Resource node {node_id} does not belong to the active world."
            )
        bundle.resource_nodes.extract(node_id, inventory, quantity)
        self._advance_quests("collect", node_id, quantity.value, self.player_actor_id, inventory_id)

    def action_cost(self, action_type: ActionType | str) -> int:
        """Return a fixed gameplay action's canonical cost in ticks."""
        return action_tick_cost(action_type).value

    def _complete_timed_action(self, action_type: ActionType, owner_id: str, callback):
        """Run an immediate gameplay operation through the canonical action runtime."""
        bundle = self._current_bundle()
        duration = action_tick_cost(action_type)
        action = bundle.simulation.actions.create(
            Identifier(owner_id),
            duration,
            context={"action_type": action_type.value},
        )
        bundle.simulation.actions.schedule(
            action.action_id,
            bundle.simulation.current_tick,
        )
        bundle.production_jobs.advance_by(duration)
        if action.state.value != "completed":
            raise GameplayServiceError(
                f"Timed action did not complete: {action.action_id}"
            )
        return callback()

    def recipes_state(self) -> tuple[RecipeView, ...]:
        """Return the active session's recipe catalog as a stable read-only view."""
        recipes = self._current_bundle().recipes.values()
        return tuple(
            RecipeView(
                recipe.recipe_id,
                recipe.inputs,
                recipe.outputs,
                recipe.processing_time,
                recipe.facility_type,
                recipe.required_capabilities,
                recipe.item_inputs,
                recipe.item_outputs,
                recipe.structure_part_bindings,
            )
            for recipe in sorted(recipes, key=lambda item: item.recipe_id)
        )

    def production_facility_for_recipe(
        self,
        recipe_id: str,
        facility_id: str | None = None,
    ) -> FacilityView | None:
        """Resolve a compatible facility without exposing its mutable aggregate.

        An explicitly selected facility is checked for existence, activity and
        recipe compatibility, preserving the production screen's prior
        selection behavior. Automatic selection additionally requires capacity.
        """
        bundle = self._current_bundle()
        recipe = self._recipe(bundle, recipe_id)
        facilities = bundle.facilities

        if facility_id is not None:
            facility = facilities.get(facility_id)
            if (
                facility is None
                or not facility.active
                or (
                    recipe.facility_type is not None
                    and recipe.facility_type != facility.facility_type
                )
                or not set(recipe.required_capabilities).issubset(
                    set(facility.capabilities)
                )
            ):
                return None
        else:
            facility = next(
                (
                    candidate
                    for candidate in sorted(
                        facilities.facilities(),
                        key=lambda item: item.facility_id,
                    )
                    if candidate.active
                    and (
                        recipe.facility_type is None
                        or recipe.facility_type == candidate.facility_type
                    )
                    and set(recipe.required_capabilities).issubset(
                        set(candidate.capabilities)
                    )
                    and candidate.capacity.reserved < candidate.capacity.capacity
                ),
                None,
            )
            if facility is None:
                return None

        return FacilityView(
            facility.facility_id,
            facility.facility_type,
            facility.active,
            tuple(facility.capabilities),
            facility.capacity.capacity,
            facility.capacity.reserved,
            tuple(facility.active_job_ids),
        )

    def start_production(
        self,
        recipe_id: str,
        inventory_id: str,
        facility_id: str,
    ):
        """Start one job through the existing facility and job managers."""
        bundle = self._current_bundle()
        self._require_active_world(bundle)
        recipe = self._recipe(bundle, recipe_id)
        inventory = self._inventory(bundle, inventory_id)
        facility = bundle.facilities.get(facility_id)
        if facility is None:
            raise KeyError(f"Production facility not found: {facility_id}")
        return facility.start(bundle.production_jobs, recipe, inventory)

    def start_chain(
        self,
        chain_id: str,
        stages: Iterable[GameplayChainStage | tuple[str, str, str]],
    ) -> ProductionChain:
        """Start an explicit-facility sequential chain using existing jobs."""
        bundle = self._current_bundle()
        self._require_active_world(bundle)
        if not isinstance(chain_id, str) or not chain_id.strip():
            raise ValueError("chain_id cannot be empty.")
        if chain_id in self._chains:
            raise ValueError(f"Gameplay chain already exists: {chain_id}")

        requests = tuple(self._normalize_stage(stage) for stage in stages)
        if not requests:
            raise ValueError("A gameplay chain must contain at least one stage.")
        normalized = tuple(
            ProductionChainStage(
                recipe=self._recipe(bundle, request.recipe_id),
                inventory=self._inventory(bundle, request.inventory_id),
                facility_id=request.facility_id,
            )
            for request in requests
        )
        chain = ProductionChain(
            bundle.production_jobs,
            normalized,
            chain_id=chain_id,
            facilities=bundle.facilities,
        )
        try:
            chain.start()
        except Exception:
            chain.dispose()
            raise
        self._chains[chain_id] = chain
        return chain

    def advance_to(self, target_tick: Tick | int):
        """Advance canonical simulation and dispatch production events."""
        bundle = self._current_bundle()
        self._require_active_world(bundle)
        return bundle.production_jobs.advance_to(target_tick)

    def advance_by(self, delta: Tick | int):
        bundle = self._current_bundle()
        self._require_active_world(bundle)
        return bundle.production_jobs.advance_by(delta)

    def advance_game_time(self, delta: Tick | int):
        """Advance shared game time only while at least one timed activity remains."""
        bundle = self._current_bundle()
        self._require_active_world(bundle)
        amount = delta if isinstance(delta, Tick) else Tick(delta)
        if amount.value < 0:
            raise ValueError("Game-time delta cannot be negative.")

        manager = bundle.actor_activities
        if amount.value == 0 or not manager.has_running_activities:
            return ()

        target = bundle.simulation.current_tick + amount
        emitted = []
        while (
            manager.has_running_activities
            and bundle.simulation.current_tick < target
        ):
            current = bundle.simulation.current_tick
            boundary = manager.next_completion_tick
            next_tick = (
                target
                if boundary is None or boundary > target
                else boundary
            )
            if next_tick <= current:
                # Process zero-duration/overdue work at the current boundary.
                emitted.extend(self.advance_to(current))
                manager.advance_to(current)
                if manager.has_running_activities:
                    raise GameplayServiceError(
                        "A running activity has no future completion progress."
                    )
                break
            emitted.extend(self.advance_to(next_tick))
            manager.advance_to(next_tick)
            if next_tick == target or not manager.has_running_activities:
                break
        return tuple(emitted)

    def save(self, path):
        return self._application.save(path)

    def load(self, path):
        previous_bundle = self._bundle
        result = self._application.load(path)
        if result is not previous_bundle:
            self._reset_session_runtime_state()
        self._bundle = result
        result.actor_activities.bind_gameplay_service(self)
        self._rebind_content_quests()
        if self._quest_graph_definition is not None:
            self.register_quest_graph(self._quest_graph_definition)
        return result

    def _rebind_content_quests(self) -> None:
        quest_log = self._current_bundle().quest_log
        for attribute in (
            "available_forest_quest",
            "carpenter_quest",
            "inn_quest",
            "blacksmith_quest",
            "caravan_quest",
        ):
            current = getattr(self, attribute, None)
            quest_id = getattr(current, "quest_id", None)
            if quest_id is None:
                continue
            restored = quest_log.get(quest_id)
            if restored is not None:
                setattr(self, attribute, restored)
                if attribute in ("carpenter_quest", "inn_quest", "caravan_quest"):
                    self._quest_reward_accounts.setdefault(quest_id, self.player_account_id)
                    self._quest_reward_inventories.setdefault(quest_id, self.player_inventory_id)

    def register_actor(self, actor_id: str, role: str, world_id: str | None = None, active: bool = True, character_id: str | None = None, inventory_id: str | None = None) -> ActorView:
        bundle = self._current_bundle()
        target_world = world_id
        if target_world is None:
            world = bundle.session.worlds.get_active()
            if world is None:
                raise GameplayServiceError("An active world is required to register an actor.")
            target_world = world.world_id
        character = None
        if character_id is not None:
            character = bundle.characters.get(character_id)
            if character is None:
                raise KeyError(f"Character not found: {character_id}")
            if character.actor_id is not None and character.actor_id != actor_id:
                raise ValueError(
                    f"Character already references another actor: {character_id}"
                )
        if inventory_id is not None:
            self._inventory(bundle, inventory_id)
        actor = WorldActor(actor_id, target_world, role, active, inventory_id=inventory_id)
        bundle.actors.add(actor)
        if character is not None:
            bundle.actors.bind_character(actor_id, character)
        bundle.validate()
        return actor.view()

    def bind_actor_inventory(self, actor_id: str, inventory_id: str) -> ActorView:
        """Bind one registered inventory to an actor for possession checks."""
        bundle = self._current_bundle()
        self._inventory(bundle, inventory_id)
        bundle.actors.bind_inventory(actor_id, inventory_id)
        bundle.validate()
        return bundle.actors.get(actor_id)

    def bind_actor_character(self, actor_id: str, character_id: str) -> ActorView:
        """Bind an existing actor and character while checking both sides."""
        bundle = self._current_bundle()
        character = bundle.characters.get(character_id)
        if character is None:
            raise KeyError(f"Character not found: {character_id}")
        bundle.actors.bind_character(actor_id, character)
        bundle.validate()
        return bundle.actors.get(actor_id)

    def register_container_definition(self, definition: ContainerDefinition) -> ContainerDefinition:
        """Register one immutable content definition in the active session."""
        if not isinstance(definition, ContainerDefinition):
            raise TypeError("definition must be ContainerDefinition.")
        return self._current_bundle().containers.register_definition(definition)

    def register_container(self, instance: ContainerInstance, inventory: Inventory | None = None) -> ContainerInstance:
        """Attach a container capability to an existing Core item entity."""
        bundle = self._current_bundle()
        if not isinstance(instance, ContainerInstance):
            raise TypeError("instance must be ContainerInstance.")
        entity = bundle.session.entities.get(instance.entity_id)
        if entity is None:
            raise KeyError(f"Entity not found: {instance.entity_id}")
        if entity.entity_type != EntityType.ESYA:
            raise GameplayServiceError("A container capability can only be attached to an ESYA entity.")
        if inventory is not None and (
            any(inventory is existing for existing in bundle.inventories.values())
            or any(inventory is existing for existing in bundle.containers.all_inventories())
        ):
            raise GameplayServiceError("A container must own an independent Inventory.")
        return bundle.containers.register(instance, inventory)

    def container_state(self, container_id: str) -> ContainerView:
        """Return a read-only projection of a container and its contents."""
        bundle = self._current_bundle()
        instance = bundle.containers.get(container_id)
        if instance is None:
            raise KeyError(f"Container not found: {container_id}")
        definition = bundle.containers.definition(instance.definition_id)
        inventory = bundle.containers.inventory(container_id)
        usage = bundle.containers.usage(container_id)
        return ContainerView(
            instance.container_id, instance.entity_id, instance.definition_id,
            definition.name, inventory.item_snapshot(),
            tuple((resource.value, quantity.value, quantity.unit.value)
                  for resource, quantity in inventory.snapshot()),
            usage.weight_kg, usage.slots, usage.volume_liters,
            instance.durability, instance.broken,
            bundle.containers.inventory_custody(container_id),
            definition.max_contents_weight_kg,
            definition.max_slots,
            definition.max_contents_volume_liters,
        )

    def container_for_entity(self, entity_id: str) -> str | None:
        """Return the container instance attached to a Core entity."""
        instance = self._current_bundle().containers.for_entity(entity_id)
        return instance.container_id if instance is not None else None

    def container_lock_state(self, container_id: str) -> LockView | None:
        """Return lock status for a container without exposing its contents."""
        bundle = self._current_bundle()
        container = bundle.containers.get(container_id)
        if container is None:
            raise KeyError(f"Container not found: {container_id}")
        lock = bundle.locks.for_entity(container.entity_id)
        return self.lock_state(lock.lock_id) if lock is not None else None

    def register_lockpick_profile(self, profile: LockpickProfile) -> LockpickProfile:
        return self._current_bundle().locks.register_lockpick_profile(profile)

    def register_force_profile(self, profile: ForceProfile) -> ForceProfile:
        return self._current_bundle().locks.register_force_profile(profile)

    def register_lock_definition(self, definition: LockDefinition) -> LockDefinition:
        return self._current_bundle().locks.register_lock_definition(definition)

    def register_key_definition(self, definition: KeyDefinition) -> KeyDefinition:
        return self._current_bundle().locks.register_key_definition(definition)

    def register_lock(self, instance: LockInstance) -> LockInstance:
        """Attach a lock capability to an existing Core entity without changing its type."""
        bundle = self._current_bundle()
        if not isinstance(instance, LockInstance):
            raise TypeError("instance must be LockInstance.")
        if bundle.session.entities.get(instance.entity_id) is None:
            raise KeyError(f"Entity not found: {instance.entity_id}")
        return bundle.locks.register(instance)

    def lock_state(self, lock_id: str) -> LockView:
        bundle = self._current_bundle()
        instance = bundle.locks.get(lock_id)
        if instance is None:
            raise KeyError(f"Lock not found: {lock_id}")
        definition = bundle.locks.definition(instance.definition_id)
        lockpick = bundle.locks.lockpick_profile(definition.lockpick_profile_id) if definition.lockpick_profile_id else None
        force = bundle.locks.force_profile(definition.force_profile_id) if definition.force_profile_id else None
        return LockView(
            instance.lock_id, instance.entity_id, instance.definition_id,
            definition.name, instance.locked, instance.jammed, instance.broken,
            definition.required_key_id, definition.lockpick_profile_id,
            definition.force_profile_id,
            lockpick.difficulty_class if lockpick else None,
            lockpick.allowed_tool_tags if lockpick else (),
            lockpick.require_tool if lockpick else False,
            lockpick.minimum_skill if lockpick else 0,
            force.difficulty_class if force else None,
            force.required_tool_tags if force else (),
            force.minimum_strength if force else 0,
        )

    def bind_key_owner(self, key_id: str, actor_id: str) -> None:
        bundle = self._current_bundle()
        if bundle.actors.get(actor_id) is None:
            raise KeyError(f"Actor not found: {actor_id}")
        bundle.locks.bind_key_owner(key_id, actor_id)

    def unlock_with_key(
        self, actor_id: str, inventory_id: str, lock_id: str, key_id: str
    ) -> bool:
        """Unlock only when the exact key item is present in the supplied actor inventory."""
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        inventory = self._inventory_for_actor(bundle, actor_id, inventory_id)
        if inventory.item_quantity(key_id) < 1:
            return False
        return bundle.locks.unlock_with_key(
            lock_id, key_id, actor_id, key_available=True
        )

    def resolve_lockpick(self, actor_id: str, inventory_id: str, lock_id: str, *, tool_item_id: str | None = None) -> LockAttemptResult:
        """Roll a d20 lockpicking check using the actor skill and carried tools."""
        from core.dice import zar_at
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        character = self._character_for_actor(bundle, actor_id)
        inventory = self._inventory_for_actor(bundle, actor_id, inventory_id)
        instance = bundle.locks.get(lock_id)
        if instance is None:
            raise KeyError(f"Lock not found: {lock_id}")
        definition = bundle.locks.definition(instance.definition_id)
        profile = bundle.locks.lockpick_profile(definition.lockpick_profile_id) if definition.lockpick_profile_id else None
        if profile is None:
            return LockAttemptResult("lockpick", None, 0, None, None, False, False, "Bu kilit maymuncukla açılamaz.")
        dexterity_score = character.attributes.get("dexterity")
        dexterity_modifier = character.attributes.modifier("dexterity")
        tool_tags = self._carried_tool_tags(bundle, inventory, tool_item_id)
        if dexterity_score < 2:
            return LockAttemptResult("lockpick", None, dexterity_modifier, profile.difficulty_class, None, False, False, "Çeviklik seviyesi maymuncuk kullanmak için yetersiz (en az 2 olmalı).")
        if profile.require_skill and dexterity_score < profile.minimum_skill:
            return LockAttemptResult("lockpick", None, dexterity_modifier, profile.difficulty_class, None, False, False, "Bu kilit için çeviklik seviyesi yetersiz.")
        if not set(tool_tags).intersection(profile.allowed_tool_tags):
            return LockAttemptResult("lockpick", None, dexterity_modifier, profile.difficulty_class, None, False, False, "Maymuncuk aleti envanterde bulunamadı.")
        roll = zar_at(20)
        total = roll + dexterity_modifier
        success = total >= profile.difficulty_class
        bundle.locks.attempt_lockpick(lock_id, skill=dexterity_score, tool_tags=tool_tags, success=success)
        message = "Kilit başarıyla açıldı." if success else "Maymuncuk denemesi başarısız."
        return LockAttemptResult("lockpick", roll, dexterity_modifier, profile.difficulty_class, total, success, True, message)

    def attempt_lockpick(self, actor_id: str, inventory_id: str, lock_id: str, *, tool_item_id: str | None = None) -> bool:
        return self.resolve_lockpick(actor_id, inventory_id, lock_id, tool_item_id=tool_item_id).success

    def resolve_force_lock(self, actor_id: str, inventory_id: str, lock_id: str, *, tool_item_id: str | None = None) -> LockAttemptResult:
        """Roll a d20 forced-opening check using the actor strength modifier."""
        from core.dice import zar_at
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        character = self._character_for_actor(bundle, actor_id)
        inventory = self._inventory_for_actor(bundle, actor_id, inventory_id)
        instance = bundle.locks.get(lock_id)
        if instance is None:
            raise KeyError(f"Lock not found: {lock_id}")
        definition = bundle.locks.definition(instance.definition_id)
        profile = bundle.locks.force_profile(definition.force_profile_id) if definition.force_profile_id else None
        if profile is None or not profile.allowed:
            return LockAttemptResult("force", None, 0, None, None, False, False, "Bu kilit zorlanarak açılamaz.")
        strength_score = character.attributes.get("strength")
        modifier = character.attributes.modifier("strength")
        tool_tags = self._carried_tool_tags(bundle, inventory, tool_item_id)
        if strength_score < profile.minimum_strength:
            return LockAttemptResult("force", None, modifier, profile.difficulty_class, None, False, False, "Karakterin gücü bu kilidi zorlamak için yetersiz.")
        if profile.required_tool_tags and not set(tool_tags).intersection(profile.required_tool_tags):
            return LockAttemptResult("force", None, modifier, profile.difficulty_class, None, False, False, "Gerekli zorlama aleti envanterde bulunamadı.")
        roll = zar_at(20)
        total = roll + modifier
        success = roll == 20 or (roll != 1 and total >= profile.difficulty_class)
        bundle.locks.attempt_force(lock_id, strength=strength_score, tool_tags=tool_tags, success=success)
        message = "Kilit zorlanarak açıldı." if success else "Zorlama denemesi başarısız."
        return LockAttemptResult("force", roll, modifier, profile.difficulty_class, total, success, True, message)

    def attempt_force_lock(self, actor_id: str, inventory_id: str, lock_id: str, *, tool_item_id: str | None = None) -> bool:
        return self.resolve_force_lock(actor_id, inventory_id, lock_id, tool_item_id=tool_item_id).success
    @staticmethod
    def _inventory_for_actor(bundle, actor_id: str, inventory_id: str) -> Inventory:
        actor = bundle.actors.get(actor_id)
        if actor is None:
            raise KeyError(f"Actor not found: {actor_id}")
        if actor.inventory_id is None:
            raise GameplayServiceError(
                f"Actor has no bound inventory for possession checks: {actor_id}"
            )
        if actor.inventory_id != inventory_id:
            raise GameplayServiceError(
                f"Inventory {inventory_id} does not belong to actor {actor_id}."
            )
        return GameplayService._inventory(bundle, inventory_id)

    @staticmethod
    def _character_for_actor(bundle, actor_id: str):
        actor = bundle.actors.get(actor_id)
        if actor is None:
            raise KeyError(f"Actor not found: {actor_id}")
        if actor.character_id is None:
            raise GameplayServiceError(
                f"Actor has no registered character for character-based checks: {actor_id}"
            )
        character = bundle.characters.get(actor.character_id)
        if character is None:
            raise GameplayServiceError(
                f"Actor character is not registered: {actor.character_id}"
            )
        return character

    @staticmethod
    def _carried_tool_tags(bundle, inventory, tool_item_id: str | None) -> tuple[str, ...]:
        if tool_item_id is None:
            return ()
        if inventory.item_quantity(tool_item_id) < 1:
            return ()
        item = bundle.items.get(tool_item_id)
        if item is None:
            raise KeyError(f"Item definition not found: {tool_item_id}")
        return item.tags

    def open_container(self, actor_id: str, inventory_id: str, container_id: str) -> ContainerView:
        """Expose container contents only after its attached lock has been opened."""
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        self._inventory_for_actor(bundle, actor_id, inventory_id)
        container = bundle.containers.get(container_id)
        if container is None:
            raise KeyError(f"Container not found: {container_id}")
        if bundle.hex_world_runtime is not None:
            actor_position = bundle.hex_world_runtime.entity(actor_id).position
            container_position = bundle.hex_world_runtime.entity(
                container.entity_id,
            ).position
            distance = (
                abs(actor_position.cell.q - container_position.cell.q)
                + abs(actor_position.cell.r - container_position.cell.r)
                + abs(
                    actor_position.cell.q + actor_position.cell.r
                    - container_position.cell.q - container_position.cell.r
                )
            ) // 2
            if (
                actor_position.map_id != container_position.map_id
                or distance > 1
            ):
                raise GameplayServiceError(
                    "Sandığı açmak için yanına yaklaşmalısın."
                )
        lock = bundle.locks.for_entity(container.entity_id)
        if lock is not None and (lock.locked or lock.jammed):
            raise GameplayServiceError("Container is not accessible while its lock is locked, jammed, or broken.")
        return self.container_state(container_id)

    def register_gameplay_placements(
        self, catalog: GameplayPlacementCatalog,
    ) -> tuple[HexMovableEntity, ...]:
        """Register a validated package placement set as one rollback-safe batch."""
        if not isinstance(catalog, GameplayPlacementCatalog):
            raise TypeError("catalog must be a GameplayPlacementCatalog.")
        bundle = self._current_bundle()
        runtime = bundle.hex_world_runtime
        if runtime is None:
            raise GameplayServiceError(
                "Hex runtime is required to register gameplay placements."
            )

        registered: list[tuple[str, str, HexMovableEntity]] = []
        try:
            for placement in catalog.placements:
                if placement.kind == "npc":
                    entity = self.npc_hex_binding.register_spatial(
                        placement.domain_id,
                        placement.position,
                        blocks_movement=placement.blocks_movement,
                        blocks_occupancy=placement.blocks_occupancy,
                    )
                elif placement.kind == "resource_node":
                    entity = self.resource_node_hex_binding.register_spatial(
                        placement.domain_id,
                        placement.position,
                    )
                elif placement.kind == "container":
                    entity = self.container_hex_binding.register_spatial(
                        placement.domain_id,
                        placement.position,
                        blocks_movement=placement.blocks_movement,
                        blocks_occupancy=placement.blocks_occupancy,
                    )
                else:
                    raise GameplayServiceError(
                        f"Unsupported gameplay placement kind: {placement.kind}"
                    )
                registered.append((placement.kind, placement.domain_id, entity))

            bundle.validate()
            return tuple(entity for _, _, entity in registered)
        except Exception:
            for kind, domain_id, _entity in reversed(registered):
                if kind == "npc":
                    self.npc_hex_binding.unregister_spatial(domain_id)
                elif kind == "resource_node":
                    self.resource_node_hex_binding.unregister_spatial(domain_id)
                else:
                    self.container_hex_binding.unregister_spatial(domain_id)
            raise

    def carry_container(self, container_id: str, inventory_id: str) -> None:
        """Assign a unique container instance to a registered character/NPC inventory."""
        bundle = self._current_bundle()
        self._inventory(bundle, inventory_id)
        instance = bundle.containers.get(container_id)
        if instance is None:
            raise KeyError(f"Container not found: {container_id}")
        if bundle.hex_world_runtime is None:
            bundle.containers.set_inventory_custody(container_id, inventory_id)
            try:
                bundle.validate()
            except Exception:
                bundle.containers.clear_inventory_custody(container_id, inventory_id)
                raise
            return
        self.container_hex_binding.carry(
            container_id, inventory_id, validate=bundle.validate,
        )

    def transfer_container_custody(self, container_id: str, source_inventory_id: str,
                                   target_inventory_id: str) -> None:
        """Transfer a unique container instance between registered inventories."""
        bundle = self._current_bundle()
        self._inventory(bundle, source_inventory_id)
        self._inventory(bundle, target_inventory_id)
        bundle.containers.clear_inventory_custody(container_id, source_inventory_id)
        try:
            bundle.containers.set_inventory_custody(container_id, target_inventory_id)
            bundle.validate()
        except Exception:
            if bundle.containers.inventory_custody(container_id) == target_inventory_id:
                bundle.containers.clear_inventory_custody(container_id, target_inventory_id)
            if bundle.containers.inventory_custody(container_id) is None:
                bundle.containers.set_inventory_custody(container_id, source_inventory_id)
            raise

    def place_container_from_inventory(
        self,
        container_id: str,
        inventory_id: str,
        position: EntityPosition,
        *,
        blocks_movement: bool,
        blocks_occupancy: bool,
    ):
        """Drop a carried container at an explicit authoritative hex position."""
        bundle = self._current_bundle()
        if bundle.hex_world_runtime is None:
            raise GameplayServiceError(
                "Hex runtime is required to place a container in the world."
            )
        self._inventory(bundle, inventory_id)
        return self.container_hex_binding.place_from_inventory(
            container_id,
            inventory_id,
            position,
            blocks_movement=blocks_movement,
            blocks_occupancy=blocks_occupancy,
            validate=bundle.validate,
        )

    def release_nested_container(
        self,
        child_id: str,
        position: EntityPosition,
        *,
        blocks_movement: bool,
        blocks_occupancy: bool,
    ):
        """Release a nested container into an explicit authoritative hex position."""
        bundle = self._current_bundle()
        if bundle.hex_world_runtime is None:
            raise GameplayServiceError(
                "Hex runtime is required to place a released container in the world."
            )
        return self.container_hex_binding.release_to_world(
            child_id,
            position,
            blocks_movement=blocks_movement,
            blocks_occupancy=blocks_occupancy,
            validate=bundle.validate,
        )

    def contain_container(self, parent_id: str, child_id: str) -> ContainerInstance:
        """Nest a container after removing its authoritative world placement."""
        bundle = self._current_bundle()
        if bundle.hex_world_runtime is None:
            result = bundle.containers.contain(parent_id, child_id)
            try:
                bundle.validate()
            except Exception:
                bundle.containers.release(child_id)
                raise
            return result
        return self.container_hex_binding.contain(
            parent_id, child_id, validate=bundle.validate,
        )

    def transfer_actor_item_to_container(
        self, actor_id: str, source_inventory_id: str, container_id: str,
        item_id: str, quantity: int = 1,
    ) -> None:
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        self._inventory_for_actor(bundle, actor_id, source_inventory_id)
        self.transfer_item_to_container(source_inventory_id, container_id, item_id, quantity)

    def transfer_actor_item_from_container(
        self, actor_id: str, target_inventory_id: str, container_id: str,
        item_id: str, quantity: int = 1,
    ) -> None:
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        self._inventory_for_actor(bundle, actor_id, target_inventory_id)
        self.transfer_item_from_container(container_id, target_inventory_id, item_id, quantity)

    def transfer_item_to_container(self, source_inventory_id: str, container_id: str,
                                   item_id: str, quantity: int = 1) -> None:
        """Atomically transfer item quantity from a registered inventory into a container."""
        bundle = self._current_bundle()
        source = self._inventory(bundle, source_inventory_id)
        target = bundle.containers.inventory(container_id)
        Inventory._validate_item(item_id, quantity)
        if source.item_quantity(item_id) < quantity:
            raise ValueError("Insufficient item stock in source inventory.")
        source_before, target_before = source.item_snapshot(), target.item_snapshot()
        try:
            source.remove_item(item_id, quantity)
            bundle.containers.add_item(container_id, item_id, quantity)
        except Exception:
            source._restore_item_snapshot(source_before)
            target._restore_item_snapshot(target_before)
            raise

    def transfer_item_from_container(self, container_id: str, target_inventory_id: str,
                                     item_id: str, quantity: int = 1) -> None:
        """Atomically transfer item quantity from a container into a registered inventory."""
        bundle = self._current_bundle()
        source = bundle.containers.inventory(container_id)
        target = self._inventory(bundle, target_inventory_id)
        Inventory._validate_item(item_id, quantity)
        if source.item_quantity(item_id) < quantity:
            raise ValueError("Insufficient item stock in container.")
        source_before, target_before = source.item_snapshot(), target.item_snapshot()
        try:
            source.remove_item(item_id, quantity)
            target.add_item(item_id, quantity)
        except Exception:
            source._restore_item_snapshot(source_before)
            target._restore_item_snapshot(target_before)
            raise

    def transfer_resource_to_container(self, source_inventory_id: str, container_id: str,
                                       resource_type: ResourceType, quantity: Quantity) -> None:
        """Atomically transfer resource stock into a container."""
        bundle = self._current_bundle()
        source = self._inventory(bundle, source_inventory_id)
        target = bundle.containers.inventory(container_id)
        if not isinstance(resource_type, ResourceType) or not isinstance(quantity, Quantity):
            raise TypeError("resource_type and quantity must be ResourceType and Quantity.")
        current = source.get(resource_type)
        if current is None or current.unit != quantity.unit or current.value < quantity.value:
            raise ValueError("Insufficient or incompatible resource stock in source inventory.")
        source_before, target_before = source.snapshot(), target.snapshot()
        try:
            source.remove(resource_type, quantity)
            bundle.containers.add_resource(container_id, resource_type, quantity)
        except Exception:
            source._restore_snapshot(source_before)
            target._restore_snapshot(target_before)
            raise

    def transfer_resource_from_container(self, container_id: str, target_inventory_id: str,
                                         resource_type: ResourceType, quantity: Quantity) -> None:
        """Atomically transfer resource stock from a container into a registered inventory."""
        bundle = self._current_bundle()
        source = bundle.containers.inventory(container_id)
        target = self._inventory(bundle, target_inventory_id)
        if not isinstance(resource_type, ResourceType) or not isinstance(quantity, Quantity):
            raise TypeError("resource_type and quantity must be ResourceType and Quantity.")
        current = source.get(resource_type)
        if current is None or current.unit != quantity.unit or current.value < quantity.value:
            raise ValueError("Insufficient or incompatible resource stock in container.")
        source_before, target_before = source.snapshot(), target.snapshot()
        try:
            source.remove(resource_type, quantity)
            target.add(resource_type, quantity)
        except Exception:
            source._restore_snapshot(source_before)
            target._restore_snapshot(target_before)
            raise


    def actor(self, actor_id: str) -> ActorView | None:
        return self._current_bundle().actors.get(actor_id)

    def actor_character(self, actor_id: str):
        """Return the character aggregate linked to an actor."""
        bundle = self._current_bundle()
        actor = bundle.actors.get(actor_id)
        if actor is None or actor.character_id is None:
            return None
        return bundle.characters.get(actor.character_id)

    def actor_stats(self, actor_id: str) -> dict[str, object] | None:
        """Read character stats through the actor relationship."""
        character = self.actor_character(actor_id)
        if character is None:
            return None
        return {
            "character_id": character.character_id,
            "name": character.name,
            "age": character.age,
            "attributes": character.attributes.to_dict(),
            "modifiers": {
                attribute: character.attributes.modifier(attribute)
                for attribute in character.attributes.to_dict()
            },
            "skills": character.skills.to_dict(),
            "level": character.progression.level,
            "experience": character.progression.experience,
            "experience_to_next_level": character.progression.experience_to_next_level,
            "unspent_points": character.progression.unspent_points,
            "current_hit_points": character.current_hit_points,
            "max_hit_points": character.max_hit_points,
            "attack_bonus": character.attack_bonus,
            "defense_bonus": character.defense_bonus,
            "initiative_bonus": character.initiative_bonus,
            "weapon_damage": character.weapon_damage,
            "equipment": character.equipment.snapshot(),
        }

    def item(self, item_id: str) -> ItemDefinition | None:
        return self._current_bundle().items.get(item_id)

    def equipment(self, actor_id: str) -> dict[str, str]:
        character = self.actor_character(actor_id)
        if character is None:
            raise GameplayServiceError("Actor must be linked to a character.")
        return character.equipment.snapshot()

    def equip_item(self, actor_id: str, inventory_id: str, item_id: str):
        """Equip one catalog item, returning the replaced item to the inventory."""
        bundle = self._current_bundle()
        character = self.actor_character(actor_id)
        if character is None:
            raise GameplayServiceError("Actor must be linked to a character.")
        item = bundle.items.get(item_id)
        if item is None:
            raise KeyError(f"Item not found: {item_id}")
        inventory = self._inventory(bundle, inventory_id)
        if inventory.item_quantity(item_id) < 1:
            raise ValueError(f"Item is not in inventory: {item_id}")

        def equip():
            previous = character.equip(item)
            inventory.remove_item(item_id)
            if previous is not None:
                inventory.add_item(previous)
            character.current_hit_points = min(
                character.max_hit_points,
                character.current_hit_points,
            )
            return character.equipment.snapshot()

        return self._complete_timed_action(ActionType.INTERACT, actor_id, equip)

    def unequip_item(self, actor_id: str, inventory_id: str, slot: EquipmentSlot | str):
        bundle = self._current_bundle()
        character = self.actor_character(actor_id)
        if character is None:
            raise GameplayServiceError("Actor must be linked to a character.")
        inventory = self._inventory(bundle, inventory_id)

        def unequip():
            item_id = character.unequip(slot)
            if item_id is None:
                raise ValueError(f"No item equipped in slot: {slot}")
            inventory.add_item(item_id)
            return item_id

        return self._complete_timed_action(ActionType.INTERACT, actor_id, unequip)

    def set_actor_active(self, actor_id: str, active: bool) -> ActorView:
        bundle = self._current_bundle()
        bundle.actors.set_active(actor_id, active)
        return bundle.actors.get(actor_id)

    def start_gathering(
        self,
        actor_id: str,
        node_id: str,
        inventory_id: str,
        quantity: Quantity,
        activity_id: str | None = None,
    ) -> ActivityView:
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        result = bundle.actor_activities.start_gathering(
            activity_id, actor_id, node_id, inventory_id, quantity, self,
        )
        return result

    def start_gathering_one(
        self, actor_id: str, node_id: str, inventory_id: str,
    ) -> ActivityView:
        """Start the smallest valid gather action for a world-selected node."""
        node = self._current_bundle().resource_nodes.get(node_id)
        if node is None:
            raise KeyError(f"Resource node not found: {node_id}")
        if node.quantity.value < 1:
            raise GameplayServiceError("Resource node has no remaining quantity.")
        runtime = self.hex_world_runtime
        if runtime is not None:
            actor_position = runtime.entity(actor_id).position
            node_position = runtime.entity(node_id).position
            distance = (
                abs(actor_position.cell.q - node_position.cell.q)
                + abs(actor_position.cell.r - node_position.cell.r)
                + abs(
                    actor_position.cell.q + actor_position.cell.r
                    - node_position.cell.q - node_position.cell.r
                )
            ) // 2
            if actor_position.map_id != node_position.map_id or distance > 1:
                raise GameplayServiceError(
                    "Kaynak toplamak için yanına yaklaşmalısın."
                )
        return self.start_gathering(
            actor_id, node_id, inventory_id, Quantity(1, node.quantity.unit),
        )

    def gathering_duration(self, actor_id: str, node_id: str | None = None) -> int:
        """Resolve the exact tick duration configured on a resource node.

        When node_id is omitted, an already-running gathering activity supplies
        its target. This keeps UI duration labels aligned with the started action.
        """
        bundle = self._current_bundle()
        if node_id is None:
            activity = bundle.actor_activities.get(
                bundle.actors.get(actor_id).activity_id
            ) if bundle.actors.get(actor_id) is not None and bundle.actors.get(actor_id).activity_id else None
            if activity is None or activity.activity_type != "gather":
                raise GameplayServiceError(
                    "A resource node is required to resolve gathering duration."
                )
            node_id = activity.target_id
        node = bundle.resource_nodes.get(node_id)
        if node is None:
            raise KeyError(f"Resource node not found: {node_id}")
        return node.gathering_duration_ticks.value

    def start_actor_production(
        self,
        actor_id: str,
        recipe_id: str,
        inventory_id: str,
        facility_id: str,
        activity_id: str | None = None,
    ) -> ActivityView:
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        return bundle.actor_activities.start_production(
            activity_id, actor_id, recipe_id, inventory_id, facility_id, self,
        )

    def cancel_activity(self, activity_id: str, reason: str = "cancelled") -> ActivityView:
        return self._current_bundle().actor_activities.cancel(activity_id, reason)

    def activity(self, activity_id: str) -> ActivityView | None:
        return self._current_bundle().actor_activities.get(activity_id)

    def actor_activity(self, actor_id: str) -> ActivityView | None:
        actor = self._current_bundle().actors.get(actor_id)
        if actor is None or actor.activity_id is None:
            return None
        return self.activity(actor.activity_id)

    def inventory(self, inventory_id: str) -> InventoryView:
        bundle = self._current_bundle()
        inventory = self._inventory(bundle, inventory_id)
        return InventoryView(
            inventory_id,
            tuple((resource.value, quantity.value, quantity.unit.value)
                  for resource, quantity in inventory.snapshot()),
            inventory.item_snapshot(),
            inventory.total_weight(bundle.items),
        )

    def consume_item(self, actor_id: str, inventory_id: str, resource_id: str) -> int:
        """Consume one item and apply its supported character effect."""
        bundle = self._current_bundle()
        character = self.actor_character(actor_id)
        if character is None:
            raise GameplayServiceError("Actor must be linked to a character to consume items.")
        resource = ResourceType(resource_id)
        healing = self._consumable_effects.get(resource.value)
        if healing is None:
            raise GameplayServiceError(f"Resource is not consumable: {resource_id}")
        inventory = self._inventory(bundle, inventory_id)
        return self._complete_timed_action(
            ActionType.CONSUME_ITEM,
            actor_id,
            lambda: self._consume_and_apply(
                inventory, resource, character, healing,
            ),
        )

    @staticmethod
    def _consume_and_apply(inventory, resource, character, healing: int) -> int:
        inventory.remove(resource, Quantity(1, ResourceUnit.ITEM))
        character.current_hit_points = min(
            character.max_hit_points,
            character.current_hit_points + healing,
        )
        return character.current_hit_points

    def balance(self, account_id: str, currency_id: str) -> Money:
        bundle = self._current_bundle()
        return bundle.economy.ledger.balance(account_id, Currency(currency_id))

    def credit(self, account_id: str, currency_id: str, amount: int) -> Money:
        bundle = self._current_bundle()
        bundle.economy.ledger.credit(account_id, Money(amount, Currency(currency_id)), "application credit")
        return self.balance(account_id, currency_id)

    def exchange_currency(
        self, account_id: str, source_currency_id: str,
        target_currency_id: str, amount: int,
    ) -> Money:
        """Exchange an exact amount of one coin denomination for another."""
        bundle = self._current_bundle()
        source = Money(amount, Currency(source_currency_id))
        return bundle.economy.exchange_currency(
            account_id, source, Currency(target_currency_id),
        )

    def publish_offer(
        self, offer_id: str, seller_id: str, seller_inventory_id: str,
        resource_type: ResourceType, quantity: int, unit_price: Money, expires_at: int | None = None,
        market_id: str = "default",
    ) -> MarketOffer:
        bundle = self._current_bundle()
        self._inventory(bundle, seller_inventory_id)
        if not isinstance(resource_type, ResourceType):
            raise TypeError("resource_type must be ResourceType.")
        stock = bundle.inventories[seller_inventory_id].get(resource_type)
        reserved = bundle.economy.market.reserved_quantity(seller_inventory_id, resource_type)
        if stock is None or stock.value - reserved < quantity:
            raise GameplayServiceError("Seller inventory cannot reserve the offered quantity.")
        offer = MarketOffer(offer_id, seller_id, resource_type, quantity, unit_price, seller_inventory_id, expires_at, market_id)
        bundle.economy.market.publish(offer)
        return offer

    def register_merchant(self, merchant: Merchant) -> Merchant:
        return self._current_bundle().economy.register_merchant(merchant)

    def buy_offer(
        self,
        offer_id: str,
        buyer_actor_id: str,
        buyer_inventory_id: str,
        quantity: int | None = None,
        *,
        buyer_account_id: str | None = None,
    ):
        """Buy as an actor, storing goods in an inventory and charging an account."""
        buyer_account_id = buyer_actor_id if buyer_account_id is None else buyer_account_id
        bundle = self._current_bundle()
        offer = bundle.economy.market.get(offer_id)
        if offer is None:
            raise KeyError(f"Market offer not found: {offer_id}")
        if offer.inventory_id is None:
            raise GameplayServiceError("Market offer has no seller inventory.")
        profile = bundle.economy.market.profile(offer.market_id)
        if profile is not None:
            self._require_actor_in_active_world(bundle, buyer_actor_id)
        buyer_inventory = self._inventory(bundle, buyer_inventory_id)
        seller_inventory = self._inventory(bundle, offer.inventory_id)
        stock = seller_inventory.get(offer.resource_type)
        if stock is None:
            raise GameplayServiceError("Seller inventory does not contain the offered resource.")
        purchased = offer.quantity if quantity is None else quantity
        if isinstance(purchased, bool) or not isinstance(purchased, int) or purchased <= 0 or purchased > offer.quantity:
            raise GameplayServiceError("Purchase quantity is invalid for this offer.")
        def execute_trade():
            trade = TradeService(bundle.economy.ledger).execute(
                buyer_account_id, offer.seller_id, buyer_inventory, seller_inventory,
                offer.resource_type,
                Quantity(purchased, stock.unit),
                offer.unit_price,
            )
            if bundle.economy.market.profile(offer.market_id) is not None:
                bundle.economy.market.record_purchase(
                    offer.market_id, offer.resource_type, purchased,
                )
            bundle.economy.market.withdraw(offer_id)
            if purchased < offer.quantity:
                bundle.economy.market.publish(MarketOffer(
                    offer.offer_id, offer.seller_id, offer.resource_type,
                    offer.quantity - purchased, offer.unit_price,
                    offer.inventory_id, offer.expires_at, offer.market_id,
                ))
            self._advance_quests(
                "collect", offer.resource_type.value, purchased,
                buyer_actor_id, buyer_inventory_id,
            )
            return trade

        return self._complete_timed_action(ActionType.TRADE, buyer_actor_id, execute_trade)

    def cancel_offer(self, offer_id: str, seller_id: str) -> MarketOffer:
        bundle = self._current_bundle()
        offer = bundle.economy.market.get(offer_id)
        if offer is None:
            raise KeyError(f"Market offer not found: {offer_id}")
        if offer.seller_id != seller_id:
            raise GameplayServiceError("Only the seller can cancel a market offer.")
        return bundle.economy.market.withdraw(offer_id)

    def register_market_profile(self, profile: MarketProfile, inventory: Inventory | None = None) -> MarketProfile:
        bundle = self._current_bundle()
        if not isinstance(profile, MarketProfile):
            raise TypeError("profile must be MarketProfile.")
        inventories = dict(bundle.inventories)
        if profile.inventory_id in inventories:
            if inventory is not None and inventories[profile.inventory_id] is not inventory:
                raise ValueError(f"Market inventory already exists: {profile.inventory_id}")
            market_inventory = inventories[profile.inventory_id]
        else:
            market_inventory = inventory if inventory is not None else Inventory()
            inventories[profile.inventory_id] = market_inventory
            object.__setattr__(bundle, "inventories", MappingProxyType(inventories))
        existing_profile = bundle.economy.market.profile(profile.market_id)
        if existing_profile is not None:
            existing_config = (
                existing_profile.location_id, existing_profile.npc_id,
                existing_profile.merchant_id, existing_profile.inventory_id,
                existing_profile.restock_interval, existing_profile.catalog,
                existing_profile.visible_products,
            )
            requested_config = (
                profile.location_id, profile.npc_id, profile.merchant_id,
                profile.inventory_id, profile.restock_interval, profile.catalog,
                profile.visible_products,
            )
            if existing_config != requested_config:
                raise ValueError(f"Conflicting market profile: {profile.market_id}")
            profile = existing_profile
        else:
            bundle.economy.market.register_profile(profile)
        if profile.merchant_id not in bundle.economy.merchants:
            self.register_merchant(Merchant(
                profile.merchant_id, market_inventory,
                account_id=profile.merchant_id, inventory_id=profile.inventory_id,
            ))
        return profile

    def market_for_npc(self, npc_id: str):
        return self._current_bundle().economy.market.profile_for_npc(npc_id)

    def register_trade_partner(
        self, npc_id: str, merchant_id: str, inventory_id: str,
        accepted_resources, initial_gold: int, buyback_rate: int = 50,
        unit_prices=None,
    ) -> Merchant:
        bundle = self._current_bundle()
        npc = bundle.social.npcs.get(npc_id)
        if npc is None:
            raise KeyError(f"Trade partner NPC not found: {npc_id}")
        resources = tuple(
            value if isinstance(value, ResourceType) else ResourceType(value)
            for value in accepted_resources
        )
        inventories = dict(bundle.inventories)
        inventory = inventories.get(inventory_id)
        if inventory is None:
            inventory = Inventory()
            inventories[inventory_id] = inventory
            object.__setattr__(bundle, "inventories", MappingProxyType(inventories))
        existing = bundle.economy.merchants.get(merchant_id)
        is_new_partner = existing is None
        if existing is None:
            merchant = Merchant(
                merchant_id, inventory, account_id=merchant_id,
                inventory_id=inventory_id, npc_id=npc_id,
                accepted_resources=resources, buyback_rate=buyback_rate,
            )
            bundle.economy.register_merchant(merchant)
        else:
            if (
                existing.npc_id != npc_id
                or existing.inventory_id != inventory_id
                or existing.accepted_resources != resources
                or existing.buyback_rate != buyback_rate
            ):
                raise ValueError(f"Conflicting trade partner profile: {npc_id}")
            merchant = existing
            merchant.inventory = inventory
        currency = Currency("gold")
        if isinstance(initial_gold, bool) or not isinstance(initial_gold, int) or initial_gold < 0:
            raise ValueError("initial_gold must be a non-negative integer.")
        if is_new_partner and initial_gold:
            bundle.economy.ledger.credit(
                merchant.account_id, Money(initial_gold, currency), "trade_partner_funding",
            )
        for resource_id, amount in (unit_prices or {}).items():
            if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
                raise ValueError("Trade unit prices must be positive integers.")
            bundle.economy.market.prices.set(
                ResourceType(resource_id), Money(amount, currency),
            )
        return merchant

    def trade_partner_for_npc(self, npc_id: str) -> Merchant | None:
        return next(
            (merchant for merchant in self._current_bundle().economy.merchants.values()
             if merchant.npc_id == npc_id and merchant.accepted_resources),
            None,
        )

    def trade_partner_state(self, npc_id: str) -> TradePartnerView | None:
        """Return immutable NPC trade-partner data for UI consumers."""
        merchant = self.trade_partner_for_npc(npc_id)
        if merchant is None:
            return None
        return TradePartnerView(npc_id, merchant.account_id)

    def trade_sellable_items(self, npc_id: str, inventory_id: str | None = None):
        inventory_id = inventory_id or self.player_inventory_id
        bundle = self._current_bundle()
        merchant = self.trade_partner_for_npc(npc_id)
        if merchant is None:
            raise KeyError(f"NPC has no trade profile: {npc_id}")
        inventory = self._inventory(bundle, inventory_id)
        currency = Currency("gold")
        quotes = []
        for resource_type in merchant.accepted_resources:
            stock = inventory.get(resource_type)
            price = bundle.economy.market.prices.get(resource_type, currency)
            if stock is None or stock.value <= 0 or price is None:
                continue
            amount = max(1, price.money.amount * merchant.buyback_rate // 100)
            if bundle.economy.ledger.balance(merchant.account_id, currency).amount < amount:
                continue
            quotes.append((resource_type, stock.value, Money(amount, currency)))
        return tuple(quotes)

    def sell_to_npc(
        self, npc_id: str, resource_type: ResourceType, quantity: int = 1,
        actor_id: str | None = None, inventory_id: str | None = None,
    ):
        actor_id = actor_id or self.player_actor_id
        inventory_id = inventory_id or self.player_inventory_id
        bundle = self._current_bundle()
        merchant = self.trade_partner_for_npc(npc_id)
        if merchant is None:
            raise KeyError(f"NPC has no trade profile: {npc_id}")
        self._require_actor_in_active_world(bundle, actor_id)
        if resource_type not in merchant.accepted_resources:
            raise GameplayServiceError("This NPC does not buy that resource.")
        seller_inventory = self._inventory(bundle, inventory_id)
        stock = seller_inventory.get(resource_type)
        if stock is None or quantity <= 0 or quantity > stock.value:
            raise GameplayServiceError("Trade quantity exceeds available player stock.")
        quote = bundle.economy.market.prices.get(resource_type, Currency("gold"))
        if quote is None:
            raise GameplayServiceError("No trade price is configured for this resource.")
        unit_price = Money(
            max(1, quote.money.amount * merchant.buyback_rate // 100),
            quote.money.currency,
        )
        return TradeService(bundle.economy.ledger).execute(
            merchant.account_id, actor_id, merchant.inventory, seller_inventory,
            resource_type, Quantity(quantity, stock.unit), unit_price,
        )

    def market_offers(self, market_id: str | None = None) -> tuple[MarketOffer, ...]:
        bundle = self._current_bundle()
        if market_id is not None:
            profile = bundle.economy.market.profile(market_id)
            if profile is None:
                raise KeyError(f"Market not found: {market_id}")
            self._require_actor_in_active_world(bundle, self.player_actor_id)
            inventory = self._inventory(bundle, profile.inventory_id)
            bundle.economy.market.restock(
                market_id, inventory, bundle.simulation.current_tick.value,
            )
        return bundle.economy.market.offers(market_id)

    def expire_market_offers(self, current_tick: int | None = None):
        tick = self._current_bundle().simulation.current_tick.value if current_tick is None else current_tick
        return self._current_bundle().economy.market.expire(tick)

    def register_npc(self, npc: NPC) -> NPC:
        return self._current_bundle().social.add_npc(npc)

    def register_faction(self, faction: Faction) -> Faction:
        return self._current_bundle().social.add_faction(faction)

    def change_reputation(self, faction_id: str, amount: int) -> int:
        return self._current_bundle().social.change_reputation(faction_id, amount)

    def reputation(self, faction_id: str) -> tuple[int, str]:
        ledger = self._current_bundle().social.reputation
        return ledger.get(faction_id), ledger.tier(faction_id)

    def relationship(self, source_id: str, target_id: str):
        return self._current_bundle().social.relation(source_id, target_id)

    def change_relationship(
        self,
        source_id: str,
        target_id: str,
        value: int = 0,
        trust: int = 0,
    ):
        """Persist a directed relationship change between an actor and an NPC."""
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, source_id)
        if bundle.social.npcs.get(target_id) is None:
            raise KeyError(f"NPC not found: {target_id}")
        return bundle.social.change_relationship(
            source_id, target_id, value=value, trust=trust
        )

    @property
    def player_name_confirmed(self) -> bool:
        """Whether the player name was confirmed during the opening dialogue."""
        return bool(getattr(self, "_player_name_confirmed", False))

    def confirm_player_name(self) -> None:
        """Record completion of the player-name step in the opening dialogue."""
        self._player_name_confirmed = True

    def begin_character_creation_from_dialogue(self) -> None:
        """Mark that character creation was opened from the introductory NPC dialogue."""
        self._creation_from_eren = True

    @property
    def character_creation_from_dialogue(self) -> bool:
        """Whether character creation was opened from the introductory dialogue."""
        return bool(getattr(self, "_creation_from_eren", False))

    def character_creation_state(self) -> CharacterCreationStateView | None:
        """Return the player's current character identity choices as an immutable view."""
        character = self.actor_character(self.player_actor_id)
        if character is None:
            return None
        return CharacterCreationStateView(
            character.character_id,
            character.race.race_id,
            character.character_class.class_id,
            tuple(sorted(getattr(character, "appearance", {}).items())),
        )

    def character_creation_options(self):
        """Return immutable, content-defined race and class choices."""
        factory = self._character_factory
        if factory is None:
            return (), ()
        return (
            tuple(
                RaceOptionView(item.race_id, item.name)
                for item in sorted(factory.races.values(), key=lambda value: value.race_id)
            ),
            tuple(
                ClassOptionView(item.class_id, item.name)
                for item in sorted(factory.classes.values(), key=lambda value: value.class_id)
            ),
        )

    def customize_player_character(
        self, name: str, age: int, attributes, *, race_id=None,
        class_id=None, appearance=None,
    ) -> bool:
        """Validate and apply the player's character-creation command."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("İsim alanı boş bırakılamaz.")
        if isinstance(age, bool) or not isinstance(age, int) or not 13 <= age <= 120:
            raise ValueError("Yaş 13 ile 120 arasında olmalı.")
        if not isinstance(attributes, dict):
            raise TypeError("Karakter özellikleri geçerli bir eşleme olmalı.")
        values = tuple(attributes.values())
        if len(values) != 6:
            raise ValueError("Altı temel özellik için puan dağıtılmalı.")
        if any(isinstance(value, bool) or not isinstance(value, int) or not 8 <= value <= 15 for value in values):
            raise ValueError("Özellik puanları 8 ile 15 arasında olmalı.")
        remaining_points = 12 - sum(value - 10 for value in values)
        if remaining_points != 0:
            raise ValueError(f"Dağıtılmamış {remaining_points} puanın var.")
        character_id = self.player_character_id
        if character_id is None:
            raise GameplayServiceError("Oyuncu karakteri bulunamadı.")
        factory = self._character_factory
        race = factory.races.get(race_id) if factory is not None and race_id else None
        character_class = (
            factory.classes.get(class_id)
            if factory is not None and class_id else None
        )
        if race_id and race is None:
            raise ValueError(f"Geçersiz ırk seçimi: {race_id}")
        if class_id and character_class is None:
            raise ValueError(f"Geçersiz sınıf seçimi: {class_id}")
        self._application.customize_character(
            character_id, name, age, attributes, race=race,
            character_class=character_class, appearance=appearance,
        )
        # Preserve the opening's existing recognition behavior without exposing
        # the NPC registry to the UI.
        if self.dialogue_npc_name("warden_lyra") is not None:
            self.change_relationship(self.player_actor_id, "warden_lyra", trust=1)
        from_dialogue = self.character_creation_from_dialogue
        self._player_name_confirmed = True
        self._creation_from_eren = False
        return from_dialogue

    def dialogue_npc_name(self, npc_id: str | None) -> str | None:
        """Return an NPC display name without exposing the active session bundle."""
        if not npc_id:
            return None
        npc = self._current_bundle().social.npcs.get(npc_id)
        return npc.name if npc is not None else None

    def dialogue_session_for_npc(self, target_npc_id: str | None) -> DialogueSessionView:
        """Resolve the player, NPC and content-owned dialogue for a new conversation."""
        bundle = self._current_bundle()
        actors = bundle.actors.actors()
        if not actors:
            raise GameplayServiceError("Etkin dünyada oyuncu aktörü bulunamadı.")
        actor = next(
            (item for item in actors if item.actor_id == self.player_actor_id),
            None,
        )
        if actor is None:
            raise GameplayServiceError("Oyuncu aktörü etkin dünyada bulunamadı.")
        npcs = bundle.social.npcs.all()
        dialogues = tuple(sorted(bundle.social.dialogues))
        if not npcs or not dialogues:
            raise GameplayServiceError("Konuşulacak NPC veya diyalog bulunamadı.")
        npc = next(
            (item for item in npcs if item.npc_id == target_npc_id),
            next(
                (item for item in npcs if item.npc_id == "warden_lyra"),
                npcs[0],
            ),
        )
        preferred_dialogues = {
            "village_carpenter": "carpenter_dialogue",
            "caravan_merchant": "caravan_merchant_dialogue",
        }
        preferred = preferred_dialogues.get(npc.npc_id)
        dialogue_id = (
            preferred
            if preferred in bundle.social.dialogues
            else next(
                (
                    item_id for item_id in dialogues
                    if npc.npc_id in bundle.social.dialogues[item_id].speakers
                ),
                dialogues[0],
            )
        )
        return DialogueSessionView(
            actor.actor_id, npc.npc_id, npc.name, dialogue_id,
        )

    @staticmethod
    def _quest_state_value(quest) -> str | None:
        try:
            return getattr(getattr(quest, "state", None), "value", None)
        except (AttributeError, TypeError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _quest_objective_is_completed(quest, objective_id: str) -> bool:
        try:
            return any(
                objective.objective_id == objective_id and objective.completed
                for objective in (getattr(quest, "objectives", ()) or ())
            )
        except (AttributeError, TypeError, ValueError, RuntimeError):
            return False

    def dialogue_choices(
        self, actor_id: str, npc_id: str, dialogue_id: str, node_id: str,
    ):
        """Return only currently valid choices, including legacy quest hand-off rules."""
        bundle = self._current_bundle()
        dialogue = bundle.social.dialogues.get(dialogue_id)
        if dialogue is None:
            return ()
        choices = dialogue.available_choices(
            node_id, self._dialogue_context(actor_id, npc_id),
        )
        if npc_id == "caravan_merchant":
            quest = getattr(self, "caravan_quest", None)
            if self._quest_state_value(quest) == "completed":
                return tuple(item for item in choices if item.choice_id == "caravan_report")
            choices = tuple(item for item in choices if item.choice_id != "caravan_report")
        if npc_id == "village_blacksmith":
            quest = getattr(self, "blacksmith_quest", None)
            state = self._quest_state_value(quest)
            inventory = self.inventory(self.player_inventory_id)
            ore_amount = next(
                (amount for resource, amount, _unit in inventory.stocks
                 if str(resource) == "iron_ore"),
                0,
            )
            return tuple(
                choice for choice in choices
                if not (
                    choice.choice_id == "accept_blacksmith_quest"
                    and state != "available"
                )
                and not (
                    choice.choice_id == "deliver_blacksmith_ore"
                    and (
                        state != "active"
                        or not self._quest_objective_is_completed(quest, "collect_iron_ore")
                        or ore_amount < 3
                    )
                )
            )
        if npc_id != "village_carpenter":
            return choices
        quest = getattr(self, "carpenter_quest", None)
        inn_quest = getattr(self, "inn_quest", None)
        state = self._quest_state_value(quest)
        inn_state = self._quest_state_value(inn_quest)
        inventory = self.inventory(self.player_inventory_id)
        amounts = {
            str(resource): amount for resource, amount, _unit in inventory.stocks
        }
        visible = []
        for choice in choices:
            if choice.choice_id in {"accept_carpenter_quest", "decline_carpenter_quest"} and state != "available":
                continue
            if choice.choice_id == "deliver_carpenter_wood" and (
                state != "active"
                or not self._quest_objective_is_completed(quest, "collect_wood")
                or amounts.get("wood", 0) < 3
            ):
                continue
            if choice.choice_id == "accept_inn_quest" and (
                state != "completed" or inn_state != "available"
            ):
                continue
            if choice.choice_id == "deliver_inn_supplies" and (
                inn_state != "active"
                or amounts.get("bread", 0) < 1
                or amounts.get("water", 0) < 1
                or not self._quest_objective_is_completed(inn_quest, "buy_bread")
                or not self._quest_objective_is_completed(inn_quest, "buy_water")
            ):
                continue
            visible.append(choice)
        return tuple(visible)

    def register_dialogue(self, dialogue: Dialogue) -> Dialogue:
        return self._current_bundle().social.add_dialogue(dialogue)
    def register_dialogue_action(
        self,
        action_id: str,
        handler: Callable[[str, str], None],
    ) -> None:
        """Register a reusable handler for a dialogue action."""
        if not isinstance(action_id, str) or not action_id.strip():
            raise ValueError("action_id must be a non-empty string.")
        if not callable(handler):
            raise TypeError("handler must be callable.")
        if action_id in self._dialogue_actions:
            raise ValueError(f"Dialogue action already registered: {action_id}")

        self._dialogue_actions[action_id] = handler

    def talk_to_npc(self, actor_id: str, npc_id: str, dialogue_id: str, node_id: str | None = None):
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        npc = bundle.social.npcs.get(npc_id)
        if npc is None:
            raise KeyError(f"NPC not found: {npc_id}")
        dialogue = bundle.social.dialogues.get(dialogue_id)
        if dialogue is None:
            raise KeyError(f"Dialogue not found: {dialogue_id}")
        selected_node_id = node_id or dialogue.start_node_id

        def read_node():
            result = bundle.social.node_for(
                dialogue_id,
                selected_node_id,
                self._dialogue_context(actor_id, npc_id),
            )
            self._advance_quests("talk", npc_id, 1, actor_id, None)
            return result

        return self._complete_timed_action(ActionType.DIALOGUE, actor_id, read_node)

    def choose_dialogue(self, actor_id: str, npc_id: str, dialogue_id: str, node_id: str, choice_id: str):
        bundle = self._current_bundle()
        dialogue = bundle.social.dialogues.get(dialogue_id)
        if dialogue is None: raise KeyError(f"Dialogue not found: {dialogue_id}")
        choice = next(
            (
                item for item in dialogue.available_choices(
                    node_id, self._dialogue_context(actor_id, npc_id)
                )
                if item.choice_id == choice_id
            ),
            None,
        )
        if choice is None: raise ValueError(f"Dialogue choice not available: {choice_id}")
        def choose():
            bundle.social.change_relationship(actor_id, npc_id, value=2, trust=1)
            self._run_dialogue_action(choice.action or choice_id, actor_id, npc_id)
            if choice.next_node_id is None:
                return None
            return bundle.social.node_for(
                dialogue_id,
                choice.next_node_id,
                self._dialogue_context(actor_id, npc_id),
            )

        return self._complete_timed_action(ActionType.DIALOGUE_CHOICE, actor_id, choose)

    def _dialogue_context(self, actor_id: str, npc_id: str) -> dict:
        bundle = self._current_bundle()
        objectives = {}
        quests = bundle.quest_log.all()
        for quest in quests:
            try:
                quest_objectives = getattr(quest, "objectives", ()) or ()
                for objective in quest_objectives:
                    objective_id = getattr(objective, "objective_id", None)
                    progress = getattr(objective, "progress", None)
                    if (
                        isinstance(objective_id, str)
                        and objective_id
                        and isinstance(progress, int)
                        and not isinstance(progress, bool)
                    ):
                        objectives[objective_id] = progress
            except (AttributeError, TypeError, ValueError, RuntimeError):
                continue

        items = {}
        try:
            items = {
                getattr(resource, "value", str(resource)): amount
                for resource, amount, _unit in self.inventory(self.player_inventory_id).stocks
            }
        except (KeyError, ValueError, RuntimeError, AttributeError, TypeError):
            pass

        flags = {}
        for quest in quests:
            quest_id = getattr(quest, "quest_id", None)
            state = getattr(getattr(quest, "state", None), "value", None)
            if isinstance(quest_id, str) and quest_id and isinstance(state, str):
                flags[f"quest:{quest_id}"] = state

        return {
            "actor_id": actor_id,
            "npc_id": npc_id,
            "objectives": objectives,
            "items": items,
            "flags": flags,
        }

    def _run_dialogue_action(self, action: str, actor_id: str, npc_id: str) -> None:
        registered = self._dialogue_actions.get(action)
        if registered is not None:
            registered(actor_id, npc_id)
            return
        parts = action.split(":")
        if parts[0] == "accept_quest" and len(parts) == 3:
            self.accept_quest_by_id(parts[1], actor_id, parts[2])
        elif parts[0] == "deliver_resource" and len(parts) == 7:
            self.deliver_resource_for_quest(
                parts[1], parts[2], parts[3], parts[4], int(parts[5]),
                actor_id, npc_id, parts[6],
            )

    def register_quest_graph(self, graph: QuestGraph) -> QuestGraph:
        """Attach content-owned progression rules to the active gameplay session."""
        if not isinstance(graph, QuestGraph):
            raise TypeError("graph must be QuestGraph.")
        bundle = self._current_bundle()
        known_ids = {quest.quest_id for quest in bundle.quest_log.all()}
        unknown = set(graph.quest_ids()) - known_ids
        if unknown:
            raise ValueError(f"Quest graph references unregistered quest definitions: {sorted(unknown)}")
        pending = bundle.pending_quest_graph_progress
        if pending is not None:
            object.__setattr__(bundle, "quest_graph_progress", QuestGraphProgress.from_dict(pending, graph, self.quest_states()))
            object.__setattr__(bundle, "pending_quest_graph_progress", None)
        else:
            object.__setattr__(bundle, "quest_graph_progress", QuestGraphProgress.from_dict(
                bundle.quest_graph_progress.to_dict(), graph, self.quest_states()
            ))
        object.__setattr__(bundle, "quest_graph", graph)
        self._quest_graph_definition = graph
        return graph

    def register_quest_definition(self, quest: Quest) -> Quest:
        """Register one content-defined quest without starting it."""
        if not isinstance(quest, Quest):
            raise TypeError("quest must be Quest.")
        bundle = self._current_bundle()
        existing = bundle.quest_log.get(quest.quest_id)
        if existing is None:
            bundle.quest_log.add(quest)
            return quest
        if existing is not quest:
            raise ValueError(f"Quest definition already registered: {quest.quest_id}")
        return existing

    def register_pending_quest_definition(self, quest: Quest) -> Quest:
        """Register an unlisted quest definition for a later dialogue offer."""
        if not isinstance(quest, Quest):
            raise TypeError("quest must be Quest.")
        pending = getattr(self, "_pending_quest_definitions", None)
        if pending is None:
            pending = {}
            self._pending_quest_definitions = pending
        existing = pending.get(quest.quest_id)
        if existing is not None and existing is not quest:
            raise ValueError(f"Pending quest definition already registered: {quest.quest_id}")
        pending[quest.quest_id] = quest
        return quest

    def accept_quest_by_id(
        self,
        quest_id: str,
        owner_id: str | None = None,
        inventory_id: str | None = None,
    ) -> Quest:
        """Accept a registered quest offer by its content-defined identifier."""
        if not isinstance(quest_id, str) or not quest_id.strip():
            raise ValueError("quest_id must be a non-empty string.")
        bundle = self._current_bundle()
        quest = bundle.quest_log.get(quest_id)
        if quest is None:
            quest = getattr(self, "_pending_quest_definitions", {}).get(quest_id)
        if quest is None:
            raise KeyError(f"Quest definition not found: {quest_id}")
        if quest.state.value == "active":
            return quest
        return self.start_quest(
            quest,
            owner_id=owner_id,
            reward_inventory_id=inventory_id,
        )

    def quest_log_state(self, category: str) -> tuple[QuestView, ...]:
        """Return detached immutable quest-journal entries for one status category."""
        categories = {
            "active": "active",
            "completed": "completed",
            "failed": "failed",
        }
        if category not in categories:
            raise ValueError(f"Unsupported quest category: {category}")
        bundle = self._current_bundle()
        log = bundle.quest_log
        graph = getattr(bundle, "quest_graph", None)
        progress = getattr(bundle, "quest_graph_progress", None)
        result = []
        for quest in getattr(log, categories[category])():
            giver = (
                bundle.social.npcs.get(quest.giver_npc_id)
                if quest.giver_npc_id else None
            )
            objectives = tuple(
                QuestObjectiveView(
                    objective.objective_id,
                    objective.description,
                    bool(objective.completed),
                    bool(objective.optional),
                    int(objective.progress),
                    int(objective.required),
                    getattr(objective, "target_id", None),
                )
                for objective in quest.objectives
            )
            reward = quest.reward
            branches = []
            if (
                quest.state.value == "completed"
                and graph is not None
                and progress is not None
                and quest.quest_id in graph.quest_ids()
            ):
                grouped = {}
                for link in graph.outgoing(quest.quest_id):
                    if getattr(link.link_type, "value", link.link_type) == "alternative":
                        grouped.setdefault(link.branch_group, set()).add(link.target_quest_id)
                for group, target_ids in sorted(grouped.items()):
                    targets = tuple(sorted(target_ids))
                    if len(targets) < 2:
                        continue
                    options = tuple(
                        (
                            target_id,
                            (log.get(target_id).title if log.get(target_id) is not None else target_id),
                        )
                        for target_id in targets
                    )
                    branches.append(QuestBranchView(
                        group, options, progress.selected_branch(quest.quest_id, group),
                    ))
            target_id = next(
                (item.target_id for item in objectives if item.target_id),
                None,
            )
            result.append(QuestView(
                quest.quest_id,
                quest.title,
                quest.state.value,
                getattr(giver, "name", None) or (
                    "Bilinmeyen görev veren" if quest.giver_npc_id else None
                ),
                objectives,
                QuestRewardView(
                    reward.experience, reward.currency,
                    tuple(reward.items), tuple(reward.reputation),
                ),
                tuple(branches),
                self._target_display_name(bundle, target_id) if target_id else None,
            ))
        return tuple(sorted(result, key=lambda item: item.quest_id))

    def _target_display_name(self, bundle, target_id: str) -> str:
        try:
            actor = self.actor(self.player_actor_id)
        except (GameplayServiceError, KeyError):
            actor = None
        if actor is not None:
            world = bundle.movement.map_for(actor.world_id)
            location = world.get(target_id) if world is not None else None
            if location is not None:
                return location.name
        npc = bundle.social.npcs.get(target_id)
        return npc.name if npc is not None else target_id

    def quest_panel_state(self) -> QuestView | None:
        """Return the active quest summary used by the compact HUD panel."""
        quests = self.quest_log_state("active")
        return quests[0] if quests else None

    def quest_log_counts(self) -> tuple[int, int, int]:
        """Return active, completed and failed quest counts."""
        return tuple(
            len(self.quest_log_state(category))
            for category in ("active", "completed", "failed")
        )

    def quest_states(self) -> dict[str, str]:
        return {quest.quest_id: quest.state.value for quest in self._current_bundle().quest_log.all()}

    def available_quests(self, quests=None, context=None) -> tuple[Quest, ...]:
        bundle = self._current_bundle()
        candidates = tuple(quests) if quests is not None else bundle.quest_log.available()
        unique = {quest.quest_id: quest for quest in candidates}
        resolved_context = (
            context if context is not None
            else self._dialogue_context(self.player_actor_id, "")
        )
        graph_ids = set(bundle.quest_graph.quest_ids())
        states = self.quest_states()
        return tuple(
            quest for quest in unique.values()
            if (
                bundle.quest_graph.can_start(
                    quest, states, resolved_context, bundle.quest_graph_progress
                )
                if quest.quest_id in graph_ids
                else quest.can_start(resolved_context)
            )
        )

    def choose_quest_branch(self, source_quest_id: str, branch_group: str, target_quest_id: str) -> str:
        bundle = self._current_bundle()
        return bundle.quest_graph_progress.choose_branch(
            bundle.quest_graph, source_quest_id, branch_group, target_quest_id,
            self.quest_states(),
        )

    def start_quest(self, quest: Quest, context=None, owner_id: str | None = None, reward_inventory_id: str | None = None) -> Quest:
        bundle = self._current_bundle()
        resolved_context = (
            context if context is not None
            else self._dialogue_context(owner_id or self.player_actor_id, "")
        )
        if quest.quest_id in bundle.quest_graph.quest_ids() and not bundle.quest_graph.can_start(
            quest, self.quest_states(), resolved_context, bundle.quest_graph_progress,
        ):
            raise ValueError("Quest graph prerequisites are not met.")
        quest.start(resolved_context)
        registered = bundle.quest_log.get(quest.quest_id)
        if registered is None:
            bundle.quest_log.add(quest)
        elif registered is not quest:
            raise ValueError(f"Quest ID is already registered: {quest.quest_id}")
        if owner_id is not None:
            self._quest_reward_accounts[quest.quest_id] = owner_id
        if reward_inventory_id is not None:
            self._quest_reward_inventories[quest.quest_id] = reward_inventory_id
        return quest

    def update_quest_objective(self, quest_id: str, objective_id: str, amount: int = 1, owner_id: str | None = None, inventory_id: str | None = None):
        bundle = self._current_bundle()
        quest = bundle.quest_log.get(quest_id)
        if quest is None:
            raise KeyError(f"Quest not found: {quest_id}")
        previous = quest.state
        quest.update(objective_id, amount)
        if previous != quest.state and quest.state.value == "completed":
            self._grant_quest_reward(quest, owner_id, inventory_id)
        return quest.state

    def deliver_resource_for_quest(
        self,
        quest_id: str,
        collection_objective_id: str,
        delivery_objective_id: str,
        resource_type: str,
        quantity: int,
        actor_id: str | None = None,
        npc_id: str | None = None,
        inventory_id: str | None = None,
    ) -> Quest:
        """Consume configured resource stock and complete a quest delivery objective."""
        actor_id = actor_id or self.player_actor_id
        inventory_id = inventory_id or self.player_inventory_id
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("Delivery quantity must be a positive integer.")
        resource = ResourceType(resource_type)
        bundle = self._current_bundle()
        self._require_actor_in_active_world(bundle, actor_id)
        if npc_id is not None:
            if bundle.social.npcs.get(npc_id) is None:
                raise KeyError(f"NPC not found: {npc_id}")

        quest = bundle.quest_log.get(quest_id)
        if quest is None:
            raise KeyError(f"Quest not found: {quest_id}")
        if quest.state.value != "active":
            raise ValueError("Only an active quest can receive a delivery.")
        collection = next(
            (item for item in quest.objectives if item.objective_id == collection_objective_id),
            None,
        )
        delivery = next(
            (item for item in quest.objectives if item.objective_id == delivery_objective_id),
            None,
        )
        if collection is None or delivery is None:
            raise KeyError("Quest collection or delivery objective was not found.")
        if collection.objective_type.value != "collect":
            raise ValueError("The source objective must be a collection objective.")
        if not collection.completed or quantity > collection.progress:
            raise ValueError("The required collection objective has not been completed.")
        if delivery.completed:
            return quest

        source_node = (
            bundle.resource_nodes.get(collection.target_id)
            if collection.target_id is not None
            else None
        )
        if source_node is not None and source_node.resource_type != resource:
            raise ValueError("Delivered resource does not match the quest collection objective.")

        inventory = self._inventory(bundle, inventory_id)
        stock = inventory.get(resource)
        if stock is None:
            raise ValueError("Required delivery resource is not in the selected inventory.")
        amount = Quantity(quantity, stock.unit)
        inventory.remove(resource, amount)
        try:
            self.update_quest_objective(
                quest_id, delivery_objective_id, 1, actor_id, inventory_id,
            )
        except Exception:
            inventory.add(resource, amount)
            raise
        return quest

    def grant_experience(self, actor_id: str, amount: int) -> int:
        """Award XP through the canonical character progression model."""
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("Experience must be a non-negative integer.")
        character = self.actor_character(actor_id)
        if character is None:
            raise KeyError(f"Character not found for actor: {actor_id}")
        return character.progression.add_experience(amount)

    def improve_skill(self, actor_id: str, skill: str) -> int:
        """Spend one earned progression point on a class skill."""
        character = self.actor_character(actor_id)
        if character is None:
            raise KeyError(f"Character not found for actor: {actor_id}")
        character.progression.spend_point()
        try:
            character.skills = character.skills.improve(skill)
        except (KeyError, TypeError, ValueError):
            character.progression.unspent_points += 1
            raise
        return character.skills.get(skill)

    def add_combatant(self, combatant: Combatant) -> Combatant:
        self._current_bundle().combat.add(combatant)
        return combatant

    def combat_state(self) -> CombatSnapshotView:
        """Return immutable combatant and encounter views for UI consumers."""
        combat = self._current_bundle().combat
        return CombatSnapshotView(
            tuple(
                CombatantView(
                    combatant.combatant_id,
                    int(combatant.hit_points),
                    combatant.max_hit_points,
                    tuple(sorted(combatant.statuses)),
                )
                for combatant in combat.all()
            ),
            tuple(
                CombatEncounterView(
                    encounter.encounter_id,
                    encounter.round_number,
                    encounter.active_combatant_id,
                )
                for encounter in combat.encounters()
            ),
        )

    def create_combat_encounter(self, encounter_id: str, combatant_ids, initiative_scores=None):
        return self._current_bundle().combat.create_encounter(encounter_id, combatant_ids, initiative_scores)

    def next_combat_turn(self, encounter_id: str):
        return self._complete_timed_action(
            ActionType.COMBAT_TURN,
            "combat",
            lambda: self._current_bundle().combat.next_turn(encounter_id),
        )

    def combat_attack(self, attacker_id: str, defender_id: str):
        def attack():
            combat = self._current_bundle().combat
            attacker = combat.get(attacker_id)
            defender = combat.get(defender_id)
            if attacker is None:
                raise KeyError(f"Combatant not found: {attacker_id}")
            if defender is None:
                raise KeyError(f"Combatant not found: {defender_id}")
            attacker_character = self.actor_character(attacker_id)
            defender_character = self.actor_character(defender_id)
            weapon_bonus = attacker_character.weapon_damage if attacker_character else 0
            armor_bonus = defender_character.defense_bonus if defender_character else 0
            attacker.attack += weapon_bonus
            defender.defense += armor_bonus
            try:
                result = combat.attack_once(attacker_id, defender_id)
            finally:
                attacker.attack -= weapon_bonus
                defender.defense -= armor_bonus
            if result.defender_defeated:
                self._advance_quests("kill", defender_id, 1, attacker_id, None)
            return result

        return self._complete_timed_action(ActionType.COMBAT_ATTACK, attacker_id, attack)

    def advance_combat_round(self, actor_id: str = "combat") -> None:
        self._complete_timed_action(
            ActionType.COMBAT_TURN,
            actor_id,
            self._current_bundle().combat.advance_round,
        )

    def _advance_quests(self, objective_type: str, target_id: str, amount: int, owner_id: str | None, inventory_id: str | None):
        for quest in self._current_bundle().quest_log.active():
            objectives = quest.objectives
            if getattr(quest, "sequential_objectives", False):
                mandatory = tuple(item for item in objectives if not item.optional)
                current = next((item for item in mandatory if not item.completed), None)
                objectives = (current,) if current is not None else ()
            for objective in objectives:
                target_matches = objective.target_id is None or objective.target_id == target_id
                if (
                    objective_type == "collect"
                    and not target_matches
                    and objective.target_id is not None
                ):
                    source = self._current_bundle().resource_nodes.get(objective.target_id)
                    gathered = self._current_bundle().resource_nodes.get(target_id)
                    target_matches = (
                        source is not None
                        and gathered is not None
                        and source.resource_type == gathered.resource_type
                    )
                if objective.objective_type.value == objective_type and target_matches:
                    self.update_quest_objective(quest.quest_id, objective.objective_id, amount, owner_id, inventory_id)

    def _grant_quest_reward(self, quest: Quest, owner_id: str | None, inventory_id: str | None) -> None:
        bundle = self._current_bundle()
        account_id = owner_id or self._quest_reward_accounts.get(quest.quest_id)
        if quest.reward.experience and account_id:
            self.grant_experience(account_id, quest.reward.experience)
        if quest.reward.currency and account_id:
            bundle.economy.ledger.credit(account_id, Money(quest.reward.currency, Currency("gold")), "quest reward")
        target_inventory_id = inventory_id or self._quest_reward_inventories.get(quest.quest_id)
        if target_inventory_id and quest.reward.items:
            inventory = self._inventory(bundle, target_inventory_id)
            for resource_id, amount in quest.reward.items:
                inventory.add(ResourceType(resource_id), Quantity(amount, ResourceUnit.ITEM))
        for faction_id, amount in quest.reward.reputation:
            bundle.social.change_reputation(faction_id, amount)

    def active_world_state(self) -> WorldView | None:
        """Return the active world's immutable identity and display name."""
        world = self._current_bundle().session.worlds.get_active()
        if world is None:
            return None
        return WorldView(world.world_id, world.name)

    def validate_session(self) -> None:
        """Validate the currently bound session through the service boundary."""
        self._current_bundle().validate()

    def state(self) -> GameplaySnapshotView:
        """Return a deterministic read-only view without mutating the session."""
        bundle = self._current_bundle()
        world = bundle.session.worlds.get_active()
        inventories = tuple(self.inventory(inventory_id) for inventory_id in sorted(bundle.inventories))
        nodes = tuple(
            ResourceNodeView(
                node.node_id,
                node.world_id,
                node.resource_type.value,
                (node.quantity.value, node.quantity.unit.value),
                (node.capacity.value, node.capacity.unit.value),
                (node.regeneration_rate.value, node.regeneration_rate.unit.value),
                node.last_simulation_tick.value,
            )
            for node in bundle.resource_nodes.nodes()
        )
        facilities = tuple(
            FacilityView(
                facility.facility_id,
                facility.facility_type,
                facility.active,
                facility.capabilities,
                facility.capacity.capacity,
                facility.capacity.reserved,
                facility.active_job_ids,
            )
            for facility in bundle.facilities.facilities()
        )
        inventory_ids = {id(inventory): inventory_id for inventory_id, inventory in bundle.inventories.items()}
        jobs = tuple(
            JobView(
                job.job_id,
                job.recipe.recipe_id,
                inventory_ids[id(job.inventory)],
                job.state.value,
                job.start_tick.value,
                job.end_tick.value,
            )
            for job in bundle.production_jobs.jobs()
        )
        chains = tuple(
            ChainView(
                chain.chain_id,
                chain.state.value,
                chain.current_stage_index,
                tuple(job.job_id for job in chain.jobs),
            )
            for chain in (self._chains[key] for key in sorted(self._chains))
        )
        return GameplaySnapshotView(
            None if world is None else world.world_id,
            bundle.simulation.current_tick.value,
            inventories,
            nodes,
            facilities,
            jobs,
            chains,
            self._current_bundle().actors.actors(),
            self._current_bundle().actor_activities.activities(),
        )

    def actors_state(self) -> tuple[ActorView, ...]:
        return self._current_bundle().actors.actors()

    def activities_state(self) -> tuple[ActivityView, ...]:
        return self._current_bundle().actor_activities.activities()

    def has_running_timed_activities(self) -> bool:
        """Return whether any actor requires the shared simulation timeline."""
        return self._current_bundle().actor_activities.has_running_activities

    def _reset_session_runtime_state(self) -> None:
        """Dispose runtime objects whose identity is bound to the previous session."""
        for chain in self._chains.values():
            chain.dispose()
        self._chains.clear()
        self._hex_physics_snapshots.clear()
        self._companion_command_service = None
        self._npc_behavior_system = None
        self._npc_behavior_system_key = None
        self._npc_avoidance_system = None
        self._npc_avoidance_system_key = None

    def _current_bundle(self):
        bundle = self._application.holder.current
        if bundle is not self._bundle:
            self._reset_session_runtime_state()
            self._bundle = bundle
            bundle.actor_activities.bind_gameplay_service(self)
        return bundle

    @staticmethod
    def _require_active_world(bundle):
        if bundle.session.worlds.get_active() is None:
            raise GameplayServiceError("An active world is required.")

    @staticmethod
    def _inventory(bundle, inventory_id: str) -> Inventory:
        if not isinstance(inventory_id, str) or not inventory_id.strip():
            raise TypeError("inventory_id must be a non-empty string.")
        inventory = bundle.inventories.get(inventory_id)
        if inventory is None:
            raise KeyError(f"Inventory not found: {inventory_id}")
        return inventory

    @staticmethod
    def _recipe(bundle, recipe_id: str) -> Recipe:
        if not isinstance(recipe_id, str) or not recipe_id.strip():
            raise TypeError("recipe_id must be a non-empty string.")
        recipe = bundle.recipes.get(recipe_id)
        if recipe is None:
            raise KeyError(f"Recipe not found: {recipe_id}")
        return recipe

    @staticmethod
    def _require_actor_in_active_world(bundle, actor_id: str):
        world = bundle.session.worlds.get_active()
        if world is None:
            raise GameplayServiceError("An active world is required.")
        actor = bundle.actors.get(actor_id)
        if actor is None:
            raise KeyError(f"Actor not found: {actor_id}")
        if not actor.active:
            raise GameplayServiceError(f"Actor is inactive: {actor_id}")
        if actor.world_id != world.world_id:
            raise GameplayServiceError(
                f"Actor {actor_id} does not belong to the active world."
            )

    @staticmethod
    def _normalize_stage(stage) -> GameplayChainStage:
        if isinstance(stage, GameplayChainStage):
            return stage
        if isinstance(stage, (tuple, list)) and len(stage) == 3:
            return GameplayChainStage(*stage)
        raise TypeError(
            "chain stages must be GameplayChainStage or (recipe_id, inventory_id, facility_id)."
        )


__all__ = [
    "GameplayService",
    "GameplayServiceError",
    "GameplayChainStage",
    "InventoryView",
    "ResourceNodeView",
    "FacilityView",
    "JobView",
    "ChainView",
    "GameplaySnapshotView",
    "WorldView",
    "RaceOptionView",
    "ClassOptionView",
    "CharacterCreationStateView",
    "TradePartnerView",
    "QuestObjectiveView",
    "QuestRewardView",
    "QuestBranchView",
    "QuestView",
    "DialogueSessionView",
    "RecipeView",
    "ContainerView",
    "LockAttemptResult",
]
