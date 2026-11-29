"""Data-driven content loading for the playable starter slice."""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass, fields
from pathlib import Path
from types import MappingProxyType

from application import GameplayService
from core.errors import RPGError
from core.entity import Entity, EntityType
from containers import ContainerDefinition, ContainerInstance
from .production_facility import ProductionFacility
from core.domain.physics import CircleShape, PhysicsBodyDefinition
from core.domain.spatial import LocalHexPosition, WorldPoint
from core.domain import StructureDefinitionCatalog, StructurePartDefinition, StructureGeometryDefinition, StructureConnectionPort
from application.content_loader import ContentPackageError, load_content_package
from character import (
    Ability, Attribute, CharacterClass, CharacterFactory, Race,
    EquipmentSlot, ItemDefinition,
)
from npc import BehaviorController, BehaviorState, Faction, NPC
from economy import Currency, Money, MarketProfile, MarketCatalogEntry
from quests import Dialogue, DialogueChoice, DialogueNode, Objective, ObjectiveType, Quest, Reward
from core.domain.movement import MovementConfig
from resources import (
    Inventory,
    Quantity,
    Recipe,
    ResourceDefinition,
    ResourceType,
    ResourceUnit,
    WorldResourceNode,
)


CONTENT_SCHEMA_VERSION = 1
CONTENT_ROOT = Path(__file__).resolve().parent.parent / "content"
ACTIVE_PACKAGE_CONFIG = "active_package.json"


def _resolve_content_package_path(package_path: str | Path | None = None) -> Path:
    """Resolve an explicit package path or the package selected by content config."""
    roots = (CONTENT_ROOT, Path(sys.prefix) / "content")
    if package_path is not None:
        requested = Path(package_path).expanduser()
        candidates = (requested,) if requested.is_absolute() else tuple(root / requested for root in roots)
        for candidate in candidates:
            if (candidate / "manifest.json").is_file():
                return candidate.resolve()
        raise ContentDefinitionError(f"Content package was not found: {package_path}")

    for root in roots:
        config_path = root / ACTIVE_PACKAGE_CONFIG
        if not config_path.is_file():
            continue
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ContentDefinitionError("Active content package configuration could not be loaded.") from error
        if not isinstance(config, dict) or type(config.get("schema_version")) is not int or config.get("schema_version") != CONTENT_SCHEMA_VERSION:
            raise ContentDefinitionError("Active content package configuration has an unsupported schema.")
        relative = config.get("package_path")
        if not isinstance(relative, str) or not relative.strip():
            raise ContentDefinitionError("Active content package path must be a non-empty string.")
        selected = (root / relative).resolve()
        if not selected.is_relative_to(root.resolve()):
            raise ContentDefinitionError("Active content package path escapes the content directory.")
        if not (selected / "manifest.json").is_file():
            raise ContentDefinitionError(f"Active content package was not found: {relative}")
        return selected
    raise ContentDefinitionError("No active content package is configured.")




@dataclass(frozen=True)
class StarterContentIds:
    world_id: str | None = None
    hero_id: str | None = None

class ContentDefinitionError(ValueError, RPGError):
    """Raised when a content definition cannot safely enter the runtime."""


def _read_json_definition(source: Path, label: str) -> dict:
    try:
        definition = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContentDefinitionError(f"{label} could not be loaded: {source}") from error
    if not isinstance(definition, dict):
        raise ContentDefinitionError(f"{label} must be a JSON object.")
    return definition


def _string_list_field(record: dict, field_name: str, owner: str) -> tuple[str, ...]:
    """Read an optional JSON list whose entries must be non-empty strings."""
    values = record.get(field_name, [])
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not value.strip()
        for value in values
    ):
        raise ContentDefinitionError(
            f"{owner} {field_name} must be a list of non-empty strings."
        )
    return tuple(values)


def _container_definition_from_record(record: dict) -> ContainerDefinition:
    tag_fields = (
        "allowed_item_tags", "denied_item_tags",
        "allowed_resource_tags", "denied_resource_tags",
        "allowed_container_tags", "denied_container_tags",
        "container_tags",
    )
    tags = {
        field_name: _string_list_field(
            record, field_name, f"Container '{record['container_id']}'"
        )
        for field_name in tag_fields
    }
    return ContainerDefinition(
        definition_id=record["definition_id"],
        name=record["name"],
        empty_weight_kg=record.get("empty_weight_kg", 0.0),
        outer_volume_liters=record.get("outer_volume_liters", 0.0),
        max_contents_weight_kg=record.get("max_contents_weight_kg"),
        max_slots=record.get("max_slots"),
        max_contents_volume_liters=record.get("max_contents_volume_liters"),
        nesting_enabled=record.get("nesting_enabled", True),
        max_nesting_depth=record.get("max_nesting_depth", 1),
        allowed_item_tags=tags["allowed_item_tags"],
        denied_item_tags=tags["denied_item_tags"],
        allowed_resource_tags=tags["allowed_resource_tags"],
        denied_resource_tags=tags["denied_resource_tags"],
        allowed_container_tags=tags["allowed_container_tags"],
        denied_container_tags=tags["denied_container_tags"],
        container_tags=tags["container_tags"],
        break_profile_id=record.get("break_profile_id"),
    )


def _load_package_file(key: str, package_path: str | Path | None = None) -> dict:
    package_root = _resolve_content_package_path(package_path)
    try:
        package = load_content_package(package_root)
        return package.files[key]
    except (ContentPackageError, KeyError) as error:
        raise ContentDefinitionError(
            f"Content package file '{key}' could not be loaded."
        ) from error


