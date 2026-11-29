"""Procedural isometric rendering for modular construction parts."""
from types import SimpleNamespace

import pygame

from core.domain.spatial import WorldPoint
from game_ui.world_transform import WorldTransform
from game_ui.world_rendering.structure_renderer import StructureRenderer


def test_structure_renderer_draws_visible_wall_geometry():
    renderer = SimpleNamespace(
        pg=pygame,
        surface=pygame.Surface((320, 240)),
    )
    transform = WorldTransform(
        hex_size=32.0,
        camera_x=0.0,
        camera_y=0.0,
        viewport_center=(160.0, 120.0),
        zoom=1.0,
    )
    placement = SimpleNamespace(
        position=SimpleNamespace(
            point=WorldPoint(0.0, 0.0),
            rotation_degrees=0.0,
        ),
    )
    definition = SimpleNamespace(
        geometry=SimpleNamespace(width=2.0, depth=0.2, height=2.0),
    )

    structure_renderer = StructureRenderer()
    assert structure_renderer.is_visible(
        placement, definition, transform, pygame.Rect(0, 0, 320, 240), 1.0,
    )
    assert structure_renderer.draw(
        renderer, placement, definition, transform, 1.0,
    ) is True

    assert renderer.surface.get_bounding_rect().width > 0
    assert renderer.surface.get_bounding_rect().height > 0


def test_structure_renderer_applies_authored_rotation():
    transform = WorldTransform(
        hex_size=32.0,
        viewport_center=(160.0, 120.0),
    )
    definition = SimpleNamespace(
        geometry=SimpleNamespace(width=2.0, depth=0.2, height=2.0),
    )
    placement = SimpleNamespace(
        position=SimpleNamespace(
            point=WorldPoint(0.0, 0.0),
            rotation_degrees=0.0,
        ),
    )
    renderer = StructureRenderer()
    first = renderer.projected_bounds(placement, definition, transform, 1.0)

    rotated = SimpleNamespace(
        position=SimpleNamespace(
            point=WorldPoint(0.0, 0.0),
            rotation_degrees=90.0,
        ),
    )
    second = renderer.projected_bounds(rotated, definition, transform, 1.0)

    assert first != second
