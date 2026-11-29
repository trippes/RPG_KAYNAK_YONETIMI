"""Procedural presentation for modular structure placements."""
from __future__ import annotations

import math


class StructureRenderer:
    """Render structure geometry as depth-sortable isometric world volumes.

    Structure dimensions are authored in canonical world units. The current
    content convention uses one hex-size (32 world pixels) per authored unit.
    """

    UNIT_TO_WORLD = 32.0
    FACE_COLORS = (
        (112, 73, 43),
        (91, 57, 35),
        (132, 88, 51),
        (101, 64, 39),
    )
    TOP_COLOR = (158, 112, 67)
    OUTLINE = (48, 34, 25)
    HIGHLIGHT = (190, 145, 91)

    @staticmethod
    def _rotated_corners(width: float, depth: float, degrees: float):
        angle = math.radians(degrees)
        cosine, sine = math.cos(angle), math.sin(angle)
        return tuple(
            (
                x * cosine - y * sine,
                x * sine + y * cosine,
            )
            for x, y in (
                (-width / 2, -depth / 2),
                (width / 2, -depth / 2),
                (width / 2, depth / 2),
                (-width / 2, depth / 2),
            )
        )

    def projected_bounds(self, placement, definition, transform, zoom: float):
        geometry = definition.geometry
        scale = self.UNIT_TO_WORLD
        corners = self._rotated_corners(
            geometry.width * scale,
            geometry.depth * scale,
            placement.position.rotation_degrees,
        )
        anchor = placement.position.point
        projected = [
            transform.world_to_screen(anchor.x + x, anchor.y + y)
            for x, y in corners
        ]
        height = geometry.height * scale * zoom
        points = projected + [(x, y - height) for x, y in projected]
        return (
            min(point[0] for point in points),
            min(point[1] for point in points),
            max(point[0] for point in points),
            max(point[1] for point in points),
        )

    def is_visible(self, placement, definition, transform, viewport, zoom: float):
        left, top, right, bottom = self.projected_bounds(
            placement, definition, transform, zoom,
        )
        return not (
            right < viewport.left or bottom < viewport.top
            or left > viewport.right or top > viewport.bottom
        )

    def draw(self, renderer, placement, definition, transform, zoom: float = 1.0):
        """Draw a solid timber volume with visible side faces and top cap."""
        geometry = definition.geometry
        scale = self.UNIT_TO_WORLD
        corners = self._rotated_corners(
            geometry.width * scale,
            geometry.depth * scale,
            placement.position.rotation_degrees,
        )
        anchor = placement.position.point
        base = [
            transform.world_to_screen(anchor.x + x, anchor.y + y)
            for x, y in corners
        ]
        height = geometry.height * scale * zoom
        top = [(x, y - height) for x, y in base]
        to_point = lambda point: (round(point[0]), round(point[1]))
        pg = renderer.pg
        surface = renderer.surface

        # Ground shadow helps the wall read as a placed object, not a flat icon.
        center = transform.world_to_screen(anchor.x, anchor.y)
        shadow_width = max(8, round(geometry.width * scale * zoom * 0.9))
        shadow_height = max(4, round(geometry.depth * scale * zoom * 1.5))
        pg.draw.ellipse(
            surface, (30, 34, 27),
            pg.Rect(
                round(center[0] - shadow_width / 2),
                round(center[1] - shadow_height / 2),
                shadow_width, shadow_height,
            ),
        )

        # Draw four vertical faces first. Their distinct values preserve volume
        # under the same isometric projection used by the terrain and actors.
        for index in range(4):
            following = (index + 1) % 4
            polygon = (
                to_point(base[index]),
                to_point(base[following]),
                to_point(top[following]),
                to_point(top[index]),
            )
            pg.draw.polygon(
                surface, self.FACE_COLORS[index], polygon,
            )
            pg.draw.polygon(
                surface, self.OUTLINE, polygon, max(1, round(1.2 * zoom)),
            )

        top_polygon = tuple(to_point(point) for point in top)
        pg.draw.polygon(surface, self.TOP_COLOR, top_polygon)
        pg.draw.polygon(
            surface, self.OUTLINE, top_polygon, max(1, round(1.2 * zoom)),
        )

        # Timber seams on the two long faces make the panel read as planks.
        seam_count = max(1, min(8, round(geometry.width / 0.45) - 1))
        for index in range(1, seam_count + 1):
            amount = index / (seam_count + 1)
            for edge_start, edge_end in ((0, 1), (3, 2)):
                base_point = (
                    base[edge_start][0] * (1 - amount) + base[edge_end][0] * amount,
                    base[edge_start][1] * (1 - amount) + base[edge_end][1] * amount,
                )
                top_point = (
                    top[edge_start][0] * (1 - amount) + top[edge_end][0] * amount,
                    top[edge_start][1] * (1 - amount) + top[edge_end][1] * amount,
                )
                pg.draw.line(
                    surface, self.OUTLINE,
                    to_point(base_point), to_point(top_point),
                    max(1, round(zoom)),
                )

        # A restrained edge highlight gives the top/front corner a readable rim.
        pg.draw.line(
            surface, self.HIGHLIGHT,
            to_point(top[0]), to_point(top[1]),
            max(1, round(zoom)),
        )
        return True


__all__ = ["StructureRenderer"]
