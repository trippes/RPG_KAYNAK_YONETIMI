"""Presentation-only scene objects with explicit geometry units.

Coordinate contract:
- q/r are integer map-cell coordinates (axial for the current hex placement schema).
- offset_x/offset_y are world-pixel offsets from the cell centre.
- anchor values are normalized sprite coordinates in [0, 1].
- collision boxes are local world-pixel AABBs relative to the placement ground anchor.
- footprint values are positive map-cell dimensions, never pixel dimensions.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from types import MappingProxyType


SCENE_LAYERS = ("underlay", "ground", "canopy", "overlay")
SCENE_LAYER_ORDER = MappingProxyType({
    "underlay": 0,
    "ground": 1,
    "canopy": 2,
    "overlay": 3,
})


def _finite_number(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _collision_box(value, label):
    if value is None:
        return None
    if len(value) != 4 or any(not _finite_number(item) for item in value):
        raise ValueError(f"{label} must contain finite local-pixel x/y/width/height values.")
    x, y, width, height = (float(item) for item in value)
    if width <= 0 or height <= 0:
        raise ValueError(f"{label} width and height must be positive.")
    return x, y, width, height


@dataclass(frozen=True, slots=True)
class SceneObjectPlacement:
    """One map-authored instance; offsets and collision geometry use world pixels."""

    object_id: str
    asset_id: str
    map_id: str
    q: int
    r: int
    offset_x: float = 0.0
    offset_y: float = 0.0
    footprint: tuple[int, int] = (1, 1)
    collision_box: tuple[float, float, float, float] | None = None
    depth_offset: float = 0.0
    layer: str = "ground"
    kind: str = "prop"

    def __post_init__(self):
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (self.object_id, self.asset_id, self.map_id, self.kind)
        ):
            raise ValueError("Placement IDs and kind must be non-empty strings.")
        if any(type(value) is not int for value in (self.q, self.r)):
            raise TypeError("Placement cell coordinates must be integers.")
        if any(
            not _finite_number(value)
            for value in (self.offset_x, self.offset_y, self.depth_offset)
        ):
            raise TypeError("Placement offsets and depth_offset must be finite numbers.")
        footprint = tuple(self.footprint)
        if len(footprint) != 2 or any(type(value) is not int or value <= 0 for value in footprint):
            raise ValueError("Placement footprint must contain positive map-cell dimensions.")
        if self.layer not in SCENE_LAYER_ORDER:
            raise ValueError(f"Unsupported placement layer: {self.layer!r}.")
        object.__setattr__(self, "footprint", footprint)
        object.__setattr__(
            self, "collision_box",
            _collision_box(self.collision_box, "Placement collision_box"),
        )
        object.__setattr__(self, "offset_x", float(self.offset_x))
        object.__setattr__(self, "offset_y", float(self.offset_y))
        object.__setattr__(self, "depth_offset", float(self.depth_offset))


@dataclass(frozen=True, slots=True)
class SceneObject:
    """Resolved render object; visual dimensions are scaled display pixels."""

    object_id: str
    asset_id: str
    world_x: float
    world_y: float
    visual_width: float
    visual_height: float
    anchor_x: float = 0.5
    anchor_y: float = 1.0
    footprint: tuple[int, int] = (1, 1)
    collision_box: tuple[float, float, float, float] | None = None
    depth_offset: float = 0.0
    layer: str = "ground"
    stable_order: int = 0
    kind: str = "prop"

    def __post_init__(self):
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (self.object_id, self.asset_id, self.kind)
        ):
            raise ValueError("Scene object IDs and kind must be non-empty.")
        values = (
            self.world_x, self.world_y, self.visual_width, self.visual_height,
            self.anchor_x, self.anchor_y, self.depth_offset,
        )
        if any(not _finite_number(value) for value in values):
            raise TypeError("Scene object geometry must be finite and numeric.")
        if self.visual_width <= 0 or self.visual_height <= 0:
            raise ValueError("Visual dimensions must be positive display-pixel values.")
        if not 0 <= self.anchor_x <= 1 or not 0 <= self.anchor_y <= 1:
            raise ValueError("Anchors must be normalized coordinates from 0 to 1.")
        footprint = tuple(self.footprint)
        if len(footprint) != 2 or any(type(value) is not int or value <= 0 for value in footprint):
            raise ValueError("Footprint must contain positive map-cell dimensions.")
        if self.layer not in SCENE_LAYER_ORDER:
            raise ValueError(f"Unsupported scene object layer: {self.layer!r}.")
        object.__setattr__(self, "footprint", footprint)
        object.__setattr__(
            self, "collision_box",
            _collision_box(self.collision_box, "Scene object collision_box"),
        )
        object.__setattr__(self, "depth_offset", float(self.depth_offset))

    @property
    def depth(self):
        """Depth line in world pixels, plus a world-pixel fine adjustment."""
        return self.world_y + self.depth_offset

    @property
    def visual_bounds(self):
        left = self.world_x - self.visual_width * self.anchor_x
        top = self.world_y - self.visual_height * self.anchor_y
        return left, top, left + self.visual_width, top + self.visual_height


class SceneObjectRenderer:
    """Draw cached sprites and cull against complete visual bounds."""

    def __init__(self, asset_manager):
        self.asset_manager = asset_manager
        self._scaled_images = {}

    @staticmethod
    def is_visible(obj, camera_rect, zoom=1.0):
        visual_width = obj.visual_width * zoom
        visual_height = obj.visual_height * zoom
        left = obj.world_x - visual_width * obj.anchor_x
        top = obj.world_y - visual_height * obj.anchor_y
        right, bottom = left + visual_width, top + visual_height
        x, y, width, height = camera_rect
        return not (right < x or bottom < y or left > x + width or top > y + height)

    def draw(self, renderer, obj, screen_anchor, zoom=1.0):
        # Trees are native geometry: their appearance and interaction anchor
        # share the same ground point, so no external sprite can drift away
        # from the collider.
        if obj.kind == "tree":
            self.draw_tree(renderer, obj, screen_anchor, zoom)
            return True
        image = self.asset_manager.get_image(obj.asset_id)
        if image is None:
            return False
        width = max(1, round(obj.visual_width * zoom))
        height = max(1, round(obj.visual_height * zoom))
        key = (obj.asset_id, width, height)
        if key not in self._scaled_images:
            self._scaled_images[key] = (
                image if image.get_size() == (width, height)
                else renderer.pg.transform.smoothscale(image, (width, height))
            )
        image = self._scaled_images[key]
        renderer.surface.blit(
            image,
            (
                round(screen_anchor[0] - width * obj.anchor_x),
                round(screen_anchor[1] - height * obj.anchor_y),
            ),
        )
        return True

    @staticmethod
    def draw_tree(renderer, obj, screen_anchor, zoom=1.0):
        """Draw a detailed, layered tree while keeping its exact ground anchor."""
        pg = renderer.pg
        surface = renderer.surface
        x, y = round(screen_anchor[0]), round(screen_anchor[1])
        scale = max(0.4, float(zoom))
        variant = {
            "flora.tree.young": 0.82,
            "flora.tree.old": 1.16,
        }.get(obj.asset_id, 1.0)
        unit = scale * variant
        trunk_w = max(5, round(9 * unit))
        trunk_h = max(18, round(34 * unit))
        crown_w = max(26, round(50 * unit))
        crown_h = max(30, round(58 * unit))
        # Stable per-object variation avoids identical silhouettes without random state.
        seed = sum((index + 1) * ord(char) for index, char in enumerate(obj.object_id))
        lean = ((seed % 7) - 3) * unit * 0.7
        crown_x = round(x + lean)
        crown_bottom = y - trunk_h + round(8 * unit)
        crown_top = crown_bottom - crown_h

        # Soft, flattened ground shadow; the bottom anchor remains unchanged.
        pg.draw.ellipse(
            surface, (28, 35, 27),
            pg.Rect(x - round(17 * unit), y - round(4 * unit),
                    max(6, round(34 * unit)), max(5, round(9 * unit))),
        )
        pg.draw.ellipse(
            surface, (48, 52, 34),
            pg.Rect(x - round(11 * unit), y - round(3 * unit),
                    max(5, round(22 * unit)), max(4, round(5 * unit))),
        )

        # Root flare and a subtly bent, tapered trunk.
        trunk = [
            (x - round(trunk_w * 0.72), y - round(2 * unit)),
            (x - round(trunk_w * 0.42), y - trunk_h),
            (round(x + lean * 0.45 + trunk_w * 0.48), y - trunk_h),
            (x + round(trunk_w * 0.78), y - round(2 * unit)),
            (x + round(trunk_w * 0.30), y),
            (x - round(trunk_w * 0.42), y),
        ]
        pg.draw.polygon(surface, (65, 48, 32), trunk)
        pg.draw.polygon(
            surface, (112, 73, 43),
            [
                (x - round(trunk_w * 0.30), y - trunk_h + round(3 * unit)),
                (round(x + lean * 0.25), y - trunk_h + round(2 * unit)),
                (x - round(trunk_w * 0.08), y - round(2 * unit)),
                (x - round(trunk_w * 0.48), y - round(2 * unit)),
            ],
        )
        pg.draw.line(
            surface, (157, 111, 66),
            (x - round(trunk_w * 0.18), y - trunk_h + round(7 * unit)),
            (x - round(trunk_w * 0.30), y - round(5 * unit)),
            max(1, round(2 * unit)),
        )
        pg.draw.line(
            surface, (48, 39, 29),
            (x + round(trunk_w * 0.38), y - trunk_h + round(5 * unit)),
            (x + round(trunk_w * 0.50), y - round(4 * unit)), 1,
        )

        # Branches sit behind the foliage and visually connect crown to trunk.
        branch_color = (76, 54, 34)
        branch_y = crown_bottom - round(7 * unit)
        pg.draw.line(
            surface, branch_color, (x, branch_y),
            (crown_x - round(crown_w * 0.34), crown_top + round(crown_h * 0.55)),
            max(2, round(3 * unit)),
        )
        pg.draw.line(
            surface, branch_color, (x + round(lean * 0.2), branch_y + round(2 * unit)),
            (crown_x + round(crown_w * 0.31), crown_top + round(crown_h * 0.50)),
            max(2, round(3 * unit)),
        )

        # Deep base silhouette first, then overlapping irregular foliage masses.
        base_rect = pg.Rect(
            crown_x - round(crown_w * 0.48), crown_top + round(crown_h * 0.20),
            round(crown_w * 0.96), round(crown_h * 0.78),
        )
        pg.draw.ellipse(surface, (35, 66, 38), base_rect)
        lobes = (
            (-0.27, 0.57, 0.61, 0.56, (48, 83, 43)),
            (0.26, 0.55, 0.64, 0.58, (43, 76, 40)),
            (-0.05, 0.34, 0.67, 0.67, (58, 98, 48)),
            (0.12, 0.70, 0.57, 0.48, (52, 88, 43)),
            (-0.38, 0.39, 0.36, 0.38, (65, 105, 52)),
        )
        for ox, oy, width, height, color in lobes:
            cx = round(crown_x + crown_w * ox)
            cy = round(crown_top + crown_h * oy)
            rect = pg.Rect(
                round(cx - crown_w * width / 2),
                round(cy - crown_h * height / 2),
                max(3, round(crown_w * width)),
                max(3, round(crown_h * height)),
            )
            pg.draw.ellipse(surface, color, rect)

        # Leaf clusters and restrained highlights create depth instead of a flat blob.
        clusters = (
            (-0.20, 0.27, 0.15, 0.12, (105, 143, 68)),
            (0.08, 0.20, 0.17, 0.13, (112, 148, 72)),
            (0.30, 0.39, 0.13, 0.12, (82, 125, 59)),
            (-0.36, 0.52, 0.12, 0.13, (84, 127, 59)),
            (0.02, 0.48, 0.15, 0.12, (77, 119, 55)),
            (0.25, 0.68, 0.14, 0.10, (42, 73, 39)),
            (-0.16, 0.72, 0.13, 0.09, (44, 78, 40)),
        )
        for ox, oy, rw, rh, color in clusters:
            cx = round(crown_x + crown_w * ox)
            cy = round(crown_top + crown_h * oy)
            rect = pg.Rect(
                cx - max(2, round(crown_w * rw / 2)),
                cy - max(2, round(crown_h * rh / 2)),
                max(4, round(crown_w * rw)),
                max(4, round(crown_h * rh)),
            )
            pg.draw.ellipse(surface, color, rect)

        # A few fine branch/leaf accents; all geometry is deterministic and cheap.
        for index in range(3):
            offset = (index - 1) * round(7 * unit)
            start = (crown_x + offset, crown_top + round(crown_h * 0.62))
            end = (crown_x + offset + round(5 * unit), crown_top + round(crown_h * 0.49))
            pg.draw.line(surface, (42, 73, 39), start, end, max(1, round(unit)))
        pg.draw.arc(
            surface, (31, 59, 35),
            pg.Rect(
                crown_x - round(crown_w * 0.42), crown_top + round(crown_h * 0.34),
                max(6, round(crown_w * 0.84)), max(6, round(crown_h * 0.58)),
            ), 0.18, 2.95, max(1, round(2 * unit)),
        )

    def draw_fallback(self, renderer, obj, screen_anchor, zoom=1.0):
        """Draw a deterministic procedural placeholder for missing scene art."""
        x, y = round(screen_anchor[0]), round(screen_anchor[1])
        scale = max(0.45, float(zoom))
        if obj.kind == "structure":
            width = max(18, round(30 * scale))
            height = max(10, round(15 * scale))
            top = y - height - round(5 * scale)
            table = renderer.pg.Rect(
                x - width // 2, top, width, max(5, round(6 * scale)),
            )
            renderer.pg.draw.ellipse(
                renderer.surface, (35, 29, 22),
                (x - width // 2, y - round(3 * scale), width, max(4, round(7 * scale))),
            )
            renderer.pg.draw.rect(
                renderer.surface, (111, 73, 43), table,
            )
            renderer.pg.draw.rect(
                renderer.surface, (190, 145, 82), table, 1,
            )
            leg_bottom = y - round(2 * scale)
            for leg_x in (table.left + round(4 * scale), table.right - round(4 * scale)):
                renderer.pg.draw.line(
                    renderer.surface, (77, 49, 31),
                    (leg_x, table.bottom), (leg_x, leg_bottom),
                    max(2, round(3 * scale)),
                )
            renderer.pg.draw.line(
                renderer.surface, (207, 169, 108),
                (table.left + 3, table.centery),
                (table.right - 3, table.centery), 1,
            )
            return
        radius = max(12, round(max(obj.visual_width, obj.visual_height) * 0.5 * scale))
        renderer.pg.draw.ellipse(
            renderer.surface, (34, 48, 34),
            (x - round(radius * 0.22), y - round(radius * 0.12), round(radius * 0.44), round(radius * 0.18)),
        )
        renderer.pg.draw.polygon(
            renderer.surface, (72, 111, 63),
            ((x, y - round(radius * 0.9)),
             (x - round(radius * 0.42), y - round(radius * 0.12)),
             (x + round(radius * 0.42), y - round(radius * 0.12))),
        )
