"""Register overlapping screenshots in native-pixel coordinates."""

from dataclasses import dataclass

import numpy as np
from PIL import Image


RMS_LIMIT = 1.0
MAX_LIMIT = 2.0
MIN_IMPROVEMENT = 0.25
MIN_NEIGHBOR_SCORE = 0.025


@dataclass
class Candidate:
    matrix: np.ndarray
    left_points: np.ndarray
    right_points: np.ndarray
    model: str
    rms: float
    maximum: float
    reason: str = ""
    validated: bool = True
    withheld: np.ndarray | None = None

    @property
    def accepted(self):
        return not self.reason


SCREEN_THUMBNAIL = 200


class RegistrationImage:
    def __init__(self, source, images):
        self.source = source
        self.images = images
        self.size = source.size
        self.mask_corner = source.mask_corner
        # Screen neighbors on thumbnails at least SCREEN_THUMBNAIL px on the short side, so the
        # screening threshold means the same thing for 1000 px and 2000 px screenshots.
        self.screen_scale = next((scale for scale in (8, 4, 2) if min(self.size) >= scale * SCREEN_THUMBNAIL), 1)

    @property
    def native(self):
        return self.images.gray(self.source)

    def reduced(self, scale):
        def load():
            width, height = self.size
            thumb = Image.fromarray(self.native).resize(
                (max(1, round(width / scale)), max(1, round(height / scale))), Image.Resampling.LANCZOS)
            return np.asarray(thumb, dtype=np.uint8 if scale == 8 else np.float32)

        cache = self.images.thumbnails if scale in (8, self.screen_scale) else self.images.features
        return cache.get(("reduced", self.source.cache_key, scale), load, lambda array: array.nbytes)

    def spectrum(self, scale, shape=None):
        """A small, tapered image for screening possible neighbors, optionally zero-padded to shape."""
        return self.images.features.get(("spectrum", self.source.cache_key, scale, shape),
                                        lambda: self._spectrum(scale, shape), lambda result: result[0].nbytes)

    def _spectrum(self, scale, shape=None):
        thumb = self.reduced(scale)
        pixels = np.asarray(thumb, dtype=np.float32)
        pixels -= pixels.mean()
        if all(self.mask_corner):
            mw, mh = self.mask_corner
            pixels[:(mh + scale - 1) // scale, :(mw + scale - 1) // scale] = 0
        for axis, length in enumerate(pixels.shape):
            edge = min(12, length // 4)
            if edge:
                taper = np.ones(length, dtype=np.float32)
                taper[:edge] = np.linspace(0, 1, edge)
                taper[-edge:] = taper[:edge][::-1]
                pixels *= taper[:, None] if axis == 0 else taper
        shape = shape or _fft_shape(pixels.shape)
        return np.fft.rfft2(pixels, s=shape, axes=(0, 1)), shape, pixels.shape


def _fft_shape(thumb_shape):
    return tuple(1 << (2 * length - 1).bit_length() for length in thumb_shape)


def screen_pair(left, right):
    """Return phase correlation strength and, for clear peaks, a translation seed."""
    scale = min(left.screen_scale, right.screen_scale)
    first, shape, thumb_shape = left.spectrum(scale)
    second, other_shape, _ = right.spectrum(scale)
    if other_shape != shape:
        # Screenshots of different sizes share one padded FFT grid.
        shape = tuple(max(pair) for pair in zip(shape, other_shape))
        first, _, _ = left.spectrum(scale, shape)
        second, _, _ = right.spectrum(scale, shape)
    cross = first * second.conj()
    correlation = np.fft.irfft2(cross / np.maximum(np.abs(cross), 1e-6), s=shape, axes=(0, 1))
    y, x = np.unravel_index(correlation.argmax(), shape)
    score = float(correlation[y, x])
    if score < MIN_NEIGHBOR_SCORE:
        return score, None
    yy = np.arange(y - 5, y + 6) % shape[0]
    xx = np.arange(x - 5, x + 6) % shape[1]
    correlation[np.ix_(yy, xx)] = 0
    if score < 1.4 * float(correlation.max()):
        return score, None
    dx = (x if x < shape[1] / 2 else x - shape[1]) * left.size[0] / thumb_shape[1]
    dy = (y if y < shape[0] / 2 else y - shape[0]) * left.size[1] / thumb_shape[0]
    return score, _matrix(1, 0, (dx, dy))


def _small_points(left, right, size, horizontal=False, ratio=None, masks=((0, 0), (0, 0))):
    """Find distinctive templates, optionally searching only opposing edge strips."""
    if horizontal:
        height, width = left.shape
        edge = min(160, width, right.shape[1])
        right = right[:, :edge]
        left, right = (4 * image - np.roll(image, 1, 0) - np.roll(image, -1, 0)
                       - np.roll(image, 1, 1) - np.roll(image, -1, 1)
                       for image in (left, right))
        xs = [width - size - distance for distance in (3, 16, 38, 66, 100, 142)]
        ys = range(18, height - size - 8, 37)
        minimum_score, margin, minimum_texture = 0.64, 0.075, 3
    else:
        height, width = left.shape
        xs = np.unique(np.linspace(5, width - size - 5, 13).round().astype(int))
        ys = np.unique(np.linspace(5, height - size - 5, 12).round().astype(int))
        minimum_score, margin, minimum_texture = 0.82, 0.08, 4

    rh, rw = right.shape
    if min(height, width, rh, rw) <= size + 8:
        return []
    fft_shape = (rh + size, rw + size)
    spectrum = np.fft.rfft2(right, s=fft_shape, axes=(0, 1))

    def window_sum(array):
        integral = np.pad(array.astype(np.float64), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        return integral[size:, size:] - integral[:-size, size:] - integral[size:, :-size] + integral[:-size, :-size]

    variance = window_sum(right * right) - window_sum(right) ** 2 / size**2
    norm = np.sqrt(np.maximum(variance, 1))
    excluded = norm < minimum_texture * size
    excluded[:3, :] = excluded[-3:, :] = True
    excluded[:, :3] = excluded[:, -3:] = True
    mw, mh = masks[1]
    excluded[:mh, :mw] = True

    points = []
    for y in ys:
        for x in xs:
            if x < 3 or (x < masks[0][0] and y < masks[0][1]):
                continue
            patch = left[y:y + size, x:x + size]
            patch = patch - patch.mean()
            energy = np.linalg.norm(patch)
            if energy < minimum_texture * size:
                continue
            template = np.fft.rfft2(patch, s=fft_shape, axes=(0, 1))
            scores = np.fft.irfft2(spectrum * template.conj(), s=fft_shape, axes=(0, 1))
            scores = scores[:rh - size + 1, :rw - size + 1] / (norm * energy)
            scores[excluded] = -1
            ty, tx = np.unravel_index(scores.argmax(), scores.shape)
            best = scores[ty, tx]
            if best < minimum_score:
                continue
            r = size // 2
            scores[max(0, ty - r):ty + r + 1, max(0, tx - r):tx + r + 1] = -1
            if best - scores.max() >= margin:
                points.append((x + size / 2, y + size / 2, tx + size / 2, ty + size / 2))
    return points


def _to_native(points, left, right, scale, swap_axes=False):
    if not len(points):
        return np.empty((0, 4))
    points = np.asarray(points)
    if swap_axes:
        points = points[:, (1, 0, 3, 2)]
    lh, lw = left.reduced(scale).shape
    rh, rw = right.reduced(scale).shape
    return points * (left.size[0] / lw, left.size[1] / lh,
                     right.size[0] / rw, right.size[1] / rh)


def _propose(left, right):
    masks = tuple(tuple((v + 3) // 4 for v in im.mask_corner) for im in (left, right))
    broad = _small_points(left.reduced(4), right.reduced(4), 24, masks=masks)
    seed = _consensus(_to_native(broad, left, right, 4))
    if seed is not None:
        return seed

    candidates = []
    for first, second, reverse in ((left, right, False), (right, left, True)):
        for vertical in (False, True):
            a, b = first.reduced(2), second.reduced(2)
            masks = tuple(tuple((v + 1) // 2 for v in im.mask_corner) for im in (first, second))
            if vertical:
                a, b = a.T, b.T
                masks = tuple(mask[::-1] for mask in masks)
            points = []
            for size in (16, 24):
                points.extend(_small_points(a, b, size, horizontal=True, masks=masks))
            points = _to_native(points, first, second, 2, vertical)
            if reverse:
                points = points[:, (2, 3, 0, 1)]
            # Multiple template sizes can sample the same landmark.
            if len(points):
                _, indexes = np.unique(np.round(points[:, :2] / 16), axis=0, return_index=True)
                points = points[indexes]
            seed = _consensus(points)
            if seed is not None:
                candidates.append(seed)
    if not candidates:
        return None
    candidates.sort(key=lambda seed: seed[1], reverse=True)
    matrix, support, ambiguous = candidates[0]
    for other, count, _ in candidates[1:]:
        if count >= support * 0.75 and np.linalg.norm(other[:2, 2] - matrix[:2, 2]) > 25:
            ambiguous = True
    return matrix, support, ambiguous


def _matrix(scale_x, scale_y, translation):
    return np.array([[scale_x, -scale_y, translation[0]],
                     [scale_y, scale_x, translation[1]], [0., 0., 1.]])


def project(matrix, points):
    return points @ matrix[:2, :2].T + matrix[:2, 2]


def _similarity(source, destination):
    center = source.mean(axis=0)
    origin = destination.mean(axis=0)
    u, v = (source - center).T
    x, y = (destination - origin).T
    denominator = np.sum(u*u + v*v)
    a = np.sum(u*x + v*y) / denominator
    b = np.sum(u*y - v*x) / denominator
    matrix = _matrix(a, b, (0, 0))
    matrix[:2, 2] = origin - project(matrix, center)
    return matrix


def _consensus(points):
    if len(points) < 6:
        return None
    dest, source = points[:, :2], points[:, 2:]
    rng = np.random.default_rng(34)
    best = np.zeros(len(points), dtype=bool)
    models = []
    for first, second in rng.integers(0, len(points), size=(650, 2)):
        if np.linalg.norm(source[first] - source[second]) < 80:
            continue
        indexes = [first, second]
        model = _similarity(source[indexes], dest[indexes])
        a, b = model[:2, 0]
        if not (0.85 < np.hypot(a, b) < 1.18 and abs(np.arctan2(b, a)) < 0.15):
            continue
        good = np.linalg.norm(project(model, source) - dest, axis=1) < 7
        if good.sum() >= 6:
            models.append((good.sum(), model))
        if good.sum() > best.sum():
            best = good
    if best.sum() < 6 or np.max(np.ptp(dest[best], axis=0)) < 130:
        return None
    model = _similarity(source[best], dest[best])
    ambiguous = any(count >= best.sum() * 0.75 and np.max(np.linalg.norm(
        project(other, source[best]) - project(model, source[best]), axis=1)) > 25
        for count, other in models)
    return model, int(best.sum()), ambiguous


def _window_sums(array, shape):
    """Sum every window of the given shape in a float64 array."""
    h, w = shape
    integral = np.pad(array, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    return integral[h:, w:] - integral[:-h, w:] - integral[h:, :-w] + integral[:-h, :-w]


def _native_matches(first, second, seed):
    a, b = first.native, second.native
    height, width = a.shape
    rh, rw = b.shape
    matrix = np.linalg.inv(seed)
    projected = project(seed, np.array([[0, 0], [rw, 0], [0, rh], [rw, rh]]))
    low = np.maximum(projected.min(axis=0), 0)
    high = np.minimum(projected.max(axis=0), [width, height])
    overlap_width, overlap_height = high - low
    narrow = min(overlap_width, overlap_height) < 210
    half = 12 if narrow else 48
    radius = 7 if narrow else 11
    border = half + radius + 4
    if min(overlap_width, overlap_height) < 2 * border:
        return np.empty((0, 5))
    long_is_y = overlap_height >= overlap_width
    grid = []
    if narrow:
        long_axis = int(long_is_y)
        short_axis = 1 - long_axis
        lo, hi = int(low[long_axis] + 35), int(high[long_axis] - 35)
        for row, p in enumerate(range(lo, hi + 1, 52)):
            line = np.zeros((int(high[short_axis] - low[short_axis]) + 1, 2))
            line[:, long_axis] = p
            line[:, short_axis] = np.arange(int(low[short_axis]), int(low[short_axis]) + len(line))
            valid = ((line >= border) & (line <= [width - border, height - border])).all(axis=1)
            target = project(matrix, line)
            valid &= ((target >= border + 1) & (target <= [rw - border - 1, rh - border - 1])).all(axis=1)
            line = line[valid]
            if len(line) >= 4:
                choices = np.unique(np.linspace(0, len(line) - 1, min(4, max(2, len(line) // 10))).round().astype(int))
                grid.extend((int(x), int(y), row % 2) for x, y in line[choices])
    else:
        count_x = min(7, max(2, int((overlap_width - 160) // (half * 2)) + 1))
        count_y = min(7, max(2, int((overlap_height - 170) // (half * 2)) + 1))
        xs = np.linspace(low[0] + 80, high[0] - 80, count_x).round().astype(int)
        ys = np.linspace(low[1] + 100, high[1] - 76, count_y).round().astype(int)
        grid = [(x, y, (row + col) % 2) for row, y in enumerate(ys) for col, x in enumerate(xs)]

    offsets = np.arange(-radius, radius + 1)
    gx, gy = np.meshgrid([-1., 0., 1.], [-1., 0., 1.])
    quadratic = np.linalg.pinv(np.c_[gx.ravel()**2, (gx*gy).ravel(), gy.ravel()**2,
                                     gx.ravel(), gy.ravel(), np.ones(9)])
    matches = []
    for x, y, fold in grid:
        bx, by = np.rint(project(matrix, np.array([x, y]))).astype(int)
        if min(x, y, bx, by) < border or x > width - border or y > height - border \
                or bx > rw - border or by > rh - border:
            continue
        aw, ah = first.mask_corner
        bw, bh = second.mask_corner
        if (aw and ah and x - half < aw and y - half < ah) or (
                bw and bh and bx - half - radius < bw and by - half - radius < bh):
            continue
        ref = a[y - half:y + half, x - half:x + half].astype(np.float32)
        ref = ref - ref.mean()
        strength = np.linalg.norm(ref)
        if strength < 5 * 2 * half:
            continue
        neighborhood = b[by - half - radius:by + half + radius,
                         bx - half - radius:bx + half + radius].astype(np.float64)
        # Window sums come from integral images; one contiguous tensordot gives the correlation.
        windows = np.lib.stride_tricks.sliding_window_view(neighborhood, ref.shape)
        count = ref.size
        totals = _window_sums(neighborhood, ref.shape)
        squares = _window_sums(neighborhood * neighborhood, ref.shape)
        norms = np.sqrt(np.maximum(squares - totals * totals / count, 1))
        scores = np.tensordot(windows, ref.astype(np.float64), ([2, 3], [0, 1])) / (norms * strength)
        iy, ix = np.unravel_index(scores.argmax(), scores.shape)
        if not (0 < ix < 2 * radius and 0 < iy < 2 * radius and scores[iy, ix] >= 0.9):
            continue
        fit = quadratic @ scores[iy - 1:iy + 2, ix - 1:ix + 2].ravel()
        hessian = np.array([[2 * fit[0], fit[1]], [fit[1], 2 * fit[2]]])
        correction = -np.linalg.solve(hessian, fit[3:5]) if np.linalg.eigvalsh(hessian).max() < 0 else np.zeros(2)
        if np.linalg.norm(correction) <= 1.25:
            matches.append((x, y, bx + offsets[ix] + correction[0], by + offsets[iy] + correction[1], fold))
    return np.asarray(matches).reshape(-1, 5)


def _fit_folds(points, model):
    errors = []
    for fold in (0, 1):
        fit = points[:, 4] == fold
        matrix = _fit(points[fit], model)
        residuals = np.linalg.norm(project(matrix, points[~fit, 2:4]) - points[~fit, :2], axis=1)
        errors.append((np.sqrt(np.mean(residuals**2)), residuals.max()))
    return max(item[0] for item in errors), max(item[1] for item in errors)


def _fit(points, model):
    dest, source = points[:, :2], points[:, 2:4]
    if model == "Scale + rotation":
        return _similarity(source, dest)
    offset = np.mean(dest - source, axis=0)
    return _matrix(1, 0, np.rint(offset) if model == "Shift" else offset)


def _passes(errors):
    return errors[0] <= RMS_LIMIT and errors[1] <= MAX_LIMIT


def _validate(points, seed, ambiguous):
    if min(np.count_nonzero(points[:, 4] == fold) for fold in (0, 1)) < 4:
        return Candidate(seed, points[:, :2], points[:, 2:4], "Candidate", 0, 0,
                         "Too few distinct native-resolution matches", validated=False)

    shift = _fit_folds(points, "Shift")
    fractional = _fit_folds(points, "Fractional shift")
    corrected = _fit_folds(points, "Scale + rotation")
    reason = "More than one plausible match" if ambiguous else ""
    if _passes(shift):
        model, errors = "Shift", shift
    elif _passes(fractional):
        model, errors = "Fractional shift", fractional
    else:
        model, errors = "Scale + rotation", corrected
        if not _passes(errors):
            reason = reason or "Validation error exceeds the placement limit"
        elif errors[0] > fractional[0] * (1 - MIN_IMPROVEMENT):
            reason = reason or "Scale and rotation give too little improvement"

    return Candidate(_fit(points, model), points[:, :2], points[:, 2:4], model,
                     float(errors[0]), float(errors[1]), reason, withheld=points[:, 4].astype(bool))


def align(left, right, hint=None):
    if hint is not None:
        points = _native_matches(left, right, hint)
        if len(points) >= 12:
            result = _validate(points, hint, False)
            if result.accepted:
                return result
    proposal = _propose(left, right)
    if proposal is None:
        return None
    seed, _, ambiguous = proposal
    return _validate(_native_matches(left, right, seed), seed, ambiguous)
