"""Rank recorded cameras by screen position and apparent size of moving targets."""

import numpy as np


def visibility(motion, paths):
    look = np.radians(motion[:, :, 3:5])
    yaw, pitch = look[:, :, 0], look[:, :, 1]
    flat = np.cos(pitch)
    forward = np.stack([-np.sin(yaw) * flat, -np.sin(pitch), np.cos(yaw) * flat], axis=-1)
    eyes = motion[:, :, :3] + [0, 1.62, 0]
    result = np.zeros(yaw.shape)
    for trajectory in paths.values():
        points = np.array(trajectory)
        ticks = points[:, 0].astype(int)
        delta = points[:, None, 1:4] + [0, 0.5, 0] - eyes[ticks]
        dist = np.maximum(0.1, np.linalg.norm(delta, axis=2))
        cosine = (delta * forward[ticks]).sum(axis=2) / dist
        # Reward a visible ball near the crosshair, and wide coverage of a rally.
        center = np.clip((cosine - 0.70) / 0.30, 0, 1)
        result[ticks] += center**2 * (0.4 + 1.4 / (1 + dist / 5))
    turn = np.linalg.norm(np.diff(forward, axis=0, prepend=forward[:1]), axis=2)
    return result - np.minimum(0.7, turn * 1.5)


def choose(scores, start, end, shortest=105, longest=310):
    """Maximise cumulative coverage while avoiding cuts within a short exchange."""
    if not 0 <= start < end <= len(scores) or not 0 < shortest <= longest:
        raise ValueError("Check the tick range and shot lengths")
    if scores.shape[1] == 1 or end - start < shortest * 2:
        return [(start, end, int(scores[start:end].sum(axis=0).argmax()))]
    ticks = np.append(np.arange(start, end - shortest + 1, 5), end)
    cost = np.full((len(ticks), scores.shape[1]), -np.inf)
    cost[0] = 0.0
    prev = {}
    integral = np.vstack([np.zeros(scores.shape[1]), scores[start:end].cumsum(axis=0)])
    integral = integral[ticks - start]
    for right, tick in enumerate(ticks):
        if not right:
            continue
        widths = tick - ticks[:right]
        lefts = np.nonzero((widths >= shortest) & (widths <= longest))[0]
        if not lefts.size:
            continue
        duration_cost = ((widths[lefts] - 190) / 55) ** 2 * 6
        for camera in range(scores.shape[1]):
            gain = integral[right, camera] - integral[lefts, camera] - duration_cost
            options = cost[lefts] + gain[:, None]
            options[:, camera] = -np.inf
            row, source = np.unravel_index(options.argmax(), options.shape)
            cost[right, camera] = options[row, source]
            prev[right, camera] = (lefts[row], source)
    right = len(ticks) - 1
    if not np.isfinite(cost[right]).any():
        raise ValueError("No sequence of cameras can satisfy the requested shot lengths")
    camera = cost[right].argmax()
    shots = []
    while right:
        left, previous = prev[right, camera]
        shots.append((int(ticks[left]), int(ticks[right]), int(camera)))
        right, camera = left, previous
    return list(reversed(shots))