def load_starter_content(path: str | Path | None = None, *, package_path: str | Path | None = None) -> dict:
    """Load and validate the starter world definition from the active content package."""
    definition = (
        _load_package_file("starter", package_path)
        if path is None
        else _read_json_definition(Path(path), "Content definition")
    )
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != CONTENT_SCHEMA_VERSION:
        raise ContentDefinitionError("Unsupported content definition schema version.")
    required = {"ids", "world", "character"}
    missing = sorted(required - definition.keys())
    if missing:
        raise ContentDefinitionError(
            f"Content definition is missing sections: {', '.join(missing)}"
        )

    configured_ids = definition["ids"]
    expected_id_fields = {field.name for field in fields(StarterContentIds)}
    if (
        not isinstance(configured_ids, dict)
        or set(configured_ids) != expected_id_fields
    ):
        raise ContentDefinitionError(
            "Content ids must match StarterContentIds fields."
        )
    for key, value in configured_ids.items():
        if not isinstance(value, str) or not value.strip():
            raise ContentDefinitionError(
                f"Content id '{key}' must be a non-empty string."
            )

    world = definition["world"]
    if not isinstance(world, dict):
        raise ContentDefinitionError("Starter world must be an object.")
    if not isinstance(world.get("name"), str) or not world["name"].strip():
        raise ContentDefinitionError("Starter world name must be a non-empty string.")
    for dimension in ("width", "height"):
        value = world.get(dimension)
        if value is not None and (type(value) is not int or value <= 0):
            raise ContentDefinitionError(
                f"Starter world {dimension} must be a positive integer when provided."
            )

    character = definition["character"]
    if not isinstance(character, dict):
        raise ContentDefinitionError("Starter character must be an object.")
    if not isinstance(character.get("name"), str) or not character["name"].strip():
        raise ContentDefinitionError(
            "Starter character name must be a non-empty string."
        )
    for reference in ("race", "class"):
        value = character.get(reference)
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("id"), str)
            or not value["id"].strip()
        ):
            raise ContentDefinitionError(
                f"Starter character {reference} must reference a non-empty id."
            )

    hex_start = world.get("hex_start")
    if hex_start is not None and not isinstance(hex_start, dict):
        raise ContentDefinitionError("Starter world hex_start must be an object when provided.")

    dialogue = definition.get("dialogue")
    if dialogue is not None and not isinstance(dialogue, dict):
        raise ContentDefinitionError("Starter dialogue must be an object when provided.")

    production = definition.get("production", {})
    if not isinstance(production, dict):
        raise ContentDefinitionError("Starter production content must be an object.")

    markets = definition.get("markets", [])
    if not isinstance(markets, list) or any(
        not isinstance(record, dict) for record in markets
    ):
        raise ContentDefinitionError(
            "Starter markets must be a list of objects when provided."
        )
    market_ids = set()
    for index, market in enumerate(markets):
        for key in (
            "market_id", "location_id", "npc_id",
            "merchant_id", "inventory_id",
        ):
            value = market.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ContentDefinitionError(
                    f"Market record at index {index} has an invalid {key}."
                )
        if market["market_id"] in market_ids:
            raise ContentDefinitionError(
                f"Duplicate market id: {market['market_id']}"
            )
        market_ids.add(market["market_id"])
        restock_interval = market.get("restock_interval")
        if (
            isinstance(restock_interval, bool)
            or not isinstance(restock_interval, int)
            or restock_interval <= 0
        ):
            raise ContentDefinitionError(
                f"Market '{market['market_id']}' restock_interval must be positive."
            )
        visible_products = market.get("visible_products", 4)
        if (
            isinstance(visible_products, bool)
            or not isinstance(visible_products, int)
            or visible_products <= 0
        ):
            raise ContentDefinitionError(
                f"Market '{market['market_id']}' visible_products must be positive."
            )
        dialogue = market.get("dialogue")
        if not isinstance(dialogue, dict):
            raise ContentDefinitionError(
                f"Market '{market['market_id']}' must define a dialogue object."
            )
        catalog = market.get("catalog")
        if not isinstance(catalog, list) or not catalog:
            raise ContentDefinitionError(
                f"Market '{market['market_id']}' catalog must be a non-empty list."
            )
        catalog_resources = set()
        for entry_index, entry in enumerate(catalog):
            if not isinstance(entry, dict):
                raise ContentDefinitionError(
                    f"Market '{market['market_id']}' catalog entry {entry_index} must be an object."
                )
            for key in ("resource_type", "currency"):
                value = entry.get(key, "gold") if key == "currency" else entry.get(key)
                if not isinstance(value, str) or not value.strip():
                    raise ContentDefinitionError(
                        f"Market '{market['market_id']}' catalog entry {entry_index} has an invalid {key}."
                    )
            resource_type = entry["resource_type"]
            if resource_type in catalog_resources:
                raise ContentDefinitionError(
                    f"Market '{market['market_id']}' has duplicate catalog resource '{resource_type}'."
                )
            catalog_resources.add(resource_type)
            base_price = entry.get("base_price")
            if isinstance(base_price, bool) or not isinstance(base_price, int) or base_price < 0:
                raise ContentDefinitionError(
                    f"Market '{market['market_id']}' catalog entry {entry_index} has an invalid base_price."
                )
            for key in ("min_quantity", "max_quantity"):
                value = entry.get(key)
                if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                    raise ContentDefinitionError(
                        f"Market '{market['market_id']}' catalog entry {entry_index} has an invalid {key}."
                    )
            if entry["max_quantity"] < entry["min_quantity"]:
                raise ContentDefinitionError(
                    f"Market '{market['market_id']}' catalog entry {entry_index} has reversed quantity bounds."
                )

    trade_partners = definition.get("trade_partners", [])
    if not isinstance(trade_partners, list) or any(
        not isinstance(record, dict) for record in trade_partners
    ):
        raise ContentDefinitionError(
            "Starter trade_partners must be a list of objects when provided."
        )
    for index, partner in enumerate(trade_partners):
        for key in ("npc_id", "merchant_id", "inventory_id"):
            value = partner.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ContentDefinitionError(
                    f"Trade partner record at index {index} has an invalid {key}."
                )
        if not isinstance(partner.get("dialogue"), dict):
            raise ContentDefinitionError(
                f"Trade partner '{partner['npc_id']}' must define a dialogue object."
            )
        accepted_resources = partner.get("accepted_resources")
        if not isinstance(accepted_resources, list) or any(
            not isinstance(value, str) or not value.strip()
            for value in accepted_resources
        ):
            raise ContentDefinitionError(
                f"Trade partner '{partner['npc_id']}' accepted_resources must be a list of strings."
            )
        if len(accepted_resources) != len(set(accepted_resources)):
            raise ContentDefinitionError(
                f"Trade partner '{partner['npc_id']}' accepted_resources must be unique."
            )
        initial_gold = partner.get("initial_gold")
        if isinstance(initial_gold, bool) or not isinstance(initial_gold, int) or initial_gold < 0:
            raise ContentDefinitionError(
                f"Trade partner '{partner['npc_id']}' initial_gold must be non-negative."
            )
        buyback_rate = partner.get("buyback_rate", 50)
        if (
            isinstance(buyback_rate, bool)
            or not isinstance(buyback_rate, int)
            or not 1 <= buyback_rate <= 100
        ):
            raise ContentDefinitionError(
                f"Trade partner '{partner['npc_id']}' buyback_rate must be between 1 and 100."
            )
        unit_prices = partner.get("unit_prices", {})
        if not isinstance(unit_prices, dict) or any(
            not isinstance(resource_id, str) or not resource_id.strip()
            or isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0
            for resource_id, amount in unit_prices.items()
        ):
            raise ContentDefinitionError(
                f"Trade partner '{partner['npc_id']}' unit_prices must map resource IDs to positive integers."
            )

    faction = definition.get("faction")
    if faction is not None and (
        not isinstance(faction, dict)
        or not isinstance(faction.get("name"), str)
        or not faction["name"].strip()
    ):
        raise ContentDefinitionError(
            "Starter faction must define a non-empty name when provided."
        )
    return definition


def load_opening_content(path: str | Path | None = None, *, package_path: str | Path | None = None) -> dict:
    """Load only the definition sections required before character creation."""
    return load_starter_content(path, package_path=package_path)


def load_npc_definitions(path: str | Path | None = None, *, package_path: str | Path | None = None) -> tuple[dict, ...]:
    """Load NPC records from the content package or an explicit JSON file."""
    definition = (
        _load_package_file("npcs", package_path)
        if path is None
        else _read_json_definition(Path(path), "NPC definition")
    )
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != CONTENT_SCHEMA_VERSION:
        raise ContentDefinitionError("Unsupported NPC definition schema version.")
    records = definition.get("npcs")
    if not isinstance(records, list):
        raise ContentDefinitionError("NPC definitions must contain an 'npcs' list.")

    npc_ids: set[str] = set()
    dialogue_ids: set[str] = set()
    allowed_phases = {"opening", "gameplay"}
    required_fields = {"id", "name", "role", "load_phase"}
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ContentDefinitionError(f"NPC record at index {index} must be an object.")
        missing = sorted(required_fields - record.keys())
        if missing:
            raise ContentDefinitionError(
                f"NPC record at index {index} is missing fields: {', '.join(missing)}"
            )
        npc_id = record["id"]
        if not isinstance(npc_id, str) or not npc_id.strip():
            raise ContentDefinitionError(f"NPC record at index {index} has an invalid id.")
        if npc_id in npc_ids:
            raise ContentDefinitionError(f"Duplicate NPC id: {npc_id}")
        npc_ids.add(npc_id)
        dialogue_id = record.get("dialogue_id")
        if dialogue_id is not None:
            if not isinstance(dialogue_id, str) or not dialogue_id.strip():
                raise ContentDefinitionError(
                    f"NPC '{npc_id}' has an invalid dialogue_id."
                )
            if dialogue_id in dialogue_ids:
                raise ContentDefinitionError(
                    f"Duplicate NPC dialogue id: {dialogue_id}"
                )
            dialogue_ids.add(dialogue_id)
        for field in ("name", "role"):
            if not isinstance(record[field], str) or not record[field].strip():
                raise ContentDefinitionError(f"NPC '{npc_id}' has an invalid {field}.")
        if record["load_phase"] not in allowed_phases:
            raise ContentDefinitionError(
                f"NPC '{npc_id}' has an unsupported load phase."
            )
        behavior_state = record.get("behavior_state", BehaviorState.IDLE.value)
        if behavior_state not in {state.value for state in BehaviorState}:
            raise ContentDefinitionError(
                f"NPC '{npc_id}' has an unsupported behavior_state."
            )
        patrol_route = record.get("patrol_route", [])
        if not isinstance(patrol_route, list):
            raise ContentDefinitionError(f"NPC '{npc_id}' patrol_route must be a list.")
        if patrol_route and len(patrol_route) < 2:
            raise ContentDefinitionError(f"NPC '{npc_id}' patrol_route requires at least two waypoints.")
        for waypoint in patrol_route:
            if (
                not isinstance(waypoint, list) or len(waypoint) != 2
                or type(waypoint[0]) is not int or type(waypoint[1]) is not int
            ):
                raise ContentDefinitionError(
                    f"NPC '{npc_id}' patrol waypoints must be integer [q, r] pairs."
                )
        interval = record.get("patrol_interval_seconds", 0.5)
        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or not math.isfinite(interval)
            or interval <= 0
        ):
            raise ContentDefinitionError(
                f"NPC '{npc_id}' patrol_interval_seconds must be positive and finite."
            )
        faction_ids = record.get("faction_ids", [])
        if (
            not isinstance(faction_ids, list)
            or any(not isinstance(value, str) or not value.strip() for value in faction_ids)
        ):
            raise ContentDefinitionError(f"NPC '{npc_id}' has invalid faction ids.")
        physics = record.get("physics")
        if physics is not None:
            if not isinstance(physics, dict):
                raise ContentDefinitionError(f"NPC '{npc_id}' physics must be an object.")
            if physics.get("shape") != "circle":
                raise ContentDefinitionError(f"NPC '{npc_id}' physics shape must be 'circle'.")
            radius = physics.get("radius")
            try:
                valid_radius = (
                    not isinstance(radius, bool)
                    and isinstance(radius, (int, float))
                    and math.isfinite(radius)
                    and radius > 0
                )
            except OverflowError:
                valid_radius = False
            if not valid_radius:
                raise ContentDefinitionError(f"NPC '{npc_id}' physics radius must be finite and positive.")

    return tuple(records)

