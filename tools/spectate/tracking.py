"""Sulfur Breach example: its 26.3 entity types and sb_side scoreboard are map-specific."""

import json
import uuid
from collections import defaultdict
from pathlib import Path

import numpy as np

from minecut.motion import moves, packets, snapshot_ids
from minecut.voice import read_varint


def extract(path, players, ball_type=133):
    lookup = {uuid.UUID(p["uuid"]).bytes: p["mc_id"] for p in players}
    ids = snapshot_ids(players, lookup, Path.cwd())
    pos = {}
    spheres = set()
    ball_paths = defaultdict(list)
    health, hooks = [], []
    motion = []
    for tick, action, data, snapshot in packets(path):
        if action == "move_entities":
            for eid, xyz in moves(data):
                if eid in ids:
                    pos[ids[eid]] = xyz
                elif eid in spheres:
                    ball_paths[eid].append((tick, *xyz[:3]))
            while len(motion) <= tick:
                motion.append([pos.get(p["mc_id"], [0] * 5) for p in players])
            continue
        if data[0] == 1:
            eid, start = read_varint(data, 1)
            kind, _ = read_varint(data, start + 16)
            if data[start : start + 16] in lookup:
                ids[eid] = lookup[data[start : start + 16]]
            elif kind == ball_type:
                spheres.add(eid)
            elif kind == 160 and not snapshot:
                # The spawn packet ends in the fishing player's VarInt ID.
                candidates = [i for i in ids if i < 128 and data[-1] == i]
                owner = ids[candidates[0]] if candidates else None
                hooks.append([tick, owner])
        elif data[0] == 112 and data[3:14] == b"_hp\x07sb_side" and not snapshot:
            value, _ = read_varint(data, 14)
            health.append((tick, chr(data[2]), value))
    if set(ids.values()) != set(lookup.values()):
        raise ValueError(f"Missing player movements: {ids}")
    print(len(motion), "ticks,", len(ball_paths), "balls,", len(health), "scores,", len(hooks), "hooks")
    cache = Path("cache")
    cache.mkdir(exist_ok=True)
    np.save(cache / "motion.npy", np.asarray(motion, dtype=np.float32))
    (cache / "match.json").write_text(json.dumps({"health": health, "hooks": hooks, "balls": ball_paths}))


if __name__ == "__main__":
    players = json.loads(Path("project.json").read_text(encoding="utf-8-sig"))["players"]
    path = json.loads(Path("voice/voice_manifest.json").read_text(encoding="utf8"))["replay"]
    extract(path, players)
