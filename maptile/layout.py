"""Reduce drift using the independent overlaps in a placed component."""

import numpy as np

from .alignment import project


# Normalize coordinate coefficients to keep them on the same order as the
# translation coefficients in the least-squares solve.
COORDINATE_SCALE = 1024
HUBER_DISTANCE = 1.5
ITERATIONS = 5


def _translation_groups(placements, joins, used):
    parents = {index: index for index in placements}

    def root(index):
        while parents[index] != index:
            index = parents[index]
        return index

    for index in sorted(used):
        left, right, match, _ = joins[index]
        if match.model == "Shift":
            a, b = sorted((root(left), root(right)))
            parents[b] = a
    return {index: root(index) for index in placements}


def _correction_block(points, center):
    x, y = ((points - center) / COORDINATE_SCALE).T
    block = np.zeros((len(points), 2, 4))
    block[:, 0, 0] = x
    block[:, 0, 1] = -y
    block[:, 0, 2] = 1
    block[:, 1, 0] = y
    block[:, 1, 1] = x
    block[:, 1, 3] = 1
    return block


def _validation_rms(placements, overlaps):
    per_join = []
    for a, b, match, _ in overlaps:
        selected = match.withheld
        left = project(placements[a], match.left_points[selected])
        right = project(placements[b], match.right_points[selected])
        per_join.append(np.mean(np.sum((left - right) ** 2, axis=1)))
    return float(np.sqrt(np.mean(per_join)))


def refine_layout(placements, joins, used):
    """Keep the project anchor and exact integer links fixed during refinement."""
    overlaps = [
        (a, b, match, fraction) for a, b, match, fraction in joins
        if a in placements and b in placements and match.accepted and match.withheld is not None
    ]
    if len(overlaps) <= len(placements) - 1:
        return placements, None
    groups = _translation_groups(placements, joins, used)
    movable = sorted(set(groups.values()) - {groups[0]})
    if not movable:
        return placements, None
    columns = {group: slice(i * 4, i * 4 + 4) for i, group in enumerate(movable)}
    centers = {group: np.mean([placements[i][:2, 2] for i in groups if groups[i] == group], axis=0)
               for group in movable}
    # Each join touches at most two groups, so keep its rows in a narrow local block
    # (at most 8 columns) instead of a dense row over every movable group.
    edges = []
    for a, b, match, fraction in overlaps:
        left_group, right_group = groups[a], groups[b]
        if left_group == right_group:
            continue
        training = ~match.withheld
        left = project(placements[a], match.left_points[training])
        right = project(placements[b], match.right_points[training])
        blocks, slots = [], []
        if left_group in columns:
            blocks.append(_correction_block(left, centers[left_group]))
            slots.append(columns[left_group])
        if right_group in columns:
            blocks.append(-_correction_block(right, centers[right_group]))
            slots.append(columns[right_group])
        local = np.concatenate(blocks, axis=2).reshape(-1, 4 * len(blocks))
        # Balance coverage and validation quality across edges. Point count
        # alone should not let one large overlap dominate the adjustment.
        confidence = np.sqrt(min(1, fraction / 0.15)) / (0.35 + match.rms)
        edges.append((local, (right - left).ravel(), np.full(len(left), confidence / len(left)), slots))

    if not edges:
        return placements, None
    width = 4 * len(movable)
    residuals = [np.linalg.norm(target.reshape(-1, 2), axis=1) for _, target, _, _ in edges]
    for _ in range(ITERATIONS):
        # Compress each weighted edge with a QR factorization. The stacked R factors
        # give the same least-squares problem as the full rows, with far fewer rows.
        rows, rhs = [], []
        for (local, target, weight, slots), residual in zip(edges, residuals):
            robust = np.minimum(1, HUBER_DISTANCE / np.maximum(residual, 1e-9))
            factors = np.repeat(np.sqrt(weight * robust), 2)
            q, r = np.linalg.qr(local * factors[:, None])
            row = np.zeros((len(r), width))
            for i, slot in enumerate(slots):
                row[:, slot] = r[:, i * 4:i * 4 + 4]
            rows.append(row)
            rhs.append(q.T @ (target * factors))
        compact = np.concatenate(rows)
        estimate, _, rank, _ = np.linalg.lstsq(compact, np.concatenate(rhs), rcond=None)
        if rank < width:
            return placements, None
        residuals = []
        for local, target, _, slots in edges:
            values = np.concatenate([estimate[slot] for slot in slots])
            residuals.append(np.linalg.norm((local @ values - target).reshape(-1, 2), axis=1))

    corrections = {}
    for group in movable:
        a, b, dx, dy = estimate[columns[group]]
        a, b = a / COORDINATE_SCALE, b / COORDINATE_SCALE
        linear = np.array([[a, -b], [b, a]])
        transform = np.eye(3)
        transform[:2, :2] += linear
        transform[:2, 2] = np.array([dx, dy]) - linear @ centers[group]
        corrections[group] = transform
    refined = {index: corrections[groups[index]] @ matrix if groups[index] in corrections else matrix
               for index, matrix in placements.items()}
    before = _validation_rms(placements, overlaps)
    after = _validation_rms(refined, overlaps)
    if not np.isfinite(after) or after >= before:
        return placements, None
    return refined, {"beforeRms": round(before, 3), "afterRms": round(after, 3), "overlaps": len(overlaps)}