def _id_resolver(definition: dict, ids: StarterContentIds):
    configured = definition["ids"]
    valid_fields = {field.name for field in fields(StarterContentIds)}
    if set(configured) != valid_fields:
        raise ContentDefinitionError("Content ids must match StarterContentIds fields.")
    replacements = {key: getattr(ids, key) or configured[key] for key in valid_fields}
    return lambda key: replacements.get(key, key)


def load_character_definitions(path: str | Path | None = None, *, package_path: str | Path | None = None) -> dict:
    """Load and validate reusable race, class and ability definitions."""
    definition = _load_package_file("characters", package_path) if path is None else _read_json_definition(Path(path), "Character definition")
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != CONTENT_SCHEMA_VERSION:
        raise ContentDefinitionError("Unsupported character definition schema version.")
    for section in ("races", "classes"):
        records = definition.get(section)
        if not isinstance(records, list):
            raise ContentDefinitionError(f"Character definitions must contain a '{section}' list.")
        seen: set[str] = set()
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                raise ContentDefinitionError(f"{section} record at index {index} must be an object.")
            record_id, name = record.get("id"), record.get("name")
            if not isinstance(record_id, str) or not record_id.strip() or not isinstance(name, str) or not name.strip():
                raise ContentDefinitionError(f"{section} record at index {index} has invalid identity fields.")
            if record_id in seen:
                raise ContentDefinitionError(f"Duplicate {section[:-1]} id: {record_id}")
            seen.add(record_id)
            abilities = record.get("abilities", [])
            if not isinstance(abilities, list):
                raise ContentDefinitionError(f"{section[:-1]} '{record_id}' abilities must be a list.")
            for ability in abilities:
                if not isinstance(ability, dict) or not isinstance(ability.get("id"), str) or not ability["id"].strip() or not isinstance(ability.get("name"), str) or not ability["name"].strip():
                    raise ContentDefinitionError(f"{section[:-1]} '{record_id}' has an invalid ability.")
            if section == "races":
                modifiers = record.get("attribute_modifiers", {})
                if not isinstance(modifiers, dict):
                    raise ContentDefinitionError(f"Race '{record_id}' attribute_modifiers must be an object.")
                for attribute, amount in modifiers.items():
                    try:
                        Attribute(attribute)
                    except ValueError as error:
                        raise ContentDefinitionError(f"Race '{record_id}' has an unknown attribute: {attribute}") from error
                    if isinstance(amount, bool) or not isinstance(amount, int):
                        raise ContentDefinitionError(f"Race '{record_id}' has an invalid attribute modifier.")
            else:
                hit_points = record.get("hit_points", 10)
                ranks = record.get("skill_ranks", {})
                if isinstance(hit_points, bool) or not isinstance(hit_points, int) or hit_points <= 0:
                    raise ContentDefinitionError(f"Class '{record_id}' hit_points must be positive.")
                if not isinstance(ranks, dict) or any(not isinstance(key, str) or not key.strip() or isinstance(value, bool) or not isinstance(value, int) or value < 0 for key, value in ranks.items()):
                    raise ContentDefinitionError(f"Class '{record_id}' has invalid skill ranks.")
    return definition


def _build_character_factory(character_data: dict, character_definitions: dict) -> CharacterFactory:
    def abilities(records):
        return tuple(
            Ability(item["id"], item["name"], item.get("description", ""))
            for item in records
        )

    races = {
        record["id"]: Race(
            record["id"], record["name"],
            record.get("attribute_modifiers", {}),
            abilities(record.get("abilities", ())),
        )
        for record in character_definitions["races"]
    }
    classes = {
        record["id"]: CharacterClass(
            record["id"], record["name"],
            hit_points=record.get("hit_points", 10),
            skill_ranks=record.get("skill_ranks", {}),
            abilities=abilities(record.get("abilities", ())),
        )
        for record in character_definitions["classes"]
    }
    if character_data["race"]["id"] not in races or character_data["class"]["id"] not in classes:
        raise ContentDefinitionError("Starter character references an undefined race or class.")
    return CharacterFactory(races, classes)



def _build_dialogue_from_definition(dialogue_data: dict, speaker_id: str) -> Dialogue:
    """Validate untrusted JSON dialogue records before creating runtime objects."""
    if not isinstance(dialogue_data, dict):
        raise ContentDefinitionError("Dialogue definition must be an object.")

    dialogue_id = dialogue_data.get("id")
    start_node_id = dialogue_data.get("start_node")
    raw_nodes = dialogue_data.get("nodes")
    if not isinstance(dialogue_id, str) or not dialogue_id.strip():
        raise ContentDefinitionError("Dialogue id must be a non-empty string.")
    if not isinstance(start_node_id, str) or not start_node_id.strip():
        raise ContentDefinitionError("Dialogue start_node must be a non-empty string.")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise ContentDefinitionError("Dialogue nodes must be a non-empty list.")

    node_ids: set[str] = set()
    pending_next_ids: set[str] = set()
    nodes: list[DialogueNode] = []

    for node_index, node_data in enumerate(raw_nodes):
        if not isinstance(node_data, dict):
            raise ContentDefinitionError(
                f"Dialogue node at index {node_index} must be an object."
            )
        node_id = node_data.get("id")
        text = node_data.get("text")
        node_speaker_id = node_data.get("speaker")
        raw_choices = node_data.get("choices", [])
        if not isinstance(node_id, str) or not node_id.strip():
            raise ContentDefinitionError(
                f"Dialogue node at index {node_index} has an invalid id."
            )
        if node_id in node_ids:
            raise ContentDefinitionError(f"Duplicate dialogue node id: {node_id}")
        if not isinstance(text, str) or not text.strip():
            raise ContentDefinitionError(f"Dialogue node {node_id} has no text.")
        if node_speaker_id is not None and node_speaker_id != speaker_id:
            raise ContentDefinitionError(
                f"Dialogue node {node_id} references speaker '{node_speaker_id}' "
                f"but its owning NPC is '{speaker_id}'."
            )
        if not isinstance(raw_choices, list):
            raise ContentDefinitionError(
                f"Dialogue choices for node {node_id} must be a list."
            )

        node_ids.add(node_id)
        choice_ids: set[str] = set()
        choices: list[DialogueChoice] = []
        for choice_index, choice_data in enumerate(raw_choices):
            if not isinstance(choice_data, dict):
                raise ContentDefinitionError(
                    f"Choice {choice_index} in node {node_id} must be an object."
                )
            choice_id = choice_data.get("id")
            choice_text = choice_data.get("text")
            next_node_id = choice_data.get("next")
            action = choice_data.get("action")
            if not isinstance(choice_id, str) or not choice_id.strip():
                raise ContentDefinitionError(
                    f"Choice {choice_index} in node {node_id} has an invalid id."
                )
            if choice_id in choice_ids:
                raise ContentDefinitionError(
                    f"Duplicate choice id {choice_id} in dialogue node {node_id}."
                )
            if not isinstance(choice_text, str) or not choice_text.strip():
                raise ContentDefinitionError(
                    f"Choice {choice_id} in node {node_id} has no text."
                )
            if next_node_id is not None and (
                not isinstance(next_node_id, str) or not next_node_id.strip()
            ):
                raise ContentDefinitionError(
                    f"Choice {choice_id} in node {node_id} has an invalid next node."
                )
            if action is not None and (
                not isinstance(action, str) or not action.strip()
            ):
                raise ContentDefinitionError(
                    f"Choice {choice_id} in node {node_id} has an invalid action."
                )
            choice_ids.add(choice_id)
            if next_node_id is not None:
                pending_next_ids.add(next_node_id)
            choices.append(
                DialogueChoice(
                    choice_id=choice_id,
                    text=choice_text,
                    next_node_id=next_node_id,
                    action=action,
                )
            )

        nodes.append(
            DialogueNode(
                node_id=node_id,
                speaker_id=speaker_id,
                text=text,
                choices=tuple(choices),
            )
        )

    missing_nodes = sorted(pending_next_ids - node_ids)
    if start_node_id not in node_ids:
        raise ContentDefinitionError(
            f"Dialogue start node does not exist: {start_node_id}"
        )
    if missing_nodes:
        raise ContentDefinitionError(
            "Dialogue choices reference missing nodes: " + ", ".join(missing_nodes)
        )

    return Dialogue(dialogue_id, tuple(nodes), start_node_id)



