"""Flashback 26.3 overworld pose samples for camera planning."""

from __future__ import annotations

import json
import struct
import uuid
import zipfile
from pathlib import Path

from .config import MineCutError
from .voice import read_varint

MOVE = struct.Struct(">dddfff?")


def packets(path):
    tick = 0
    with zipfile.ZipFile(path) as archive:
        meta = json.loads(archive.read("metadata.json"))
        if meta["protocol_version"] != 777:
            raise ValueError("Expected Minecraft 26.3")
        for name in meta["chunks"]:
            data = archive.read(name)
            count, cursor = read_varint(data, 4)
            names = []
            for _ in range(count):
                length, cursor = read_varint(data, cursor)
                names.append(data[cursor : cursor + length].decode().split("/")[-1])
                cursor += length
            boundary = cursor + 4 + struct.unpack_from(">I", data, cursor)[0]
            cursor += 4
            while cursor < len(data):
                action, cursor = read_varint(data, cursor)
                length = struct.unpack_from(">I", data, cursor)[0]
                cursor += 4
                if names[action] == "next_tick":
                    tick += 1
                elif names[action] in ("move_entities", "game_packet"):
                    yield tick, names[action], data[cursor : cursor + length], cursor < boundary
                cursor += length


def moves(data):
    dimensions, pos = read_varint(data, 0)
    for _ in range(dimensions):
        size, pos = read_varint(data, pos)
        key = data[pos : pos + size]
        pos += size
        count, pos = read_varint(data, pos)
        for _ in range(count):
            eid, pos = read_varint(data, pos)
            if key == b"minecraft:overworld":
                yield eid, MOVE.unpack_from(data, pos)[:5]
            pos += MOVE.size


def snapshot_ids(players: list[dict], uuids: dict[bytes, str], root: Path) -> dict[int, str]:
    # Flashback omits the local player's add-entity packet. A simultaneous
    # observer's snapshot carries the server ID for that same player UUID.
    ids = {}
    for player in players:
        if not player.get("replay_zip"):
            continue
        for _, kind, data, snapshot in packets(root / player["replay_zip"]):
            if not snapshot:
                break
            if kind == "game_packet" and data[0] == 1:
                eid, start = read_varint(data, 1)
                key = data[start : start + 16]
                if key in uuids:
                    ids[eid] = uuids[key]
        if set(ids.values()) == set(uuids.values()):
            break
    return ids


def sample_players(replay: Path, players: list[dict], wanted: set[tuple[int, str]], *, root: Path) -> dict:
    """Read only to the last required tick, retaining the last pose across stationary ticks."""
    if not wanted:
        return {}
    names = {name for _, name in wanted}
    uuids = {uuid.UUID(p["uuid"]).bytes: p["mc_id"] for p in players if p["mc_id"] in names and p.get("uuid")}
    if names.difference(uuids.values()):
        raise MineCutError(f"运镜玩家缺少 UUID 或不在项目中: {sorted(names.difference(uuids.values()))}")
    ids = snapshot_ids(players, uuids, root)
    samples = {}
    positions = {}
    pending = sorted(wanted, reverse=True)
    for tick, kind, data, _ in packets(replay):
        while pending and pending[-1][0] < tick:
            key = pending.pop()
            if key[1] not in positions:
                raise MineCutError(f"tick {key[0]} 缺少 {key[1]} 的主世界位置，可改用 eye 和 look_at")
            samples[key] = positions[key[1]]
        if not pending:
            break
        if kind == "move_entities":
            for eid, pose in moves(data):
                if eid in ids:
                    positions[ids[eid]] = pose
        elif data[0] == 1:
            eid, start = read_varint(data, 1)
            key = data[start : start + 16]
            if key in uuids:
                ids[eid] = uuids[key]
            elif eid in ids:
                positions.pop(ids.pop(eid), None)
    for key in pending:
        if key[1] not in positions:
            raise MineCutError(f"未找到 {key[1]} 的肩后机位，请核实玩家或改用 eye 和 look_at")
        samples[key] = positions[key[1]]
    return samples
