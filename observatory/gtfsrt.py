"""Minimal, dependency-free reader for GTFS-realtime VehiclePositions feeds.

Only the fields this project uses are decoded. Pure Python on purpose, so the
same code runs in Termux on Android, on a Linux VM and in GitHub Actions
without installing protobuf.

Field numbers follow the official gtfs-realtime.proto.
"""

import struct


class DecodeError(ValueError):
    pass


def _varint(buf, i):
    shift = 0
    result = 0
    while True:
        if i >= len(buf):
            raise DecodeError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 70:
            raise DecodeError("varint too long")


def _fields(buf):
    """Yield (field_number, wire_type, value) for one message."""
    i = 0
    n = len(buf)
    while i < n:
        key, i = _varint(buf, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            val, i = _varint(buf, i)
        elif wire == 1:
            if i + 8 > n:
                raise DecodeError("truncated fixed64")
            val = buf[i:i + 8]
            i += 8
        elif wire == 2:
            length, i = _varint(buf, i)
            if i + length > n:
                raise DecodeError("truncated bytes")
            val = buf[i:i + length]
            i += length
        elif wire == 5:
            if i + 4 > n:
                raise DecodeError("truncated fixed32")
            val = buf[i:i + 4]
            i += 4
        else:
            raise DecodeError("unsupported wire type %d" % wire)
        yield field, wire, val


def _str(b):
    return bytes(b).decode("utf-8", "replace")


def _f32(b):
    return struct.unpack("<f", bytes(b))[0]


def _f64(b):
    return struct.unpack("<d", bytes(b))[0]


def _trip(buf):
    out = {}
    for f, w, v in _fields(buf):
        if f == 1 and w == 2:
            out["trip_id"] = _str(v)
        elif f == 2 and w == 2:
            out["start_time"] = _str(v)
        elif f == 3 and w == 2:
            out["start_date"] = _str(v)
        elif f == 5 and w == 2:
            out["route_id"] = _str(v)
        elif f == 6 and w == 0:
            out["direction_id"] = v
    return out


def _position(buf):
    out = {}
    for f, w, v in _fields(buf):
        if f == 1 and w == 5:
            out["latitude"] = _f32(v)
        elif f == 2 and w == 5:
            out["longitude"] = _f32(v)
        elif f == 3 and w == 5:
            out["bearing"] = _f32(v)
        elif f == 4 and w == 1:
            out["odometer"] = _f64(v)
        elif f == 5 and w == 5:
            out["speed"] = _f32(v)
    return out


def _vehicle_descriptor(buf):
    out = {}
    for f, w, v in _fields(buf):
        if f == 1 and w == 2:
            out["vehicle_id"] = _str(v)
        elif f == 2 and w == 2:
            out["label"] = _str(v)
        elif f == 3 and w == 2:
            out["license_plate"] = _str(v)
    return out


def _vehicle_position(buf):
    out = {}
    for f, w, v in _fields(buf):
        if f == 1 and w == 2:
            out.update(_trip(v))
        elif f == 2 and w == 2:
            out.update(_position(v))
        elif f == 3 and w == 0:
            out["current_stop_sequence"] = v
        elif f == 4 and w == 0:
            out["current_status"] = v
        elif f == 5 and w == 0:
            out["timestamp"] = v
        elif f == 7 and w == 2:
            out["stop_id"] = _str(v)
        elif f == 8 and w == 2:
            out.update(_vehicle_descriptor(v))
        elif f == 9 and w == 0:
            out["occupancy_status"] = v
    return out


def parse_feed(data):
    """Return (header, vehicles, counts) from a FeedMessage.

    header: dict with gtfs_realtime_version, incrementality, timestamp
    vehicles: list of dicts, one per entity that has a VehiclePosition
    counts: dict with entities, trip_updates, alerts, deleted
    """
    header = {}
    vehicles = []
    counts = {"entities": 0, "trip_updates": 0, "alerts": 0, "deleted": 0}
    saw_header = False
    for f, w, v in _fields(data):
        if f == 1 and w == 2:
            saw_header = True
            for hf, hw, hv in _fields(v):
                if hf == 1 and hw == 2:
                    header["gtfs_realtime_version"] = _str(hv)
                elif hf == 2 and hw == 0:
                    header["incrementality"] = hv
                elif hf == 3 and hw == 0:
                    header["timestamp"] = hv
        elif f == 2 and w == 2:
            counts["entities"] += 1
            ent = {}
            for ef, ew, ev in _fields(v):
                if ef == 1 and ew == 2:
                    ent["entity_id"] = _str(ev)
                elif ef == 2 and ew == 0:
                    if ev:
                        counts["deleted"] += 1
                elif ef == 3 and ew == 2:
                    counts["trip_updates"] += 1
                elif ef == 4 and ew == 2:
                    ent.update(_vehicle_position(ev))
                    ent["_has_vehicle"] = True
                elif ef == 5 and ew == 2:
                    counts["alerts"] += 1
            if ent.pop("_has_vehicle", False):
                vehicles.append(ent)
    if not saw_header:
        raise DecodeError("no FeedHeader, so this is not a GTFS-realtime feed")
    return header, vehicles, counts