def load_quest_definitions(path: str | Path | None = None, *, package_path: str | Path | None = None) -> tuple[dict, ...]:
    """Load and validate declarative quest and dialogue records."""
    definition = _load_package_file("quests", package_path) if path is None else _read_json_definition(Path(path), "Quest definition")
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != CONTENT_SCHEMA_VERSION:
        raise ContentDefinitionError("Unsupported quest definition schema version.")
    records = definition.get("quests")
    if not isinstance(records, list):
        raise ContentDefinitionError("Quest definitions must contain a 'quests' list.")
    quest_ids: set[str] = set()
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ContentDefinitionError(f"Quest record at index {index} must be an object.")
        quest_id, title, giver = record.get("id"), record.get("title"), record.get("giver_npc_id")
        if not all(isinstance(value, str) and value.strip() for value in (quest_id, title, giver)):
            raise ContentDefinitionError(f"Quest record at index {index} has invalid identity fields.")
        if quest_id in quest_ids:
            raise ContentDefinitionError(f"Duplicate quest id: {quest_id}")
        quest_ids.add(quest_id)
        if not isinstance(record.get("sequential_objectives", False), bool):
            raise ContentDefinitionError(f"Quest '{quest_id}' sequential_objectives must be boolean.")
        objectives = record.get("objectives")
        if not isinstance(objectives, list) or not objectives:
            raise ContentDefinitionError(f"Quest '{quest_id}' must define at least one objective.")
        objective_ids: set[str] = set()
        for objective in objectives:
            if not isinstance(objective, dict):
                raise ContentDefinitionError(f"Quest '{quest_id}' objective must be an object.")
            objective_id = objective.get("id")
            if not isinstance(objective_id, str) or not objective_id.strip() or objective_id in objective_ids:
                raise ContentDefinitionError(f"Quest '{quest_id}' has an invalid or duplicate objective id.")
            objective_ids.add(objective_id)
            if not isinstance(objective.get("description"), str) or not objective["description"].strip():
                raise ContentDefinitionError(f"Quest '{quest_id}' objective '{objective_id}' has no description.")
            try:
                ObjectiveType(objective.get("type"))
            except (TypeError, ValueError) as error:
                raise ContentDefinitionError(f"Quest '{quest_id}' objective '{objective_id}' has an invalid type.") from error
            required_count = objective.get("required", 1)
            if isinstance(required_count, bool) or not isinstance(required_count, int) or required_count < 1:
                raise ContentDefinitionError(f"Quest '{quest_id}' objective '{objective_id}' has invalid required count.")
            if not isinstance(objective.get("optional", False), bool):
                raise ContentDefinitionError(f"Quest '{quest_id}' objective '{objective_id}' optional must be boolean.")
        reward = record.get("reward", {})
        if not isinstance(reward, dict):
            raise ContentDefinitionError(f"Quest '{quest_id}' reward must be an object.")
        for key in ("experience", "currency"):
            amount = reward.get(key, 0)
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
                raise ContentDefinitionError(f"Quest '{quest_id}' reward '{key}' must be a non-negative integer.")
        for key, id_key, amount_key in (("items", "id", "quantity"), ("reputation", "id", "amount")):
            entries = reward.get(key, [])
            if not isinstance(entries, list):
                raise ContentDefinitionError(f"Quest '{quest_id}' reward '{key}' must be a list.")
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get(id_key), str) or not entry[id_key].strip():
                    raise ContentDefinitionError(f"Quest '{quest_id}' has an invalid '{key}' reward entry.")
                amount = entry.get(amount_key)
                minimum_amount = 1 if key == "items" else 0
                if (
                    isinstance(amount, bool)
                    or not isinstance(amount, int)
                    or amount < minimum_amount
                ):
                    raise ContentDefinitionError(f"Quest '{quest_id}' has an invalid '{key}' reward amount.")
        dialogue = record.get("dialogue")
        if dialogue is not None and not isinstance(dialogue, dict):
            raise ContentDefinitionError(f"Quest '{quest_id}' dialogue must be an object.")
    return tuple(records)


def _content_application(service):
    """Resolve the application for trusted content-composition code only."""
    application = getattr(service, "_application", None)
    if application is None:
        application = getattr(service, "application", None)
    if application is None:
        raise ContentDefinitionError("Gameplay application is unavailable during content composition.")
    return application


def _register_quest_content(service, records) -> None:
    """Create generic quest aggregates and dialogue graphs from package data."""
    for record in records:
        objectives = tuple(
            Objective(
                item["id"], item["description"], ObjectiveType(item["type"]),
                target_id=item.get("target_id"), required=item.get("required", 1),
                optional=item.get("optional", False),
            )
            for item in record["objectives"]
        )
        reward_data = record.get("reward", {})
        reward = Reward(
            experience=reward_data.get("experience", 0),
            currency=reward_data.get("currency", 0),
            items=tuple((item["id"], item["quantity"]) for item in reward_data.get("items", ())),
            reputation=tuple((item["id"], item["amount"]) for item in reward_data.get("reputation", ())),
        )
        quest = Quest(
            record["id"], record["title"], objectives, reward,
            sequential_objectives=record.get("sequential_objectives", False),
            giver_npc_id=record["giver_npc_id"],
        )
        existing = _content_application(service).holder.current.quest_log.get(quest.quest_id)
        if existing is None:
            service.register_quest_definition(quest)
        dialogue_data = record.get("dialogue")
        if dialogue_data is not None and _content_application(service).holder.current.social.dialogues.get(dialogue_data.get("id")) is None:
            service.register_dialogue(_build_dialogue_from_definition(dialogue_data, record["giver_npc_id"]))



def _build_npc_physics_body(npc_data: dict) -> PhysicsBodyDefinition | None:
    """Build an NPC-owned immutable body from its optional content definition."""
    physics = npc_data.get("physics")
    if physics is None:
        return None
    return PhysicsBodyDefinition(
        body_id=npc_data["id"],
        collider=CircleShape(radius=physics["radius"]),
    )


def _register_npcs_for_phase(service, npc_definitions, phase: str, resolve_id):
    """Register NPC domain records and their matching world-actor identities."""
    bundle = _content_application(service).holder.current
    world = _content_application(service).aktif_dunya()
    if world is None:
        raise ContentDefinitionError(
            "An active world is required before registering NPC content."
        )

    for npc_data in npc_definitions:
        if npc_data["load_phase"] != phase:
            continue
        npc_id = npc_data["id"]
        if bundle.social.npcs.get(npc_id) is None:
            service.register_npc(
                NPC(
                    npc_id,
                    npc_data["name"],
                    npc_data["role"],
                    tuple(resolve_id(value) for value in npc_data.get("faction_ids", ())),
                    behavior=BehaviorController(
                        BehaviorState(npc_data.get("behavior_state", "idle"))
                    ),
                    physics_body=_build_npc_physics_body(npc_data),
                    patrol_route=tuple(
                        LocalHexPosition(q, r)
                        for q, r in npc_data.get("patrol_route", ())
                    ),
                    patrol_interval_seconds=npc_data.get(
                        "patrol_interval_seconds", 0.5,
                    ),
                )
            )

        # NPCRegistry owns social/behaviour data, while WorldActorRegistry owns
        # the generic world identity used by spatial bindings. Keep their IDs
        # aligned before any package placement is applied.
        actor = bundle.actors.get(npc_id)
        if actor is None:
            service.register_actor(npc_id, "npc", world.world_id)
        elif actor.world_id != world.world_id or actor.role != "npc":
            raise ContentDefinitionError(
                f"NPC '{npc_id}' conflicts with its existing world actor identity."
            )


