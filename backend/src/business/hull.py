"""二维凸包与点包含判定。

一个 (挂样载荷, 实测厚度) 搭配只有落在同档历史试片构成的凸包内，
才允许估算停滑压强。凸包用 Andrew 单调链构造，点包含用半平面同向判定，
边界点计入凸包，避免在纯 Python 里引入额外几何依赖。
"""

from __future__ import annotations

EPS = 1e-9


def _cross(origin, a, b):
    return (a[0] - origin[0]) * (b[1] - origin[1]) - (a[1] - origin[1]) * (b[0] - origin[0])


def convex_hull(points):
    """返回逆时针、去重后的凸包顶点；退化时返回去重后的点。"""
    unique = sorted({(float(x), float(y)) for x, y in points})
    if len(unique) <= 2:
        return unique
    lower = []
    for point in unique:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], point) <= EPS:
            lower.pop()
        lower.append(point)
    upper = []
    for point in reversed(unique):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], point) <= EPS:
            upper.pop()
        upper.append(point)
    return lower[:-1] + upper[:-1]


def _on_segment(a, b, point):
    if abs(_cross(a, b, point)) > EPS:
        return False
    return (
        min(a[0], b[0]) - EPS <= point[0] <= max(a[0], b[0]) + EPS
        and min(a[1], b[1]) - EPS <= point[1] <= max(a[1], b[1]) + EPS
    )


def inside_convex_hull(point, hull):
    """点是否落在凸包内（含边界）。hull 为 :func:`convex_hull` 的产物。"""
    point = (float(point[0]), float(point[1]))
    if not hull:
        return False
    if len(hull) == 1:
        return abs(point[0] - hull[0][0]) <= EPS and abs(point[1] - hull[0][1]) <= EPS
    if len(hull) == 2:
        return _on_segment(hull[0], hull[1], point)
    # 逆时针凸多边形：点在每条有向边的左侧或边上。
    for index, start in enumerate(hull):
        end = hull[(index + 1) % len(hull)]
        if _cross(start, end, point) < -EPS:
            return False
    return True
