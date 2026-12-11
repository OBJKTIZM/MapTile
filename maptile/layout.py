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
    design = []
    targets = []
    weights = []
    for a, b, match, fraction in overlaps:
        left_group, right_group = groups[a], groups[b]
        if left_group == right_group:
            continue
        training = ~match.withheld
        left = project(placements[a], match.left_points[training])
        right = project(placements[b], match.right_points[training])
        rows = np.zeros((len(left), 2, 4 * len(movable)))
        if left_group in columns:
            rows[:, :, columns[left_group]] = _correction_block(left, centers[left_group])
        if right_group in columns:
            rows[:, :, columns[right_group]] = -_correction_block(right, centers[right_group])
        design.append(rows)
        targets.append(right - left)
        # Balance coverage and validation quality across edges. Point count
        # alone should not let one large overlap dominate the adjustment.
        confidence = np.sqrt(min(1, fraction / 0.15)) / (0.35 + match.rms)
        weights.append(np.full(len(left), confidence / len(left)))

    if not design:
        return placements, None
    design = np.concatenate(design)
    targets = np.concatenate(targets)
    weights = np.concatenate(weights)
    flat = design.reshape(-1, 4 * len(movable))
    rhs = targets.ravel()
    residual = np.linalg.norm(targets, axis=1)
    for _ in range(ITERATIONS):
        robust = np.minimum(1, HUBER_DISTANCE / np.maximum(residual, 1e-9))
        factors = np.repeat(np.sqrt(weights * robust), 2)
        estimate, _, rank, _ = np.linalg.lstsq(flat * factors[:, None], rhs * factors, rcond=None)
        if rank < flat.shape[1]:
            return placements, None
        residual = np.linalg.norm((flat @ estimate - rhs).reshape(-1, 2), axis=1)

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