def _validate_content_references(
    definition, npc_definitions, quest_definitions, resource_definitions,
    item_definitions=(), container_definitions=(),
):
    """Validate references among domain content records without map coupling."""
    npc_ids = {record["id"] for record in npc_definitions}
    resource_ids = {record["id"] for record in resource_definitions}
    item_ids = {item.item_id for item in item_definitions}

    opening_dialogue = definition.get("dialogue")
    opening_dialogue_id = (
        opening_dialogue.get("id")
        if isinstance(opening_dialogue, dict)
        else None
    )
    for npc in npc_definitions:
        dialogue_id = npc.get("dialogue_id")
        if dialogue_id is not None and dialogue_id != opening_dialogue_id:
            raise ContentDefinitionError(
                f"NPC '{npc['id']}' references unknown opening dialogue "
                f"'{dialogue_id}'."
            )

    dialogue_definitions = []
    if opening_dialogue is not None:
        dialogue_definitions.append(("opening content", opening_dialogue))
    for quest in quest_definitions:
        if quest.get("dialogue") is not None:
            dialogue_definitions.append((f"quest '{quest['id']}'", quest["dialogue"]))
    for market in definition.get("markets", ()):
        if market.get("dialogue") is not None:
            dialogue_definitions.append((f"market '{market.get('market_id')}'", market["dialogue"]))
    for partner in definition.get("trade_partners", ()):
        if partner.get("dialogue") is not None:
            dialogue_definitions.append((f"trade partner '{partner.get('npc_id')}'", partner["dialogue"]))

    dialogue_owners = {}
    for owner, dialogue in dialogue_definitions:
        if not isinstance(dialogue, dict):
            continue
        dialogue_id = dialogue.get("id")
        if not isinstance(dialogue_id, str) or not dialogue_id.strip():
            continue
        previous_owner = dialogue_owners.get(dialogue_id)
        if previous_owner is not None:
            raise ContentDefinitionError(
                f"Duplicate dialogue id '{dialogue_id}' is used by "
                f"{previous_owner} and {owner}."
            )
        dialogue_owners[dialogue_id] = owner

    for quest in quest_definitions:
        if quest["giver_npc_id"] not in npc_ids:
            raise ContentDefinitionError(
                f"Quest '{quest['id']}' references missing giver NPC "
                f"'{quest['giver_npc_id']}'."
            )
        for objective in quest["objectives"]:
            target_id = objective.get("target_id")
            if objective["type"] == "collect" and target_id not in resource_ids:
                raise ContentDefinitionError(
                    f"Quest '{quest['id']}' objective '{objective['id']}' "
                    f"references missing resource node '{target_id}'."
                )
            if objective["type"] == "talk" and target_id not in npc_ids:
                raise ContentDefinitionError(
                    f"Quest '{quest['id']}' objective '{objective['id']}' "
                    f"references missing NPC '{target_id}'."
                )
        for reward_item in quest.get("reward", {}).get("items", ()):
            if reward_item["id"] not in item_ids:
                raise ContentDefinitionError(
                    f"Quest '{quest['id']}' reward references missing item "
                    f"'{reward_item['id']}'."
                )
    for container in container_definitions:
        for content in container.get("contents", ()):
            if content["item_id"] not in item_ids:
                raise ContentDefinitionError(
                    f"Container '{container['container_id']}' references missing item "
                    f"'{content['item_id']}'."
                )
    for market in definition.get("markets", ()):
        if market["npc_id"] not in npc_ids:
            raise ContentDefinitionError(
                f"Market '{market['market_id']}' references missing NPC '{market['npc_id']}'."
            )
    for partner in definition.get("trade_partners", ()):
        if partner["npc_id"] not in npc_ids:
            raise ContentDefinitionError(
                f"Trade partner references missing NPC '{partner['npc_id']}'."
            )


def _register_opening_content(application, definition: dict, npc_definitions, character_definitions, ids: StarterContentIds):
    ids = StarterContentIds(**{
        field.name: getattr(ids, field.name) or definition["ids"][field.name]
        for field in fields(StarterContentIds)
    })
    resolve_id = _id_resolver(definition, ids)
    world_data = definition["world"]
    application.aktif_dunya() or application.dunya_olustur(
        world_data["name"],
        width=world_data["width"],
        height=world_data["height"],
        world_id=resolve_id("world_id"),
    )
    bundle = application.holder.current
    character_data = definition["character"]
    factory = _build_character_factory(character_data, character_definitions)
    if not bundle.characters:
        application.karakter_olustur(
            factory,
            resolve_id("hero_id"),
            character_data["name"],
            character_data["race"]["id"],
            character_data["class"]["id"],
            resolve_id("hero_id"),
        )
    service = GameplayService(application)
    service.register_character_factory(factory)
    service._starter_content_ids = ids
    faction_data = definition.get("faction")
    if faction_data is not None:
        service.register_faction(Faction(resolve_id("faction_id"), faction_data["name"]))
    _register_npcs_for_phase(service, npc_definitions, "opening", resolve_id)
    opening_dialogue_data = definition.get("dialogue")
    if opening_dialogue_data is not None:
        speaker_record = next(
            (
                record for record in npc_definitions
                if record.get("dialogue_id") == opening_dialogue_data.get("id")
            ),
            None,
        )
        if speaker_record is None:
            raise ContentDefinitionError(
                f"No NPC references opening dialogue '{opening_dialogue_data.get('id')}'."
            )
        if speaker_record["load_phase"] != "opening":
            raise ContentDefinitionError(
                f"Opening dialogue '{opening_dialogue_data.get('id')}' is assigned "
                f"to NPC '{speaker_record['id']}' outside the opening load phase."
            )
        dialogue = _build_dialogue_from_definition(
            opening_dialogue_data,
            speaker_record["id"],
        )
        service.register_dialogue(dialogue)
    return service, ids


def populate_opening_content(
    application,
    ids: StarterContentIds = StarterContentIds(),
    definition_path=None,
    npc_definitions_path=None,
    character_definitions_path=None,
    content_package_path=None,
    gameplay_rules_path=None,
):
    """Build the opening session using data-defined NPC records."""
    definition = load_opening_content(definition_path, package_path=content_package_path)
    npc_definitions = load_npc_definitions(npc_definitions_path, package_path=content_package_path)
    character_definitions = load_character_definitions(character_definitions_path, package_path=content_package_path)
    gameplay_rules = load_gameplay_rules(gameplay_rules_path, package_path=content_package_path)
    resolved_package_path = _resolve_content_package_path(content_package_path)
    load_content_package(resolved_package_path)
    quest_definitions = load_quest_definitions(package_path=resolved_package_path)
    resource_definitions = load_resource_definitions(package_path=resolved_package_path)
    item_definitions = load_item_definitions(package_path=resolved_package_path)
    container_definitions = load_container_definitions(package_path=resolved_package_path)
    _validate_content_references(
        definition, npc_definitions, quest_definitions, resource_definitions,
        item_definitions, container_definitions,
    )
    service, resolved_ids = _register_opening_content(
        application,
        definition,
        npc_definitions,
        character_definitions,
        ids,
    )
    service._content_package_path = resolved_package_path
    application._content_package_path = resolved_package_path
    player_rules = gameplay_rules["player"]
    service.configure_player_context(
        resolved_ids.hero_id,
        player_rules["inventory_id"],
        player_rules["account_id"],
    )
    service.configure_consumable_effects({
        item["resource_id"]: item["healing"]
        for item in gameplay_rules["consumables"]
    })
    service._gameplay_rules = gameplay_rules
    return service, resolved_ids


