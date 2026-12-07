import numpy as np


def foreground_mask(plate_rgba: np.ndarray) -> np.ndarray:
    h, w = plate_rgba.shape[:2]
    alpha = plate_rgba[..., 3]
    if int(np.count_nonzero(alpha < 250)) > int(0.02 * h * w):
        return alpha > 32
    rgb = plate_rgba[..., :3].astype(np.float32)
    pad = max(6, min(h, w) // 24)
    corners = np.concatenate(
        [
            rgb[:pad, :pad].reshape(-1, 3),
            rgb[:pad, -pad:].reshape(-1, 3),
            rgb[-pad:, :pad].reshape(-1, 3),
            rgb[-pad:, -pad:].reshape(-1, 3),
        ],
        axis=0,
    )
    bg = np.median(corners, axis=0)
    spread = min(18.0, float(np.percentile(np.linalg.norm(corners - bg, axis=1), 95)))
    dist = np.linalg.norm(rgb - bg, axis=2)
    return dist > max(16.0, spread * 1.5)


def normalize_normal_rgb(rgb: np.ndarray) -> np.ndarray:
    """Normalize tangent normals encoded as linear RGB in [0, 1]."""
    vectors = rgb * 2.0 - 1.0
    lengths = np.linalg.norm(vectors, axis=-1, keepdims=True)
    flat = np.array([0.0, 0.0, 1.0], dtype=np.float32)
    unit = np.where(lengths > 1e-6, vectors / np.maximum(lengths, 1e-6), flat)
    return 0.5 * (unit + 1.0)
