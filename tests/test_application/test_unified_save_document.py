import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from application import GameSaveDocument, GameSaveFileAdapter, SaveJsonCodec, HexWorldSnapshot, FelledTreeSnapshot
from core.foundation import WorldId
from application.migrations import migrate_save_data
from application.save_file_adapter import SaveFileWriteError
from application.extended_persistence import SocialSnapshot
from application.social_runtime import SocialRuntime
from core.domain.spatial import ContinuousEntityPosition, WorldPoint
from npc import (
    BehaviorController, BehaviorState, CompanionCommand, CompanionRegistry,
    NPC, NPCRegistry,
)
from application.save_document import (
    SaveDocumentError,
    UnsupportedSaveSchemaError,
)
from core.application import GameSession
from core.persistence import CanonicalSessionState, PersistenceDocument
from core.simulation import SimulationRuntime
from resources import (
    GameplayPersistenceError,
    GameplaySnapshot,
    Inventory,
    ProductionJobManager,
    Quantity,
    ResourceType,
    ResourceUnit,
    WorldResourceNodeManager,
)


class TestUnifiedSaveDocument(unittest.TestCase):
    def _document(self):
        session = GameSession()
        session.simulation.advance_to(3)
        core = PersistenceDocument.from_state(CanonicalSessionState.from_session(session))

        wood = ResourceType("wood")
        inventory = Inventory()
        inventory.add(wood, Quantity(2, ResourceUnit.ITEM))
        jobs = ProductionJobManager(SimulationRuntime(start_tick=3))
        gameplay = GameplaySnapshot.from_runtime(
            {"main": inventory}, WorldResourceNodeManager(), jobs
        )
        return GameSaveDocument(core=core, gameplay=gameplay)

    def test_companion_wait_state_round_trips_inside_unified_save_document(self):
        document = self._document()
        npc = NPC(
            "guard", "Guard",
            behavior=BehaviorController(BehaviorState.FLEE),
        )
        companions = CompanionRegistry()
        companions.add("guard")
        wait_position = ContinuousEntityPosition(
            "starting_valley", WorldPoint(96.5, 32.25),
        )
        companions.set_command("guard", CompanionCommand.WAIT, wait_position)
        social = SocialRuntime(
            npcs=NPCRegistry((npc,)),
            companions=companions,
        )
        with_social = GameSaveDocument(
            core=document.core,
            gameplay=document.gameplay,
            social=SocialSnapshot.from_runtime(social),
        )

        decoded = SaveJsonCodec.decode(SaveJsonCodec.encode(with_social))
        restored = decoded.social.restore()

        self.assertEqual(
            restored.npcs.get("guard").behavior_state,
            BehaviorState.FLEE,
        )
        companion = restored.companions.get("guard")
        self.assertEqual(companion.command, CompanionCommand.WAIT)
        self.assertEqual(companion.wait_position, wait_position)

    def test_valid_document_preserves_inner_schemas(self):
        document = self._document()
        data = document.to_dict()

        self.assertEqual(data["schema"], "rpg-game-save")
        self.assertEqual(data["schema_version"], 4)
        self.assertEqual(data["core"]["schema"], "rpg-core")
        self.assertEqual(data["gameplay"]["schema"], "rpg-gameplay")

    def test_hex_world_snapshot_is_optional_and_round_trips(self):
        document = self._document()
        snapshot = HexWorldSnapshot(WorldId("save-world"), ())
        with_hex_world = GameSaveDocument(
            core=document.core,
            gameplay=document.gameplay,
            hex_world=snapshot,
        )

        decoded = SaveJsonCodec.decode(SaveJsonCodec.encode(with_hex_world))

        self.assertEqual(decoded.hex_world, snapshot)
        self.assertIsNone(GameSaveDocument.from_dict(document.to_dict()).hex_world)

    def test_felled_tree_snapshot_is_optional_and_round_trips(self):
        document = self._document()
        snapshot = FelledTreeSnapshot(("woodland-oak-east-01", "woodland-oak-west-01"))
        with_tree_state = GameSaveDocument(
            core=document.core,
            gameplay=document.gameplay,
            tree_state=snapshot,
        )

        decoded = SaveJsonCodec.decode(SaveJsonCodec.encode(with_tree_state))

        self.assertEqual(decoded.tree_state, snapshot)
        self.assertIsNone(GameSaveDocument.from_dict(document.to_dict()).tree_state)

    def test_felled_tree_snapshot_rejects_duplicate_or_unsorted_ids(self):
        data = self._document().to_dict()
        data["tree_state"] = {
            "schema": "rpg-felled-tree-state",
            "schema_version": 1,
            "felled_tree_ids": ["tree_b", "tree_a"],
        }
        with self.assertRaises(ValueError):
            GameSaveDocument.from_dict(data)

        data["tree_state"]["felled_tree_ids"] = ["tree_a", "tree_a"]
        with self.assertRaises(ValueError):
            GameSaveDocument.from_dict(data)

    def test_quest_graph_progress_is_optional_and_round_trips(self):
        document = self._document()
        progress = {
            "selected_branches": [{
                "source_quest_id": "quest_a",
                "branch_group": "ending",
                "target_quest_id": "quest_b",
            }]
        }
        with_progress = GameSaveDocument(
            core=document.core,
            gameplay=document.gameplay,
            quest_graph_progress=progress,
        )

        decoded = SaveJsonCodec.decode(SaveJsonCodec.encode(with_progress))

        self.assertEqual(decoded.quest_graph_progress, progress)
        self.assertIsNone(GameSaveDocument.from_dict(document.to_dict()).quest_graph_progress)

    def test_schema_and_versions_are_validated(self):
        data = self._document().to_dict()
        data["schema"] = "other"
        with self.assertRaises(SaveDocumentError):
            GameSaveDocument.from_dict(data)

        data = self._document().to_dict()
        data["schema_version"] = 5
        with self.assertRaises(UnsupportedSaveSchemaError):
            GameSaveDocument.from_dict(data)

        data = self._document().to_dict()
        data["core"]["schema_version"] = 2
        with self.assertRaises(Exception):
            GameSaveDocument.from_dict(data)

        data = self._document().to_dict()
        data["gameplay"]["schema_version"] = 2
        with self.assertRaises(GameplayPersistenceError):
            GameSaveDocument.from_dict(data)

    def test_tick_mismatch_and_missing_outer_fields_are_rejected(self):
        document = self._document()
        data = document.to_dict()
        data["gameplay"]["simulation_tick"] = 4
        with self.assertRaises(SaveDocumentError):
            GameSaveDocument.from_dict(data)

        data = document.to_dict()
        del data["gameplay"]
        with self.assertRaises(SaveDocumentError):
            GameSaveDocument.from_dict(data)

        data = document.to_dict()
        data["unexpected"] = True
        with self.assertRaises(SaveDocumentError):
            GameSaveDocument.from_dict(data)

    def test_codec_round_trip_is_deterministic(self):
        document = self._document()
        encoded = SaveJsonCodec.encode(document)
        decoded = SaveJsonCodec.decode(encoded)

        self.assertEqual(encoded, SaveJsonCodec.encode(decoded))
        self.assertEqual(encoded, SaveJsonCodec.encode(document))

    def test_codec_rejects_invalid_json_and_inner_documents(self):
        with self.assertRaises(SaveDocumentError):
            SaveJsonCodec.decode('{"schema":')

        data = self._document().to_dict()
        data["core"]["state"] = None
        with self.assertRaises(Exception):
            SaveJsonCodec.decode(json.dumps(data))

        data = self._document().to_dict()
        data["gameplay"] = {"schema": "rpg-gameplay", "schema_version": 1}
        with self.assertRaises(GameplayPersistenceError):
            SaveJsonCodec.decode(json.dumps(data))

    def test_file_adapter_round_trip(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            result = GameSaveFileAdapter.save(document, path)
            loaded = GameSaveFileAdapter.load(result)

        self.assertEqual(SaveJsonCodec.encode(document), SaveJsonCodec.encode(loaded))

    def test_existing_valid_save_is_backed_up_before_replacement(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            GameSaveFileAdapter.save(document, path)

            GameSaveFileAdapter.save(document, path)

            backup = GameSaveFileAdapter.backup_path(path)
            self.assertEqual(
                SaveJsonCodec.encode(GameSaveFileAdapter.load(backup)),
                SaveJsonCodec.encode(document),
            )
            self.assertEqual(
                SaveJsonCodec.encode(GameSaveFileAdapter.load(path)),
                SaveJsonCodec.encode(document),
            )

    def test_corrupt_primary_recovers_from_valid_backup_and_repairs_primary(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            backup = GameSaveFileAdapter.backup_path(path)
            backup.write_text(SaveJsonCodec.encode(document), encoding="utf-8")
            path.write_text('{"broken":', encoding="utf-8")

            loaded = GameSaveFileAdapter.load(path)

            self.assertEqual(
                SaveJsonCodec.encode(loaded),
                SaveJsonCodec.encode(document),
            )
            self.assertEqual(
                SaveJsonCodec.encode(GameSaveFileAdapter.load(path)),
                SaveJsonCodec.encode(document),
            )
            self.assertTrue(backup.is_file())

    def test_save_does_not_overwrite_valid_backup_with_corrupt_primary(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            backup = GameSaveFileAdapter.backup_path(path)
            backup.write_text(SaveJsonCodec.encode(document), encoding="utf-8")
            path.write_text('{"broken":', encoding="utf-8")

            GameSaveFileAdapter.save(document, path)

            self.assertEqual(
                SaveJsonCodec.encode(GameSaveFileAdapter.load(backup)),
                SaveJsonCodec.encode(document),
            )
            self.assertEqual(
                SaveJsonCodec.encode(GameSaveFileAdapter.load(path)),
                SaveJsonCodec.encode(document),
            )

    def test_invalid_primary_and_backup_raise_read_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            path.write_text('{"broken":', encoding="utf-8")
            GameSaveFileAdapter.backup_path(path).write_text(
                "also broken", encoding="utf-8"
            )

            with self.assertRaises(SaveDocumentError):
                GameSaveFileAdapter.load(path)

    def test_write_failure_preserves_existing_target_and_cleans_temp(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            GameSaveFileAdapter.save(document, path)
            previous = path.read_text(encoding="utf-8")

            with mock.patch(
                "application.save_file_adapter.os.replace",
                side_effect=OSError("replace failed"),
            ):
                with self.assertRaises(OSError):
                    GameSaveFileAdapter.save(document, path)

            self.assertEqual(path.read_text(encoding="utf-8"), previous)
            self.assertEqual(list(Path(directory).glob(".save.json.*.tmp")), [])


    def test_interrupted_final_replace_keeps_primary_and_recovery_copy(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            backup = GameSaveFileAdapter.backup_path(path)
            GameSaveFileAdapter.save(document, path)
            original_payload = path.read_text(encoding="utf-8")

            real_replace = __import__("os").replace
            replace_calls = 0

            def interrupt_primary_replace(source, target):
                nonlocal replace_calls
                replace_calls += 1
                if replace_calls == 2:
                    raise OSError("simulated interruption before primary replace")
                return real_replace(source, target)

            with mock.patch(
                "application.save_file_adapter.os.replace",
                side_effect=interrupt_primary_replace,
            ):
                with self.assertRaises(SaveFileWriteError):
                    GameSaveFileAdapter.save(document, path)

            self.assertEqual(replace_calls, 2)
            self.assertEqual(path.read_text(encoding="utf-8"), original_payload)
            self.assertTrue(backup.is_file())
            self.assertEqual(
                SaveJsonCodec.encode(GameSaveFileAdapter.load(backup)),
                original_payload,
            )
            self.assertEqual(list(Path(directory).glob(".save.json.*.tmp")), [])
            self.assertEqual(list(Path(directory).glob(".save.json.bak.*.tmp")), [])

    def test_orphan_cleanup_removes_only_old_save_and_backup_temp_files(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            backup = GameSaveFileAdapter.backup_path(path)
            primary_temp = Path(directory) / ".save.json.abandoned.tmp"
            backup_temp = Path(directory) / ".save.json.bak.abandoned.tmp"
            recent_temp = Path(directory) / ".save.json.active.tmp"
            unrelated_temp = Path(directory) / ".other-save.abandoned.tmp"
            primary_temp.write_text("partial", encoding="utf-8")
            backup_temp.write_text("partial", encoding="utf-8")
            recent_temp.write_text("in progress", encoding="utf-8")
            unrelated_temp.write_text("keep", encoding="utf-8")
            path.write_text(SaveJsonCodec.encode(document), encoding="utf-8")
            backup.write_text(SaveJsonCodec.encode(document), encoding="utf-8")
            old_time = 1_600_000_000
            for candidate in (primary_temp, backup_temp, unrelated_temp):
                os.utime(candidate, (old_time, old_time))

            removed = GameSaveFileAdapter.cleanup_orphaned_temporary_files(
                path, now=old_time + 10_000_000
            )

            self.assertEqual(set(removed), {primary_temp, backup_temp})
            self.assertTrue(path.is_file())
            self.assertTrue(backup.is_file())
            self.assertTrue(recent_temp.is_file())
            self.assertTrue(unrelated_temp.is_file())

    def test_save_cleans_stale_orphans_before_creating_new_temp(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            orphan = Path(directory) / ".save.json.crashed.tmp"
            orphan.write_text("partial", encoding="utf-8")
            old_time = 1_600_000_000
            os.utime(orphan, (old_time, old_time))

            GameSaveFileAdapter.save(document, path)

            self.assertFalse(orphan.exists())
            self.assertEqual(
                SaveJsonCodec.encode(GameSaveFileAdapter.load(path)),
                SaveJsonCodec.encode(document),
            )

    def test_directory_fsync_failure_is_reported_after_atomic_replace(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            with mock.patch.object(
                GameSaveFileAdapter,
                "_fsync_directory",
                side_effect=OSError("directory sync failed"),
            ):
                with self.assertRaises(SaveFileWriteError):
                    GameSaveFileAdapter.save(document, path)

            # Replacement already happened atomically; the error means the
            # directory entry could not be confirmed durable across power loss.
            self.assertEqual(
                SaveJsonCodec.encode(GameSaveFileAdapter.load(path)),
                SaveJsonCodec.encode(document),
            )

    def test_directory_fsync_runs_after_backup_and_primary_replacements(self):
        document = self._document()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            GameSaveFileAdapter.save(document, path)

            with mock.patch.object(
                GameSaveFileAdapter, "_fsync_directory"
            ) as sync_directory:
                GameSaveFileAdapter.save(document, path)

            self.assertEqual(sync_directory.call_count, 2)
            self.assertTrue(all(call.args == (Path(directory),) for call in sync_directory.call_args_list))

    def test_orphan_cleanup_rejects_unsafe_age_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "save.json"
            with self.assertRaises(ValueError):
                GameSaveFileAdapter.cleanup_orphaned_temporary_files(
                    path, older_than_seconds=0
                )

    def test_legacy_version_one_envelope_migrates_to_v3_without_container_or_hex_data(self):
        data = self._document().to_dict()
        data["schema_version"] = 1

        migrated = GameSaveDocument.from_dict(data)

        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(migrated.schema_version, 4)
        self.assertIsNone(migrated.containers)
        self.assertIsNone(migrated.hex_world)
        self.assertIsNone(migrated.tree_state)

    def test_legacy_version_zero_envelope_migrates_without_mutating_input(self):
        data = self._document().to_dict()
        data["schema_version"] = 0

        migrated = GameSaveDocument.from_dict(data)

        self.assertEqual(data["schema_version"], 0)
        self.assertEqual(migrated.schema_version, 4)
        self.assertEqual(
            SaveJsonCodec.encode(migrated),
            SaveJsonCodec.encode(self._document()),
        )


    def test_save_migration_does_not_reconstruct_legacy_npc_positions(self):
        original = {
            "schema_version": 2,
            "social": {
                "npcs": [
                    {"npc_id": "warden_lyra", "position": {"x": 0, "y": 0}},
                    {"npc_id": "village_carpenter"},
                ]
            },
        }

        migrated = migrate_save_data(original)

        self.assertEqual(migrated["schema_version"], 4)
        self.assertIsNone(migrated["hex_world"])
        self.assertEqual(migrated["social"], original["social"])
        self.assertEqual(original["social"]["npcs"][0]["position"], {"x": 0, "y": 0})
        self.assertNotIn("position", migrated["social"]["npcs"][1])

if __name__ == "__main__":
    unittest.main()