def populate_gameplay_resources(service, definition_path=None, resource_definitions_path=None, content_package_path=None, gameplay_rules_path=None):
    """Create gameplay inventory and resource nodes after character creation."""
    world = _content_application(service).aktif_dunya()
    if world is None:
        raise RuntimeError("An active world is required for gameplay resources.")
    ids = getattr(service, "_starter_content_ids", StarterContentIds())
    active_package_path = content_package_path or getattr(service, "_content_package_path", None)
    gameplay_rules = (
        load_gameplay_rules(gameplay_rules_path, package_path=active_package_path)
        if gameplay_rules_path is not None or not hasattr(service, "_gameplay_rules")
        else service._gameplay_rules
    )
    player_rules = gameplay_rules["player"]
    service.configure_player_context(
        getattr(service, "player_actor_id", ids.hero_id),
        player_rules["inventory_id"],
        player_rules["account_id"],
    )
    service.configure_consumable_effects({
        item["resource_id"]: item["healing"]
        for item in gameplay_rules["consumables"]
    })
    definition = load_starter_content(definition_path, package_path=active_package_path)
    npc_definitions = load_npc_definitions(package_path=active_package_path)
    resolve_id = _id_resolver(definition, ids)
    _register_npcs_for_phase(service, npc_definitions, "gameplay", resolve_id)
    load_content_package(_resolve_content_package_path(active_package_path))
    _register_quest_content(service, load_quest_definitions(package_path=active_package_path))
    bundle = _content_application(service).holder.current
    item_catalog = dict(bundle.items)
    for item_definition in load_item_definitions(package_path=active_package_path):
        existing_item = item_catalog.get(item_definition.item_id)
        if existing_item is not None and existing_item != item_definition:
            raise ContentDefinitionError(
                f"Existing item '{item_definition.item_id}' conflicts with package configuration."
            )
        item_catalog[item_definition.item_id] = item_definition
    if item_catalog != dict(bundle.items):
        object.__setattr__(bundle, "items", MappingProxyType(item_catalog))
        for character in bundle.characters.values():
            character.bind_item_catalog(bundle.items)
    resource_catalog = dict(bundle.resource_definitions)
    log_definition = ResourceDefinition(
        "log", "Kütük", ResourceUnit.ITEM, 8.0, 12.0, "raw", ("wood", "crafting")
    )
    existing_log = resource_catalog.get("log")
    if existing_log is not None and existing_log != log_definition:
        raise ContentDefinitionError("Existing resource definition log conflicts with package configuration.")
    resource_catalog["log"] = log_definition
    if resource_catalog != dict(bundle.resource_definitions):
        object.__setattr__(bundle, "resource_definitions", MappingProxyType(resource_catalog))
    bundle.containers.bind_catalogs(bundle.items, bundle.resource_definitions)

    for record in load_resource_definitions(
        resource_definitions_path,
        package_path=active_package_path,
    ):
        existing_node = bundle.resource_nodes.get(record["id"])
        if existing_node is not None:
            if existing_node.world_id != world.world_id:
                raise ContentDefinitionError(
                    f"Resource node '{record['id']}' is already registered in another world."
                )
            expected = (
                ResourceType(record["resource_type"]),
                Quantity(record["capacity"], ResourceUnit(record["unit"])),
                Quantity(record["regeneration_rate"], ResourceUnit(record["unit"])),
                record["gathering_duration_ticks"],
            )
            actual = (
                existing_node.resource_type,
                existing_node.capacity,
                existing_node.regeneration_rate,
                existing_node.gathering_duration_ticks.value,
            )
            if actual != expected:
                raise ContentDefinitionError(
                    f"Existing resource node '{record['id']}' conflicts with package configuration."
                )
            continue

        unit = ResourceUnit(record["unit"])
        bundle.resource_nodes.add(WorldResourceNode(
            record["id"],
            world.world_id,
            ResourceType(record["resource_type"]),
            Quantity(record["initial_quantity"], unit),
            Quantity(record["capacity"], unit),
            Quantity(record["regeneration_rate"], unit),
            bundle.simulation.current_tick,
            record["gathering_duration_ticks"],
        ))
    for record in load_container_definitions(package_path=active_package_path):
        container_definition = _container_definition_from_record(record)
        existing_definition = bundle.containers.definition(
            container_definition.definition_id,
        )
        if existing_definition is None:
            service.register_container_definition(container_definition)
        elif existing_definition != container_definition:
            raise ContentDefinitionError(
                f"Existing container definition '{container_definition.definition_id}' conflicts with package configuration."
            )
        existing_instance = bundle.containers.get(record["container_id"])
        if existing_instance is None:
            entity = bundle.session.entities.get(record["entity_id"])
            if entity is None:
                entity = Entity(
                    EntityType.ESYA, record["name"],
                    entity_id=record["entity_id"],
                )
                _content_application(service).varlik_ekle(entity, world_id=world.world_id)
            elif entity.entity_type is not EntityType.ESYA:
                raise ContentDefinitionError(
                    f"Container entity '{record['entity_id']}' must be an ESYA entity."
                )
            service.register_container(ContainerInstance(
                record["container_id"],
                record["entity_id"],
                record["definition_id"],
            ))
            for content in record.get("contents", ()):
                bundle.containers.add_item(
                    record["container_id"],
                    content["item_id"],
                    content.get("quantity", 1),
                )
        elif (
            existing_instance.entity_id != record["entity_id"]
            or existing_instance.definition_id != record["definition_id"]
        ):
            raise ContentDefinitionError(
                f"Existing container '{record['container_id']}' conflicts with package configuration."
            )
    inventories = dict(bundle.inventories)
    inventories.setdefault(player_rules["inventory_id"], Inventory())
    object.__setattr__(bundle, "inventories", MappingProxyType(inventories))
    bundle = _content_application(service).holder.current
    # The player inventory is created here, after the opening actor exists.
    # Bind it at the domain boundary so possession checks never infer ownership
    # from a caller-supplied inventory ID.
    expected_inventory_id = player_rules["inventory_id"]
    player_actor = bundle.actors.get(service.player_actor_id)
    if player_actor is None:
        raise ContentDefinitionError(
            f"Configured player actor does not exist: {service.player_actor_id}"
        )
    if player_actor.inventory_id is None:
        service.bind_actor_inventory(
            service.player_actor_id, expected_inventory_id,
        )
    elif player_actor.inventory_id != player_rules["inventory_id"]:
        raise ContentDefinitionError(
            f"Player actor '{service.player_actor_id}' is bound to inventory "
            f"'{player_actor.inventory_id}', expected '{expected_inventory_id}'."
        )
    bundle = _content_application(service).holder.current
    production_facilities, production_recipes = load_production_definitions(
        package_path=active_package_path,
    )
    for facility in production_facilities:
        existing = bundle.facilities.get(facility.facility_id)
        if existing is None:
            bundle.facilities.add(facility)
        elif (
            existing.facility_type != facility.facility_type
            or existing.capacity.capacity != facility.capacity.capacity
            or existing.capabilities != facility.capabilities
            or existing.active != facility.active
        ):
            raise ContentDefinitionError(
                f"Existing production facility '{facility.facility_id}' conflicts with package configuration."
            )
    recipes = dict(bundle.recipes)
    for recipe in production_recipes:
        existing = recipes.get(recipe.recipe_id)
        if existing is not None and existing != recipe:
            raise ContentDefinitionError(
                f"Existing production recipe '{recipe.recipe_id}' conflicts with package configuration."
            )
        recipes[recipe.recipe_id] = recipe
    object.__setattr__(bundle, "recipes", MappingProxyType(recipes))
    for market_data in definition.get("markets", ()):
        market_npc_id = market_data["npc_id"]
        dialogue_data = market_data["dialogue"]
        if bundle.social.dialogues.get(dialogue_data["id"]) is None:
            service.register_dialogue(_build_dialogue_from_definition(
                dialogue_data, market_npc_id,
            ))
        catalog = tuple(MarketCatalogEntry(
            ResourceType(entry["resource_type"]),
            Money(entry["base_price"], Currency(entry.get("currency", "gold"))),
            entry["min_quantity"], entry["max_quantity"],
        ) for entry in market_data["catalog"])
        service.register_market_profile(MarketProfile(
            market_data["market_id"], resolve_id(market_data["location_id"]),
            market_data["npc_id"], market_data["merchant_id"], market_data["inventory_id"],
            market_data["restock_interval"], catalog, market_data.get("visible_products", 4),
        ))
    for trade_data in definition.get("trade_partners", ()):
        trade_npc_id = trade_data["npc_id"]
        dialogue_data = trade_data["dialogue"]
        if bundle.social.dialogues.get(dialogue_data["id"]) is None:
            service.register_dialogue(_build_dialogue_from_definition(
                dialogue_data, trade_npc_id,
            ))
        service.register_trade_partner(
            trade_npc_id, trade_data["merchant_id"], trade_data["inventory_id"],
            trade_data["accepted_resources"], trade_data["initial_gold"],
            trade_data.get("buyback_rate", 50), trade_data.get("unit_prices", {}),
        )
    starting_currency = gameplay_rules["economy"]["starting_currency"]
    starting_balance = gameplay_rules["economy"]["starting_balance"]
    if starting_balance and service.balance(player_rules["account_id"], starting_currency).amount == 0:
        service.credit(player_rules["account_id"], starting_currency, starting_balance)






def populate_gameplay_placements(service, *, content_package_path=None):
    """Apply package axial placements after domain owners and Hex runtime exist."""
    active_package_path = (
        content_package_path
        or getattr(service, "_content_package_path", None)
    )
    package = load_content_package(
        _resolve_content_package_path(active_package_path)
    )
    if package.gameplay_placements is None:
        return ()
    return service.register_gameplay_placements(package.gameplay_placements)


_MOVEMENT_CONFIG_OPTIONAL_FIELDS = (
    "running_speed_multiplier",
    "stealth_speed_multiplier",
    "acceleration",
    "deceleration",
    "braking_deceleration",
)


def _movement_config_from_profile(profile: dict, actor_id: str) -> MovementConfig:
    """Build a movement config using MovementConfig as the sole defaults source."""
    try:
        config = MovementConfig(
            max_speed=profile["max_speed"],
            **{
                field_name: profile[field_name]
                for field_name in _MOVEMENT_CONFIG_OPTIONAL_FIELDS
                if field_name in profile
            },
        )
    except (TypeError, ValueError) as error:
        raise ContentDefinitionError(
            f"Movement profile for '{actor_id}' is invalid: {error}"
        ) from error
    if config.max_speed <= 0:
        raise ContentDefinitionError(
            f"Movement profile for '{actor_id}' max_speed must be greater than zero."
        )
    return config


