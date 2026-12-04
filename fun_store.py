import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from time import time as now_timestamp
from typing import Dict, List, Optional, Sequence, Tuple

from astrbot.api import logger

from .hearthstone_data import run_in_thread

PACK_STORE_FILENAME = "pack_stats.json"
TF_STORE_FILENAME = "true_false_stats.json"


def _load_json(path: Path, root_key: str) -> dict:
    if not path.is_file():
        return {"version": 1, root_key: {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, root_key: {}}
    if not isinstance(raw, dict) or not isinstance(raw.get(root_key), dict):
        return {"version": 1, root_key: {}}
    return raw


def _save_json_atomic(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


@dataclass(frozen=True)
class PityState:
    total_opened: int = 0
    first_ten_done: bool = False
    since_legendary: int = 0
    since_epic: int = 0


@dataclass(frozen=True)
class UserPackProfile:
    user_id: str
    name: str
    total_packs: int
    total_dust: int
    legendaries: int
    golden_legendaries: int
    signatures: int
    epics: int
    best_pack_dust: int
    pity_by_set: Dict[str, PityState]


class PackPityStore:
    def __init__(self, data_dir: Optional[Path] = None):
        self._path: Optional[Path] = (
            Path(data_dir) / PACK_STORE_FILENAME if data_dir is not None else None
        )
        self._lock = asyncio.Lock()
        self._data: Optional[dict] = None

    async def _ensure_loaded(self) -> dict:
        if self._data is not None:
            return self._data
        if self._path is None:
            self._data = {"version": 1, "users": {}}
            return self._data
        self._data = await run_in_thread(_load_json, self._path, "users")
        return self._data

    @staticmethod
    def _parse_pity(raw: object) -> PityState:
        if not isinstance(raw, dict):
            return PityState()
        return PityState(
            total_opened=max(0, int(raw.get("total_opened", 0))),
            first_ten_done=bool(raw.get("first_ten_done", False)),
            since_legendary=max(0, int(raw.get("since_legendary", 0))),
            since_epic=max(0, int(raw.get("since_epic", 0))),
        )

    async def get_pity(self, user_id: str, pity_key: str) -> PityState:
        async with self._lock:
            data = await self._ensure_loaded()
            user = data.get("users", {}).get(user_id)
            if not isinstance(user, dict):
                return PityState()
            sets = user.get("sets")
            if not isinstance(sets, dict):
                return PityState()
            return self._parse_pity(sets.get(pity_key))

    async def update_after_open(
        self,
        *,
        user_id: str,
        display_name: str,
        pity_key: str,
        new_pity: PityState,
        packs_opened: int,
        total_dust: int,
        legendaries: int,
        golden_legendaries: int,
        signatures: int,
        epics: int,
        best_pack_dust: int,
    ) -> UserPackProfile:
        async with self._lock:
            data = await self._ensure_loaded()
            users = data.setdefault("users", {})
            rec = users.get(user_id)
            if not isinstance(rec, dict):
                rec = {
                    "name": display_name or user_id,
                    "total_packs": 0,
                    "total_dust": 0,
                    "legendaries": 0,
                    "golden_legendaries": 0,
                    "signatures": 0,
                    "epics": 0,
                    "best_pack_dust": 0,
                    "sets": {},
                    "updated_at": 0,
                }
                users[user_id] = rec

            rec["name"] = (display_name or rec.get("name") or user_id).strip()[:32]
            rec["total_packs"] = int(rec.get("total_packs", 0)) + packs_opened
            rec["total_dust"] = int(rec.get("total_dust", 0)) + total_dust
            rec["legendaries"] = int(rec.get("legendaries", 0)) + legendaries
            rec["golden_legendaries"] = (
                int(rec.get("golden_legendaries", 0)) + golden_legendaries
            )
            rec["signatures"] = int(rec.get("signatures", 0)) + signatures
            rec["epics"] = int(rec.get("epics", 0)) + epics
            rec["best_pack_dust"] = max(int(rec.get("best_pack_dust", 0)), best_pack_dust)
            rec["updated_at"] = int(now_timestamp())

            sets = rec.setdefault("sets", {})
            sets[pity_key] = {
                "total_opened": new_pity.total_opened,
                "first_ten_done": new_pity.first_ten_done,
                "since_legendary": new_pity.since_legendary,
                "since_epic": new_pity.since_epic,
            }

            if self._path is not None:
                try:
                    await run_in_thread(_save_json_atomic, self._path, data)
                except OSError as exc:
                    logger.warning(f"保存炉石开包统计失败：{exc}")

            return self._to_profile(user_id, rec)

    async def get_profile(self, user_id: str) -> Optional[UserPackProfile]:
        async with self._lock:
            data = await self._ensure_loaded()
            rec = data.get("users", {}).get(user_id)
            if not isinstance(rec, dict):
                return None
            return self._to_profile(user_id, rec)

    def _to_profile(self, user_id: str, rec: dict) -> UserPackProfile:
        raw_sets = rec.get("sets") if isinstance(rec.get("sets"), dict) else {}
        pity_map = {k: self._parse_pity(v) for k, v in raw_sets.items()}
        return UserPackProfile(
            user_id=user_id,
            name=str(rec.get("name") or user_id),
            total_packs=int(rec.get("total_packs", 0)),
            total_dust=int(rec.get("total_dust", 0)),
            legendaries=int(rec.get("legendaries", 0)),
            golden_legendaries=int(rec.get("golden_legendaries", 0)),
            signatures=int(rec.get("signatures", 0)),
            epics=int(rec.get("epics", 0)),
            best_pack_dust=int(rec.get("best_pack_dust", 0)),
            pity_by_set=pity_map,
        )


@dataclass(frozen=True)
class TrueFalseStat:
    user_id: str
    name: str
    played: int
    correct: int
    current_streak: int
    best_streak: int


class TrueFalseStore:
    def __init__(self, data_dir: Optional[Path] = None):
        self._path: Optional[Path] = (
            Path(data_dir) / TF_STORE_FILENAME if data_dir is not None else None
        )
        self._lock = asyncio.Lock()
        self._data: Optional[dict] = None

    async def _ensure_loaded(self) -> dict:
        if self._data is not None:
            return self._data
        if self._path is None:
            self._data = {"version": 1, "groups": {}}
            return self._data
        self._data = await run_in_thread(_load_json, self._path, "groups")
        return self._data

    async def record_round(
        self,
        group_id: str,
        outcomes: Sequence[Tuple[str, str, bool]],
    ) -> Dict[str, TrueFalseStat]:
        """Record (user_id, display_name, is_correct) for every participant in a round."""
        if not group_id or not outcomes:
            return {}
        async with self._lock:
            data = await self._ensure_loaded()
            groups = data.setdefault("groups", {})
            group = groups.get(group_id)
            if not isinstance(group, dict):
                group = {"players": {}}
                groups[group_id] = group
            players = group.setdefault("players", {})
            now_ts = int(now_timestamp())
            updated: Dict[str, TrueFalseStat] = {}

            for user_id, display_name, is_correct in outcomes:
                rec = players.get(user_id)
                if not isinstance(rec, dict):
                    rec = {
                        "name": display_name or user_id,
                        "played": 0,
                        "correct": 0,
                        "current_streak": 0,
                        "best_streak": 0,
                        "updated_at": 0,
                    }
                    players[user_id] = rec
                rec["name"] = (display_name or rec.get("name") or user_id).strip()[:32]
                rec["played"] = int(rec.get("played", 0)) + 1
                if is_correct:
                    rec["correct"] = int(rec.get("correct", 0)) + 1
                    streak = int(rec.get("current_streak", 0)) + 1
                    rec["current_streak"] = streak
                    rec["best_streak"] = max(int(rec.get("best_streak", 0)), streak)
                else:
                    rec["current_streak"] = 0
                rec["updated_at"] = now_ts
                updated[user_id] = TrueFalseStat(
                    user_id=user_id,
                    name=rec["name"],
                    played=rec["played"],
                    correct=rec["correct"],
                    current_streak=rec["current_streak"],
                    best_streak=rec["best_streak"],
                )

            if self._path is not None:
                try:
                    await run_in_thread(_save_json_atomic, self._path, data)
                except OSError as exc:
                    logger.warning(f"保存真假炉石卡战绩失败：{exc}")
            return updated

    async def top_players(self, group_id: str, limit: int = 10) -> List[TrueFalseStat]:
        async with self._lock:
            data = await self._ensure_loaded()
            group = data.get("groups", {}).get(group_id)
            if not isinstance(group, dict):
                return []
            players = group.get("players")
            if not isinstance(players, dict):
                return []
            stats = [
                TrueFalseStat(
                    user_id=str(uid),
                    name=str(rec.get("name") or uid),
                    played=int(rec.get("played", 0)),
                    correct=int(rec.get("correct", 0)),
                    current_streak=int(rec.get("current_streak", 0)),
                    best_streak=int(rec.get("best_streak", 0)),
                )
                for uid, rec in players.items()
                if isinstance(rec, dict)
            ]
            stats.sort(key=lambda s: (-s.correct, -s.best_streak, s.played, s.user_id))
            return stats[:limit]
