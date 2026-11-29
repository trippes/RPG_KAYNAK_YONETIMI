"""Deterministic axial-hex line tracing for NPC line-of-sight queries."""
from __future__ import annotations

from core.domain.spatial import HexCoord


def hex_line_cells(start: HexCoord, end: HexCoord) -> tuple[HexCoord, ...]:
    """Return every axial hex crossed from start to end, including endpoints."""
    if not isinstance(start, HexCoord) or not isinstance(end, HexCoord):
        raise TypeError("start and end must be HexCoord values.")
    distance = max(
        abs(end.q - start.q),
        abs(end.r - start.r),
        abs((end.q + end.r) - (start.q + start.r)),
    )
    if distance == 0:
        return (start,)

    cells = []
    for step in range(distance + 1):
        amount = step / distance
        q = start.q + (end.q - start.q) * amount
        r = start.r + (end.r - start.r) * amount
        cube_x, cube_z = q, r
        cube_y = -cube_x - cube_z
        rounded_x, rounded_y, rounded_z = (
            round(cube_x), round(cube_y), round(cube_z),
        )
        error_x = abs(rounded_x - cube_x)
        error_y = abs(rounded_y - cube_y)
        error_z = abs(rounded_z - cube_z)
        if error_x > error_y and error_x > error_z:
            rounded_x = -rounded_y - rounded_z
        elif error_y > error_z:
            rounded_y = -rounded_x - rounded_z
        else:
            rounded_z = -rounded_x - rounded_y
        cell = HexCoord(int(rounded_x), int(rounded_z))
        if not cells or cells[-1] != cell:
            cells.append(cell)
    return tuple(cells)


__all__ = ["hex_line_cells"]