def load_gameplay_rules(path: str | Path | None = None, *, package_path: str | Path | None = None) -> dict:
    """Load configurable player identity, starting economy and consumable effects."""
    definition = _load_package_file("gameplay_rules", package_path) if path is None else _read_json_definition(Path(path), "Gameplay rules")
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != CONTENT_SCHEMA_VERSION:
        raise ContentDefinitionError("Unsupported gameplay rules schema version.")
    player = definition.get("player")
    economy = definition.get("economy")
    consumables = definition.get("consumables")
    if not isinstance(player, dict) or any(not isinstance(player.get(key), str) or not player[key].strip() for key in ("inventory_id", "account_id")):
        raise ContentDefinitionError("Gameplay rules must define player inventory_id and account_id.")
    if not isinstance(economy, dict):
        raise ContentDefinitionError("Gameplay rules must define an economy object.")
    currency = economy.get("starting_currency")
    balance = economy.get("starting_balance")
    if not isinstance(currency, str) or not currency.strip() or isinstance(balance, bool) or not isinstance(balance, int) or balance < 0:
        raise ContentDefinitionError("Gameplay rules contain an invalid starting balance.")
    if not isinstance(consumables, list):
        raise ContentDefinitionError("Gameplay rules consumables must be a list.")
    movement = definition.get("movement")
    if movement is not None:
        if not isinstance(movement, dict) or set(movement) - {"actors"}:
            raise ContentDefinitionError("Gameplay rules movement must contain only an actors object.")
        actor_profiles = movement.get("actors")
        if not isinstance(actor_profiles, dict):
            raise ContentDefinitionError("Gameplay rules movement.actors must be an object.")
        for actor_id, profile in actor_profiles.items():
            if not isinstance(actor_id, str) or not actor_id.strip():
                raise ContentDefinitionError("Movement actor IDs must be non-empty strings.")
            if not isinstance(profile, dict) or set(profile) - {
                "max_speed", "running_speed_multiplier", "stealth_speed_multiplier",
                "acceleration", "deceleration", "braking_deceleration"
            }:
                raise ContentDefinitionError(f"Movement profile for '{actor_id}' has unsupported fields.")
            if "max_speed" not in profile:
                raise ContentDefinitionError(f"Movement profile for '{actor_id}' must define max_speed.")
            _movement_config_from_profile(profile, actor_id)
    seen: set[str] = set()
    for item in consumables:
        if not isinstance(item, dict) or not isinstance(item.get("resource_id"), str) or not item["resource_id"].strip():
            raise ContentDefinitionError("Gameplay rules contain an invalid consumable.")
        if item["resource_id"] in seen:
            raise ContentDefinitionError(f"Duplicate consumable definition: {item['resource_id']}")
        seen.add(item["resource_id"])
        healing = item.get("healing")
        if isinstance(healing, bool) or not isinstance(healing, int) or healing < 0:
            raise ContentDefinitionError(f"Consumable '{item['resource_id']}' has invalid healing.")
    return definition


def load_movement_configs(
    path: str | Path | None = None,
    *,
    package_path: str | Path | None = None,
):
    """Return immutable actor-ID to native movement-config mappings.

    Missing movement profiles are intentional: no production speed is inferred.
    """
    rules = load_gameplay_rules(path, package_path=package_path)
    movement = rules.get("movement")
    if movement is None:
        return MappingProxyType({})
    profiles = movement["actors"]
    configs = {
        actor_id: _movement_config_from_profile(profile, actor_id)
        for actor_id, profile in profiles.items()
    }
    return MappingProxyType(configs)


def load_item_definitions(
    path: str | Path | None = None,
    *,
    package_path: str | Path | None = None,
) -> tuple[ItemDefinition, ...]:
    """Load physical item metadata from an optional content-package catalog."""
    if path is None:
        package = load_content_package(_resolve_content_package_path(package_path))
        definition = package.files.get("items")
        if definition is None:
            return ()
    else:
        definition = _read_json_definition(Path(path), "Item definition")
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != CONTENT_SCHEMA_VERSION:
        raise ContentDefinitionError("Unsupported item definition schema version.")
    records = definition.get("items")
    if not isinstance(records, list):
        raise ContentDefinitionError("Item definitions must contain an 'items' list.")
    result = []
    seen_ids: set[str] = set()
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ContentDefinitionError(f"Item record at index {index} must be an object.")
        item_id, name = record.get("item_id"), record.get("name")
        if not isinstance(item_id, str) or not item_id.strip():
            raise ContentDefinitionError(f"Item record at index {index} has an invalid item_id.")
        if not isinstance(name, str) or not name.strip():
            raise ContentDefinitionError(f"Item '{item_id}' has an invalid name.")
        if item_id in seen_ids:
            raise ContentDefinitionError(f"Duplicate item id: {item_id}")
        seen_ids.add(item_id)
        attribute_bonuses = record.get("attribute_bonuses", {})
        if not isinstance(attribute_bonuses, dict):
            raise ContentDefinitionError(
                f"Item '{item_id}' attribute_bonuses must be an object."
            )
        for attribute in attribute_bonuses:
            try:
                Attribute(attribute)
            except ValueError as error:
                raise ContentDefinitionError(
                    f"Item '{item_id}' has an unknown attribute bonus: {attribute}"
                ) from error
        description = record.get("description", "")
        if not isinstance(description, str):
            raise ContentDefinitionError(
                f"Item '{item_id}' description must be a string."
            )
        try:
            slot = record.get("slot")
            result.append(ItemDefinition(
                item_id=item_id,
                name=name,
                slot=EquipmentSlot(slot) if slot else None,
                weight=record.get("weight", 0.0),
                attack=record.get("attack", 0),
                defense=record.get("defense", 0),
                damage=record.get("damage", 0),
                max_hit_points=record.get("max_hit_points", 0),
                attribute_bonuses=record.get("attribute_bonuses", {}),
                description=record.get("description", ""),
                volume_liters=record.get("volume_liters", 0.0),
                category=record.get("category", "misc"),
                tags=_string_list_field(record, "tags", f"Item '{item_id}'"),
            ))
        except (TypeError, ValueError) as error:
            raise ContentDefinitionError(
                f"Item '{item_id}' definition is invalid: {error}"
            ) from error
    return tuple(result)


def load_container_definitions(
    path: str | Path | None = None,
    *,
    package_path: str | Path | None = None,
) -> tuple[dict, ...]:
    """Load and validate container definitions and world-instance identities."""
    if path is None:
        package = load_content_package(_resolve_content_package_path(package_path))
        definition = package.files.get("containers")
        if definition is None:
            return ()
    else:
        definition = _read_json_definition(Path(path), "Container definition")
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != CONTENT_SCHEMA_VERSION:
        raise ContentDefinitionError("Unsupported container definition schema version.")
    records = definition.get("containers")
    if not isinstance(records, list):
        raise ContentDefinitionError("Container definitions must contain a 'containers' list.")
    container_ids, entity_ids = set(), set()
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ContentDefinitionError(f"Container record at index {index} must be an object.")
        for key in ("container_id", "entity_id", "definition_id", "name"):
            value = record.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ContentDefinitionError(
                    f"Container record at index {index} has an invalid {key}."
                )
        if record["container_id"] in container_ids:
            raise ContentDefinitionError(f"Duplicate container id: {record['container_id']}")
        if record["entity_id"] in entity_ids:
            raise ContentDefinitionError(f"Duplicate container entity id: {record['entity_id']}")
        container_ids.add(record["container_id"])
        entity_ids.add(record["entity_id"])
        contents = record.get("contents", [])
        if not isinstance(contents, list):
            raise ContentDefinitionError(
                f"Container '{record['container_id']}' contents must be a list."
            )
        for content_index, content in enumerate(contents):
            if (
                not isinstance(content, dict)
                or not isinstance(content.get("item_id"), str)
                or not content["item_id"].strip()
                or isinstance(content.get("quantity", 1), bool)
                or not isinstance(content.get("quantity", 1), int)
                or content.get("quantity", 1) < 1
            ):
                raise ContentDefinitionError(
                    f"Container '{record['container_id']}' has invalid contents[{content_index}]."
                )
        try:
            _container_definition_from_record(record)
        except (TypeError, ValueError) as error:
            raise ContentDefinitionError(
                f"Container '{record['container_id']}' definition is invalid: {error}"
            ) from error
    return tuple(records)


