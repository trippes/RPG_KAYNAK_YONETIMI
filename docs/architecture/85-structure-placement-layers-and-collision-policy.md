# Structure Placement Layers and Collision Policy

## Purpose

Structure part definitions describe semantic identity separately from physical behavior. A part category such as `floor`, `decoration`, `wall`, or `furniture` is not itself a collision rule. Content definitions explicitly declare how each part participates in placement and movement.

## Part definition contract

- `category`: semantic content category.
- `placement_layer`: logical vertical/placement layer. Parts on different layers may share a hex cell.
- `blocks_movement`: prevents actors from entering the occupied hex cells.
- `blocks_placement`: reserves its placement layer against another placement on that same layer.
- `supports_placement`: contributes its footprint cells as valid support for later construction.
- `blocks_npc_vision`: blocks an NPC's line-of-sight ray when the structure footprint intersects it.

These capabilities are independent. A floor can be walkable (`blocks_movement: false`), reserve the ground layer (`blocks_placement: true`), and support a rug or other surface object (`supports_placement: true`). A rug can use the `surface` layer and remain walkable. A wall uses the `structure` layer and blocks movement.

## Runtime behavior

The construction snapshot separates actor occupancy from structure layer occupancy. Actor occupancy prevents placement only when the requested part blocks movement. Structure overlap is checked against the requested placement layer. Movement validation, continuous movement, and pathfinding all account for structures that block movement. NPC line of sight is queried separately through `HexWorldRuntime.npc_has_line_of_sight`; only structures with `blocks_npc_vision: true` obstruct the axial ray. A structure can therefore block movement without blocking NPC vision, or block vision without changing movement.

The player is not subject to world-prop culling and is assigned a foreground render group after scene props. This keeps the controlled character visible even when foreground world art overlaps its depth position. It does not make NPCs visible through walls.

The runtime remains the sole owner of placed structures. The catalog remains the source of part capabilities; placement requests carry the resolved capabilities into the runtime record so save/load does not need to reconstruct behavior from item IDs.

## Save compatibility

Hex-world save schema version 5 persists placement layer, movement/placement/support capabilities, and NPC vision blocking per structure. Version 4 records migrate with vision blocking enabled only for the existing wooden wall panel; older version 3 structure records use the same safe migration. Versions 1–4 remain readable.

## Content authoring examples

A walkable floor:
```json
{
  "category": "floor",
  "placement_layer": "ground",
  "blocks_movement": false,
  "blocks_placement": true,
  "supports_placement": true,
  "blocks_npc_vision": false
}
```

A rug:
```json
{
  "category": "decoration",
  "placement_layer": "surface",
  "blocks_movement": false,
  "blocks_placement": true,
  "supports_placement": false,
  "blocks_npc_vision": false
}
```

A wall:
```json
{
  "category": "wall",
  "placement_layer": "structure",
  "blocks_movement": true,
  "blocks_placement": true,
  "supports_placement": false,
  "blocks_npc_vision": true
}
```

Adding a rug is therefore a content-definition change; no new runtime exception or part-ID check is required.
