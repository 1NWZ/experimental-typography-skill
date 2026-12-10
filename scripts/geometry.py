"""Transform grayscale ink masks without resampling the photograph."""

from math import cos, radians, sin, tan

import numpy as np
from PIL import Image

SUPERSAMPLE = 3
MAX_MASK_SAMPLES = 64_000_000


def check_size(width, height):
    if width < 1 or height < 1 or width * height > MAX_MASK_SAMPLES:
        raise ValueError(f"ink raster dimensions out of range: {width} × {height}")


def corners(width, height):
    return np.array([(0, 0), (width, 0), (width, height), (0, height)], dtype=float)


def affine_quad(width, height, center, scale, rotation, shear):
    turn = radians(rotation)
    rotate = np.array([(cos(turn), -sin(turn)), (sin(turn), cos(turn))])
    skew = np.array([(1, tan(radians(shear))), (0, 1)])
    coordinates = (corners(width, height) - (width / 2, height / 2)) * scale
    return coordinates @ (rotate @ skew).T + center


def inverse_projective(source, target):
    """Return the eight destination-to-source coefficients used by Pillow."""
    edges = np.roll(target, -1, axis=0) - target
    following = np.roll(edges, -1, axis=0)
    turns = edges[:, 0] * following[:, 1] - edges[:, 1] * following[:, 0]
    if np.any(turns <= 1e-6):
        raise ValueError("quad must be strictly convex, ordered TL, TR, BR, BL")

    equations = []
    for (u, v), (x, y) in zip(source, target):
        equations.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        equations.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    try:
        coefficients = np.linalg.solve(equations, source.flatten())
    except np.linalg.LinAlgError as error:
        raise ValueError("degenerate projective map") from error
    denominators = 1 + target @ coefficients[-2:]
    if np.min(denominators) <= 1e-6 or not np.all(np.isfinite(coefficients)):
        raise ValueError("projective horizon intersects the ink quad")
    return tuple(coefficients)


def project(mask, quad, samples=SUPERSAMPLE):
    low = np.floor(quad.min(axis=0)).astype(int) - 2
    high = np.ceil(quad.max(axis=0)).astype(int) + 2
    width, height = map(int, (high - low) * samples)
    check_size(width, height)
    transform = inverse_projective(corners(*mask.size), (quad - low) * samples)
    result = mask.transform(
        (width, height), Image.Transform.PERSPECTIVE, transform,
        resample=Image.Resampling.BICUBIC,
    )
    if samples != 1:
        result = result.resize((width // samples, height // samples), Image.Resampling.LANCZOS)
    return result, tuple(map(int, low))


def warp_local(mask, handles):
    """Sample a pinned, inverse displacement field on a bilinear mesh."""
    if not any(any(handle["offset"]) for handle in handles):
        raise ValueError("warp requires a nonzero displacement")

    width, height = mask.size
    xs = np.unique(np.linspace(0, width, 25).round().astype(int))
    ys = np.unique(np.linspace(0, height, 25).round().astype(int))
    xx, yy = np.meshgrid(xs / width, ys / height)
    points = np.stack((xx, yy), axis=-1)
    field = points.copy()
    window = np.sin(np.pi * xx) * np.sin(np.pi * yy)
    for handle in handles:
        distance_squared = np.sum((points - handle["center"]) ** 2, axis=-1)
        strength = np.exp(-distance_squared / (2 * handle["radius"] ** 2)) * window
        field -= strength[..., None] * handle["offset"]
    field *= (width, height)

    mesh = []
    for row, (top, bottom) in enumerate(zip(ys, ys[1:])):
        for col, (left, right) in enumerate(zip(xs, xs[1:])):
            tl, tr = field[row, col:col + 2]
            bl, br = field[row + 1, col:col + 2]
            quad = np.array([tl, tr, br, bl])
            edges = np.roll(quad, -1, axis=0) - quad
            following = np.roll(edges, -1, axis=0)
            determinants = edges[:, 0] * following[:, 1] - edges[:, 1] * following[:, 0]
            if np.any(determinants < 0.04 * (right - left) * (bottom - top)):
                raise ValueError("local warp folds or collapses strokes; reduce displacement")
            mesh.append(((int(left), int(top), int(right), int(bottom)),
                         tuple(np.concatenate([tl, bl, br, tr]))))
    return mask.transform(mask.size, Image.Transform.MESH, mesh, Image.Resampling.BICUBIC)