def load_structure_part_catalog(path: str | Path | None = None, *, package_path: str | Path | None = None) -> StructureDefinitionCatalog:
    """Load the package's canonical modular construction-part catalog."""
    if path is None:
        package = load_content_package(_resolve_content_package_path(package_path))
        definition = package.files.get("structure_parts")
        if definition is None:
            return StructureDefinitionCatalog()
    else:
        definition = _read_json_definition(Path(path), "Structure part definition")
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != 1:
        raise ContentDefinitionError("Unsupported structure-part schema version.")
    records = definition.get("parts")
    if not isinstance(records, list):
        raise ContentDefinitionError("Structure-part definitions must contain a parts list.")
    parts = []
    for index, record in enumerate(records):
        if not isinstance(record, dict) or not isinstance(record.get("geometry"), dict):
            raise ContentDefinitionError(f"Structure part at index {index} requires a geometry object.")
        geometry, ports = record["geometry"], record.get("connection_ports", [])
        if not isinstance(ports, list):
            raise ContentDefinitionError("Structure-part connection_ports must be a list.")
        footprint_records = geometry.get("footprint_local_points", [])
        if not isinstance(footprint_records, list):
            raise ContentDefinitionError("Structure footprint_local_points must be a list.")
        try:
            footprint_points = tuple(
                WorldPoint(point["x"], point["y"])
                for point in footprint_records
                if isinstance(point, dict) and set(point) == {"x", "y"}
            )
            if len(footprint_points) != len(footprint_records):
                raise ValueError("Each footprint point must contain exactly x and y.")
            part = StructurePartDefinition(
                part_definition_id=record["part_definition_id"],
                category=record["category"],
                geometry=StructureGeometryDefinition(
                    geometry["shape_kind"], geometry["width"], geometry["depth"], geometry["height"],
                    footprint_points,
                ),
                connection_ports=tuple(StructureConnectionPort(p["port_id"], p["connection_kind"], p["compatibility_key"], p.get("max_connections", 1), p.get("required", False)) for p in ports),
                orientation_policy=record.get("orientation_policy", "quarter_turn"),
                vertical_policy=record.get("vertical_policy", "ground"),
                material_profile_id=record.get("material_profile_id"),
                durability=record.get("durability", 100.0),
                placement_rule_ids=_string_list_field(record, "placement_rule_ids", "Structure part"),
                placement_layer=record.get("placement_layer", "ground"),
                blocks_movement=record.get("blocks_movement", True),
                blocks_placement=record.get("blocks_placement", True),
                supports_placement=record.get("supports_placement", False),
                blocks_npc_vision=record.get("blocks_npc_vision", False),
                visual_asset_id=record.get("visual_asset_id"),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ContentDefinitionError(f"Invalid structure part at index {index}: {error}") from error
        parts.append(part)
    try:
        return StructureDefinitionCatalog(parts=tuple(parts))
    except (TypeError, ValueError) as error:
        raise ContentDefinitionError(f"Invalid structure-part catalog: {error}") from error


def load_production_definitions(path: str | Path | None = None, *, package_path: str | Path | None = None) -> tuple[tuple[ProductionFacility, ...], tuple[Recipe, ...]]:
    """Load resource/item recipes and validate every item/part cross-reference."""
    starter = load_starter_content(package_path=package_path) if path is None else _read_json_definition(Path(path), "Starter content")
    production = starter.get("production", {})
    if not isinstance(production, dict):
        raise ContentDefinitionError("Starter production content must be an object.")
    facility_records, recipe_records = production.get("facilities", []), production.get("recipes", [])
    if not isinstance(facility_records, list) or not isinstance(recipe_records, list):
        raise ContentDefinitionError("Production facilities and recipes must be lists.")
    facilities, facility_ids, facility_types = [], set(), set()
    for record in facility_records:
        if not isinstance(record, dict):
            raise ContentDefinitionError("Production facility records must be objects.")
        try:
            facility = ProductionFacility(record["facility_id"], record["facility_type"], record["capacity"], _string_list_field(record, "capabilities", f"Production facility '{record.get('facility_id', '<unknown>')}'"), record.get("active", True))
        except (KeyError, TypeError, ValueError) as error:
            raise ContentDefinitionError(f"Invalid production facility definition: {error}") from error
        if facility.facility_id in facility_ids:
            raise ContentDefinitionError(f"Duplicate production facility id: {facility.facility_id}")
        facility_ids.add(facility.facility_id)
        facility_types.add(facility.facility_type)
        facilities.append(facility)

    validate_refs = path is None or package_path is not None
    item_ids = {item.item_id for item in load_item_definitions(package_path=package_path)} if validate_refs else set()
    part_catalog = load_structure_part_catalog(package_path=package_path) if validate_refs else StructureDefinitionCatalog()

    def resources(raw, label):
        if not isinstance(raw, list):
            raise ContentDefinitionError(f"Production recipe {label} must be a list.")
        result = []
        for entry in raw:
            if not isinstance(entry, dict):
                raise ContentDefinitionError(f"Production recipe {label} entries must be objects.")
            try:
                resource, amount, unit = ResourceType(entry["resource_type"]), entry["quantity"], ResourceUnit(entry["unit"])
                if type(amount) is not int or amount <= 0:
                    raise ValueError("quantity must be a positive integer.")
                result.append((resource, Quantity(amount, unit)))
            except (KeyError, TypeError, ValueError) as error:
                raise ContentDefinitionError(f"Invalid production recipe {label} component: {error}") from error
        return tuple(result)

    def items(raw, label):
        if not isinstance(raw, list):
            raise ContentDefinitionError(f"Production recipe {label} must be a list.")
        result, seen = [], set()
        for entry in raw:
            if not isinstance(entry, dict):
                raise ContentDefinitionError(f"Production recipe {label} entries must be objects.")
            item_id, amount = entry.get("item_id"), entry.get("quantity")
            if not isinstance(item_id, str) or not item_id.strip() or type(amount) is not int or amount <= 0:
                raise ContentDefinitionError(f"Invalid item component in production recipe {label}.")
            if item_id in seen:
                raise ContentDefinitionError(f"Duplicate item '{item_id}' in recipe {label}.")
            if validate_refs and item_id not in item_ids:
                raise ContentDefinitionError(f"Recipe {label} references unknown item '{item_id}'.")
            seen.add(item_id)
            result.append((item_id, amount))
        return tuple(result)

    recipes, recipe_ids = [], set()
    for record in recipe_records:
        if not isinstance(record, dict):
            raise ContentDefinitionError("Production recipe records must be objects.")
        recipe_id = record.get("recipe_id", "<unknown>")
        try:
            item_inputs = items(record.get("item_inputs", []), f"'{recipe_id}' item_inputs")
            item_outputs = items(record.get("item_outputs", []), f"'{recipe_id}' item_outputs")
            raw_bindings = record.get("structure_part_bindings", [])
            if not isinstance(raw_bindings, list):
                raise ValueError("structure_part_bindings must be a list.")
            bindings = []
            for binding in raw_bindings:
                if not isinstance(binding, dict):
                    raise ValueError("structure-part binding must be an object.")
                item_id, part_id = binding.get("item_id"), binding.get("part_definition_id")
                if item_id not in {key for key, _ in item_outputs}:
                    raise ValueError(f"Binding item '{item_id}' is not a recipe output.")
                if validate_refs and part_catalog.part(part_id) is None:
                    raise ValueError(f"Recipe '{recipe_id}' references unknown structure part '{part_id}'.")
                bindings.append((item_id, part_id))
            recipe = Recipe(
                record["recipe_id"], resources(record.get("inputs", []), "inputs"),
                resources(record.get("outputs", []), "outputs"),
                record.get("processing_time_ticks", 1), record.get("facility_type"),
                _string_list_field(record, "required_capabilities", f"Recipe '{recipe_id}'"),
                item_inputs=item_inputs, item_outputs=item_outputs, structure_part_bindings=tuple(bindings),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ContentDefinitionError(f"Invalid production recipe definition: {error}") from error
        if recipe.recipe_id in recipe_ids:
            raise ContentDefinitionError(f"Duplicate production recipe id: {recipe.recipe_id}")
        if recipe.facility_type is not None and recipe.facility_type not in facility_types:
            raise ContentDefinitionError(f"Recipe '{recipe.recipe_id}' references unknown facility type: {recipe.facility_type}")
        recipe_ids.add(recipe.recipe_id)
        recipes.append(recipe)
    return tuple(facilities), tuple(recipes)


def load_resource_definitions(path: str | Path | None = None, *, package_path: str | Path | None = None) -> tuple[dict, ...]:
    """Load and validate explicit world resource-node definitions."""
    definition = _load_package_file("resources", package_path) if path is None else _read_json_definition(Path(path), "Resource definition")
    if type(definition.get("schema_version")) is not int or definition.get("schema_version") != CONTENT_SCHEMA_VERSION:
        raise ContentDefinitionError("Unsupported resource definition schema version.")
    records = definition.get("nodes")
    if not isinstance(records, list):
        raise ContentDefinitionError("Resource definitions must contain a 'nodes' list.")
    seen: set[str] = set()
    required_text = ("id", "resource_type", "unit")
    numeric = ("initial_quantity", "capacity", "regeneration_rate", "gathering_duration_ticks")
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ContentDefinitionError(f"Resource node at index {index} must be an object.")
        for key in required_text:
            if not isinstance(record.get(key), str) or not record[key].strip():
                raise ContentDefinitionError(f"Resource node at index {index} has an invalid {key}.")
        if record["id"] in seen:
            raise ContentDefinitionError(f"Duplicate resource node id: {record['id']}")
        seen.add(record["id"])
        try:
            ResourceUnit(record["unit"])
            ResourceType(record["resource_type"])
        except (TypeError, ValueError) as error:
            raise ContentDefinitionError(f"Resource node '{record['id']}' has an invalid resource type or unit.") from error
        for key in numeric:
            value = record.get(key)
            minimum = 1 if key in ("capacity", "gathering_duration_ticks") else 0
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise ContentDefinitionError(f"Resource node '{record['id']}' has an invalid {key}.")
        if record["initial_quantity"] > record["capacity"]:
            raise ContentDefinitionError(f"Resource node '{record['id']}' starts above its capacity.")
    return tuple(records)



def content_package_world_id(package_path=None) -> str:
    """Return the stable world ID owned by the selected content package."""
    definition = load_starter_content(package_path=package_path)
    return _id_resolver(definition, StarterContentIds())("world_id")


__all__ = [
    "CONTENT_SCHEMA_VERSION",
    "ContentDefinitionError",
    "StarterContentIds",
    "load_starter_content",
    "load_opening_content",
    "load_npc_definitions",
    "load_character_definitions",
    "load_quest_definitions",
    "load_resource_definitions",
    "load_structure_part_catalog",
    "load_gameplay_rules",
    "load_movement_configs",
    "populate_opening_content",
    "populate_gameplay_resources",
    "populate_gameplay_placements",
    "content_package_world_id",
]