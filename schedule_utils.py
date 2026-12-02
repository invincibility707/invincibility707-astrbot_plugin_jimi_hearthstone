import re
from datetime import date, datetime, timedelta
from typing import List, Optional, Sequence, Set, Tuple

_TIME_RE = re.compile(r"^(\d{1,2})[:：](\d{1,2})$")


def parse_schedule_times(
    raw_times: object,
) -> Tuple[Tuple[str, ...], Tuple[str, ...], Tuple[str, ...]]:
    """Parse HH:MM schedule times, returning (unique_sorted, duplicates, invalid)."""
    if not isinstance(raw_times, (list, tuple)):
        return (), (), ()

    valid: List[str] = []
    seen: Set[str] = set()
    duplicates: List[str] = []
    invalid: List[str] = []

    for item in raw_times:
        if not isinstance(item, str):
            invalid.append(str(item))
            continue
        text = item.strip()
        if not text:
            continue
        match = _TIME_RE.fullmatch(text)
        if match is None:
            invalid.append(text)
            continue
        hour, minute = int(match.group(1)), int(match.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            invalid.append(text)
            continue
        normalized = f"{hour:02d}:{minute:02d}"
        if normalized in seen:
            duplicates.append(normalized)
            continue
        seen.add(normalized)
        valid.append(normalized)

    valid.sort()
    return tuple(valid), tuple(duplicates), tuple(invalid)


def parse_target_groups(raw_groups: object) -> Tuple[str, ...]:
    """Normalize and deduplicate target group IDs or unified_msg_origin strings."""
    if not isinstance(raw_groups, (list, tuple)):
        return ()

    result: List[str] = []
    seen: Set[str] = set()
    for item in raw_groups:
        if type(item) is int:
            text = str(item)
        elif isinstance(item, str):
            text = item.strip()
        else:
            continue
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return tuple(result)


def next_scheduled_run(
    times: Sequence[str],
    now: datetime,
    fired_slots: Set[Tuple[date, str]],
) -> Optional[Tuple[datetime, Tuple[date, str]]]:
    """Return the earliest scheduled datetime and (date, HH:MM) slot not yet fired."""
    if not times:
        return None

    minute_floor = now.replace(second=0, microsecond=0)
    today = now.date()
    for day_offset in (0, 1):
        target_date = today + timedelta(days=day_offset)
        for slot in times:
            hour, minute = int(slot[:2]), int(slot[3:])
            candidate_dt = datetime(
                target_date.year,
                target_date.month,
                target_date.day,
                hour,
                minute,
                tzinfo=now.tzinfo,
            )
            slot_key = (target_date, slot)
            if candidate_dt < minute_floor or slot_key in fired_slots:
                continue
            return candidate_dt, slot_key
    return None


def _platform_meta(platform: object) -> Tuple[str, str]:
    meta_getter = getattr(platform, "meta", None)
    meta = meta_getter() if callable(meta_getter) else getattr(platform, "metadata", None)
    if meta is None:
        return "", ""
    platform_id = str(getattr(meta, "id", "") or "").strip()
    platform_name = str(getattr(meta, "name", "") or "").strip()
    return platform_id, platform_name


def resolve_group_umos(
    groups: Sequence[str],
    configured_platform_id: str,
    platforms: Sequence[object],
) -> List[str]:
    """Resolve group IDs or full UMOs into deduplicated AstrBot UMO targets."""
    if not groups:
        return []

    resolved_platform_ids: List[str] = []
    explicit_pid = configured_platform_id.strip()
    if explicit_pid:
        resolved_platform_ids = [explicit_pid]
    else:
        aiocqhttp_ids: List[str] = []
        fallback_ids: List[str] = []
        for platform in platforms:
            pid, pname = _platform_meta(platform)
            if not pid:
                continue
            if pname == "aiocqhttp":
                if pid not in aiocqhttp_ids:
                    aiocqhttp_ids.append(pid)
            elif pid not in fallback_ids:
                fallback_ids.append(pid)
        resolved_platform_ids = aiocqhttp_ids or fallback_ids

    targets: List[str] = []
    seen: Set[str] = set()
    for group in groups:
        if group.count(":") >= 2:
            if group not in seen:
                seen.add(group)
                targets.append(group)
            continue
        for pid in resolved_platform_ids:
            umo = f"{pid}:GroupMessage:{group}"
            if umo not in seen:
                seen.add(umo)
                targets.append(umo)
    return targets
