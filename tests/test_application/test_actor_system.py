import tempfile
import unittest
from pathlib import Path


from application import (
    ActivityState,
    ActorError,
    ActorIdentity,
    GameApplication,
    GameplayService,
    GameplayServiceError,
    ProductionFacility,
    ProductionFacilityRegistry,
    SessionBundle,
    SessionHolder,
    WorldActor,
    WorldActorRegistry,
)
from core.application import GameSession
from character import ItemDefinition
from resources import (
    Inventory,
    ProductionJobManager,
    Quantity,
    Recipe,
    ResourceDefinition,
    ResourceNodeInsufficientError,
    ResourceType,
    ResourceUnit,
    WorldResourceNode,
    WorldResourceNodeManager,
)


class TestActorSystem(unittest.TestCase):
    def test_actor_identity_view_has_no_square_map_spatial_fields(self):
        actor = WorldActor("hero", "world_actors", "player")
        registry = WorldActorRegistry()
        registry.add(actor)

        view = registry.get("hero")
        self.assertEqual(view.identity, ActorIdentity("hero", "world_actors", "player"))
        self.assertFalse(hasattr(view, "location_id"))
        self.assertFalse(hasattr(view, "position"))
        self.assertFalse(hasattr(registry, "set_legacy_position"))

    def setUp(self):
        session = GameSession()
        world = session.worlds.create("Actors", world_id="world_actors")
        session.worlds.set_active(world.world_id)
        self.ore = ResourceType("ore")
        self.tool = ResourceType("tool")
        inventory = Inventory()
        nodes = WorldResourceNodeManager(session.worlds)
        nodes.add(WorldResourceNode(
            "node", world.world_id, self.ore,
            Quantity(5, ResourceUnit.ITEM), Quantity(5, ResourceUnit.ITEM),
            Quantity(0, ResourceUnit.ITEM),
        ))
        recipe = Recipe(
            "tool", ((self.ore, Quantity(2, ResourceUnit.ITEM)),),
            ((self.tool, Quantity(1, ResourceUnit.ITEM)),),
            processing_time=3, facility_type="workshop",
        )
        facilities = ProductionFacilityRegistry()
        facilities.add(ProductionFacility("workshop", "workshop", 1))
        bundle = SessionBundle(
            session=session,
            simulation=session.simulation,
            production_jobs=ProductionJobManager(session.simulation),
            resource_nodes=nodes,
            inventories={"main": inventory},
            recipes={"tool": recipe},
            facilities=facilities,
            resource_definitions={
                "log": ResourceDefinition(
                    "log", "Kütük", ResourceUnit.ITEM, 8.0, 12.0,
                    "raw", ("wood", "crafting"),
                ),
            },
        )
        self.application = GameApplication(SessionHolder(bundle))
        self.service = GameplayService(self.application)
        self.service.configure_player_context("hero", "main", "hero")
        self.inventory = inventory

    def test_registers_world_bound_actor_and_sorted_snapshot(self):
        self.service.register_actor("b", "miner")
        self.service.register_actor("a", "worker")
        self.assertEqual([actor.actor_id for actor in self.service.actors_state()], ["a", "b"])
        self.assertEqual(self.service.actor("a").world_id, "world_actors")
        with self.assertRaises(ActorError):
            self.service.register_actor("a", "worker")
        with self.assertRaises(ActorError):
            self.service.register_actor("remote", "worker", "missing-world")

    def test_actor_active_state_and_same_actor_overlap_are_controlled(self):
        self.service.register_actor("worker", "worker")
        self.service.set_actor_active("worker", False)
        with self.assertRaises(GameplayServiceError):
            self.service.start_gathering("worker", "node", "main", Quantity(1, ResourceUnit.ITEM))
        self.service.set_actor_active("worker", True)
        self.service.start_gathering("worker", "node", "main", Quantity(1, ResourceUnit.ITEM))
        self.service.collect("node", "main", Quantity(1, ResourceUnit.ITEM))

    def test_gather_activity_uses_atomic_collection_and_completes_after_duration(self):
        self.service.register_actor("miner", "miner")
        result = self.service.start_gathering(
            "miner", "node", "main", Quantity(2, ResourceUnit.ITEM), "gather-1"
        )
        self.assertEqual(result.state, ActivityState.RUNNING.value)
        self.service.advance_by(self.service.gathering_duration("miner"))
        self.assertEqual(self.service.activity("gather-1").state, ActivityState.COMPLETED.value)
        self.assertEqual(self.inventory.get(self.ore), Quantity(2, ResourceUnit.ITEM))
        self.assertIsNone(self.service.actor("miner").activity_id)

    def test_gathering_uses_the_duration_configured_on_its_resource_node(self):
        self.service.register_actor("miner", "miner")
        self.application.holder.current.resource_nodes.add(WorldResourceNode(
            "slow-node", "world_actors", self.ore,
            Quantity(5, ResourceUnit.ITEM), Quantity(5, ResourceUnit.ITEM),
            Quantity(0, ResourceUnit.ITEM), gathering_duration_ticks=37,
        ))
        activity = self.service.start_gathering(
            "miner", "slow-node", "main", Quantity(1, ResourceUnit.ITEM), "custom-duration"
        )
        self.assertEqual(activity.end_tick - activity.start_tick, 37)
        self.assertEqual(self.service.gathering_duration("miner"), 37)

    def test_failed_gather_does_not_change_inventory_or_node(self):
        self.service.register_actor("miner", "miner")
        with self.assertRaises(ResourceNodeInsufficientError):
            self.service.start_gathering("miner", "node", "main", Quantity(6, ResourceUnit.ITEM), "bad")
        self.assertTrue(self.inventory.is_empty())
        self.assertEqual(self.application.holder.current.resource_nodes.get("node").quantity.value, 5)
        self.assertEqual(self.service.activity("bad").state, ActivityState.FAILED.value)

    def test_production_activity_tracks_job_and_duplicate_completion(self):
        self.service.register_actor("worker", "worker")
        self.service.collect("node", "main", Quantity(2, ResourceUnit.ITEM))
        activity = self.service.start_actor_production(
            "worker", "tool", "main", "workshop", "prod-1"
        )
        self.assertEqual(activity.state, ActivityState.RUNNING.value)
        self.service.advance_to(2)
        self.assertEqual(self.service.activity("prod-1").state, ActivityState.RUNNING.value)
        self.service.advance_to(3)
        self.assertEqual(self.service.activity("prod-1").state, ActivityState.COMPLETED.value)
        self.assertEqual(self.inventory.get(self.tool), Quantity(1, ResourceUnit.ITEM))
        self.service.advance_to(3)
        self.assertEqual(self.inventory.get(self.tool), Quantity(1, ResourceUnit.ITEM))

    def test_production_cancel_clears_actor_and_does_not_complete(self):
        self.service.register_actor("worker", "worker")
        self.service.collect("node", "main", Quantity(2, ResourceUnit.ITEM))
        self.service.start_actor_production("worker", "tool", "main", "workshop", "cancel-me")
        result = self.service.cancel_activity("cancel-me", "player cancelled")
        self.assertEqual(result.state, ActivityState.CANCELLED.value)
        self.assertIsNone(self.service.actor("worker").activity_id)
        self.assertEqual(self.inventory.get(self.ore), Quantity(2, ResourceUnit.ITEM))
        self.service.advance_to(3)
        self.assertIsNone(self.inventory.get(self.tool))

    def test_two_actors_respect_shared_node_and_facility_capacity(self):
        self.service.register_actor("first", "worker")
        self.service.register_actor("second", "worker")
        self.service.collect("node", "main", Quantity(2, ResourceUnit.ITEM))
        self.service.start_actor_production("first", "tool", "main", "workshop", "first-job")
        with self.assertRaises(ValueError):
            self.service.start_actor_production("second", "tool", "main", "workshop", "second-job")
        self.assertEqual(self.service.activity("second-job").state, ActivityState.FAILED.value)
        with self.assertRaises(ResourceNodeInsufficientError):
            self.service.start_gathering("second", "node", "main", Quantity(4, ResourceUnit.ITEM), "too-much")

    def test_state_snapshot_includes_actors_and_activities_without_mutation(self):
        self.service.register_actor("worker", "worker")
        before = self.service.state()
        self.service.start_gathering("worker", "node", "main", Quantity(1, ResourceUnit.ITEM), "gather")
        after = self.service.state()
        self.assertEqual(before.simulation_tick, after.simulation_tick)
        self.assertEqual(after.actors[0].actor_id, "worker")
        self.assertEqual(after.activities[0].activity_id, "gather")

    def test_actor_and_active_production_restore_without_duplicate_output(self):
        self.service.register_actor("worker", "worker", inventory_id="main")
        self.service.collect("node", "main", Quantity(2, ResourceUnit.ITEM))
        self.service.start_actor_production("worker", "tool", "main", "workshop", "persisted")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "actor-save.json"
            self.service.save(path)
            self.service.load(path)
            self.assertEqual(self.service.actor("worker").inventory_id, "main")
            self.assertEqual(self.service.actor("worker").activity_id, "persisted")
            self.assertEqual(self.service.activity("persisted").state, ActivityState.RUNNING.value)
            self.service.advance_to(3)
            self.service.advance_to(3)
            self.assertEqual(self.service.inventory("main").stocks, (("tool", 1, "item"),))

    def test_custom_gathering_duration_survives_save_and_load(self):
        self.service.register_actor("worker", "worker")
        self.application.holder.current.resource_nodes.add(WorldResourceNode(
            "custom-node", "world_actors", self.ore,
            Quantity(3, ResourceUnit.ITEM), Quantity(3, ResourceUnit.ITEM),
            Quantity(0, ResourceUnit.ITEM), gathering_duration_ticks=91,
        ))
        self.service.start_gathering(
            "worker", "custom-node", "main", Quantity(1, ResourceUnit.ITEM), "custom-save"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "custom-duration.json"
            self.service.save(path)
            self.service.load(path)
        restored = self.application.holder.current.resource_nodes.get("custom-node")
        self.assertEqual(restored.gathering_duration_ticks.value, 91)

    def test_active_gathering_restore_still_delivers_resources(self):
        self.service.register_actor("worker", "worker")
        self.service.start_gathering(
            "worker", "node", "main", Quantity(1, ResourceUnit.ITEM), "persisted-gather"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gather-save.json"
            self.service.save(path)
            self.service.load(path)
            self.assertEqual(
                self.service.activity("persisted-gather").state,
                ActivityState.RUNNING.value,
            )
            self.service.advance_by(150)
            self.assertEqual(
                self.service.activity("persisted-gather").state,
                ActivityState.COMPLETED.value,
            )
            self.assertIn(("ore", 1, "item"), self.service.inventory("main").stocks)

    def test_activity_progress_is_derived_from_canonical_simulation_tick(self):
        self.service.register_actor("worker", "worker")
        started = self.service.start_gathering(
            "worker", "node", "main", Quantity(1, ResourceUnit.ITEM), "progress",
        )
        duration = started.end_tick - started.start_tick

        half = duration // 2
        self.service.advance_by(half)
        progress = self.service.activity("progress")
        self.assertEqual(progress.duration_ticks, duration)
        self.assertEqual(progress.elapsed_ticks, half)
        self.assertEqual(progress.remaining_ticks, duration - half)
        self.assertAlmostEqual(progress.progress, half / duration)

        self.service.advance_by(duration - half)
        completed = self.service.activity("progress")
        self.assertEqual(completed.state, ActivityState.COMPLETED.value)
        self.assertEqual(completed.elapsed_ticks, duration)
        self.assertEqual(completed.remaining_ticks, 0)
        self.assertEqual(completed.progress, 1.0)

    def test_cancelled_activity_progress_freezes_at_cancellation_tick(self):
        self.service.register_actor("worker", "worker")
        started = self.service.start_gathering(
            "worker", "node", "main", Quantity(1, ResourceUnit.ITEM), "cancel-progress",
        )
        self.service.advance_by(12)
        cancelled = self.service.cancel_activity("cancel-progress")
        self.assertEqual(cancelled.elapsed_ticks, 0)
        self.assertEqual(cancelled.remaining_ticks, started.end_tick - started.start_tick)
        self.assertEqual(cancelled.progress, 0.0)

        self.service.advance_by(100)
        after = self.service.activity("cancel-progress")
        self.assertEqual(after.elapsed_ticks, 0)
        self.assertEqual(after.progress, cancelled.progress)
        self.assertIsNone(self.service.actor("worker").activity_id)

    def test_shared_game_time_stops_at_last_actor_completion_boundary(self):
        self.service.register_actor("first_worker", "worker")
        self.service.register_actor("second_worker", "worker")
        self.application.holder.current.resource_nodes.add(WorldResourceNode(
            "short-task", "world_actors", self.ore,
            Quantity(2, ResourceUnit.ITEM), Quantity(2, ResourceUnit.ITEM),
            Quantity(0, ResourceUnit.ITEM), gathering_duration_ticks=20,
        ))
        self.application.holder.current.resource_nodes.add(WorldResourceNode(
            "long-task", "world_actors", self.ore,
            Quantity(2, ResourceUnit.ITEM), Quantity(2, ResourceUnit.ITEM),
            Quantity(0, ResourceUnit.ITEM), gathering_duration_ticks=40,
        ))

        self.service.start_gathering(
            "first_worker", "short-task", "main",
            Quantity(1, ResourceUnit.ITEM), "short-activity",
        )
        self.service.start_gathering(
            "second_worker", "long-task", "main",
            Quantity(1, ResourceUnit.ITEM), "long-activity",
        )

        self.service.advance_game_time(100)

        self.assertEqual(self.service.state().simulation_tick, 40)
        self.assertEqual(
            self.service.activity("short-activity").state,
            ActivityState.COMPLETED.value,
        )
        self.assertEqual(
            self.service.activity("long-activity").state,
            ActivityState.COMPLETED.value,
        )
        self.assertEqual(self.inventory.get(self.ore), Quantity(2, ResourceUnit.ITEM))
        self.assertIsNone(self.service.actor("first_worker").activity_id)
        self.assertIsNone(self.service.actor("second_worker").activity_id)

    def test_shared_game_time_stops_at_single_activity_completion(self):
        self.service.register_actor("worker", "worker")
        self.application.holder.current.resource_nodes.add(WorldResourceNode(
            "single-task", "world_actors", self.ore,
            Quantity(2, ResourceUnit.ITEM), Quantity(2, ResourceUnit.ITEM),
            Quantity(0, ResourceUnit.ITEM), gathering_duration_ticks=15,
        ))
        self.service.start_gathering(
            "worker", "single-task", "main",
            Quantity(1, ResourceUnit.ITEM), "single-activity",
        )

        self.service.advance_game_time(90)

        self.assertEqual(self.service.state().simulation_tick, 15)
        self.assertEqual(
            self.service.activity("single-activity").state,
            ActivityState.COMPLETED.value,
        )

    def test_invalid_actor_save_does_not_replace_active_bundle(self):
        self.service.register_actor("worker", "worker")
        active = self.application.holder.current
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            self.service.save(path)
            import json
            data = json.loads(path.read_text(encoding="utf-8"))
            data["actors"]["actors"][0]["world_id"] = "missing"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(Exception):
                self.service.load(path)
        self.assertIs(self.application.holder.current, active)
        self.assertEqual(self.service.actor("worker").world_id, "world_actors")



    def test_tree_felling_uses_fixed_30_minute_duration_and_awards_one_log(self):
        self.service.register_actor("lumberjack", "worker", inventory_id="main")
        activity = self.service.start_tree_felling(
            "lumberjack", "woodland-oak-west-01", "main", "fell-1",
        )
        self.assertEqual(
            activity.end_tick - activity.start_tick,
            108_000,
        )
        self.assertEqual(activity.state, ActivityState.RUNNING.value)

        self.service.advance_game_time(107_999)
        self.assertEqual(
            self.service.activity("fell-1").state,
            ActivityState.RUNNING.value,
        )
        self.assertIsNone(self.inventory.get(ResourceType("log")))
        self.assertFalse(
            self.application.holder.current.felled_trees.is_felled(
                "woodland-oak-west-01",
            )
        )

        self.service.advance_game_time(1)
        completed = self.service.activity("fell-1")
        self.assertEqual(completed.state, ActivityState.COMPLETED.value)
        self.assertEqual(self.inventory.get(ResourceType("log")), Quantity(1, ResourceUnit.ITEM))
        self.assertTrue(
            self.application.holder.current.felled_trees.is_felled(
                "woodland-oak-west-01",
            )
        )
        self.assertIsNone(self.service.actor("lumberjack").activity_id)

    def test_running_tree_felling_restores_and_completes_after_save_load(self):
        self.service.register_actor("lumberjack", "worker", inventory_id="main")
        self.service.start_tree_felling(
            "lumberjack", "woodland-oak-west-01", "main", "fell-save-load",
        )
        self.service.advance_game_time(54_000)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tree-felling-save.json"
            self.service.save(path)
            self.service.load(path)

        restored = self.service.activity("fell-save-load")
        self.assertEqual(restored.state, ActivityState.RUNNING.value)
        self.assertEqual(restored.remaining_ticks, 54_000)
        self.service.advance_game_time(54_000)

        bundle = self.application.holder.current
        completed = self.service.activity("fell-save-load")
        self.assertEqual(
            completed.state,
            ActivityState.COMPLETED.value,
            f"Restored tree-felling activity did not complete: {completed}",
        )
        self.assertEqual(bundle.inventories["main"].get(ResourceType("log")), Quantity(1, ResourceUnit.ITEM))
        self.assertTrue(bundle.felled_trees.is_felled("woodland-oak-west-01"))

    def test_cancelled_tree_felling_does_not_award_log_or_fell_tree(self):
        self.service.register_actor("lumberjack", "worker", inventory_id="main")
        self.service.start_tree_felling(
            "lumberjack", "woodland-oak-west-01", "main", "fell-cancel",
        )
        cancelled = self.service.cancel_activity("fell-cancel", "player cancelled")
        self.assertEqual(cancelled.state, ActivityState.CANCELLED.value)
        self.service.advance_game_time(108_000)
        self.assertEqual(self.inventory.get(ResourceType("log")), 0)
        self.assertFalse(
            self.application.holder.current.felled_trees.is_felled(
                "woodland-oak-west-01",
            )
        )
        self.assertIsNone(self.service.actor("lumberjack").activity_id)

if __name__ == "__main__":
    unittest.main()
