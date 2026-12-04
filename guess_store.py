import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from time import time as now_timestamp
from typing import Dict, List, Optional

from astrbot.api import logger

from .hearthstone_data import run_in_thread

STORE_FILENAME = "guess_leaderboard.json"


@dataclass(frozen=True)
class PlayerStat:
    user_id: str
    name: str
    score: int
    correct: int
    snipes: int
    current_streak: int
    best_streak: int
    updated_at: int


def _load_json(path: Path) -> dict:
    if not path.is_file():
        return {"version": 1, "groups": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "groups": {}}
    if not isinstance(raw, dict) or not isinstance(raw.get("groups"), dict):
        return {"version": 1, "groups": {}}
    return raw


def _save_json_atomic(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)


class GuessLeaderboardStore:
    def __init__(self, data_dir: Optional[Path] = None):
        self._path: Optional[Path] = (
            Path(data_dir) / STORE_FILENAME if data_dir is not None else None
        )
        self._lock = asyncio.Lock()
        self._data: Optional[dict] = None

    async def _ensure_loaded(self) -> dict:
        if self._data is not None:
            return self._data
        if self._path is None:
            self._data = {"version": 1, "groups": {}}
            return self._data
        self._data = await run_in_thread(_load_json, self._path)
        return self._data

    async def record_win(
        self,
        group_id: str,
        user_id: str,
        display_name: str,
        points: int,
        is_snipe: bool,
    ) -> PlayerStat:
        async with self._lock:
            data = await self._ensure_loaded()
            groups = data.setdefault("groups", {})
            group = groups.get(group_id)
            if not isinstance(group, dict):
                group = {"last_winner_id": "", "players": {}}
                groups[group_id] = group
            players = group.setdefault("players", {})
            last_winner = str(group.get("last_winner_id") or "")

            if last_winner and last_winner != user_id and last_winner in players:
                prev = players[last_winner]
                if isinstance(prev, dict):
                    prev["current_streak"] = 0

            rec = players.get(user_id)
            if not isinstance(rec, dict):
                rec = {
                    "name": display_name or user_id,
                    "score": 0,
                    "correct": 0,
                    "snipes": 0,
                    "current_streak": 0,
                    "best_streak": 0,
                    "updated_at": 0,
                }
                players[user_id] = rec

            now_ts = int(now_timestamp())
            rec["name"] = (display_name or rec.get("name") or user_id).strip()[:32]
            rec["score"] = int(rec.get("score", 0)) + int(points)
            rec["correct"] = int(rec.get("correct", 0)) + 1
            if is_snipe:
                rec["snipes"] = int(rec.get("snipes", 0)) + 1
            streak = (int(rec.get("current_streak", 0)) + 1) if last_winner == user_id else 1
            rec["current_streak"] = streak
            rec["best_streak"] = max(int(rec.get("best_streak", 0)), streak)
            rec["updated_at"] = now_ts
            group["last_winner_id"] = user_id

            if self._path is not None:
                try:
                    await run_in_thread(_save_json_atomic, self._path, data)
                except OSError as exc:
                    logger.warning(f"保存炉石猜卡排行榜失败：{exc}")

            return PlayerStat(
                user_id=user_id,
                name=rec["name"],
                score=rec["score"],
                correct=rec["correct"],
                snipes=rec["snipes"],
                current_streak=rec["current_streak"],
                best_streak=rec["best_streak"],
                updated_at=rec["updated_at"],
            )

    async def top_players(self, group_id: str, limit: int = 10) -> List[PlayerStat]:
        async with self._lock:
            data = await self._ensure_loaded()
            group = data.get("groups", {}).get(group_id)
            if not isinstance(group, dict):
                return []
            players = group.get("players")
            if not isinstance(players, dict):
                return []
            stats: List[PlayerStat] = []
            for uid, rec in players.items():
                if not isinstance(rec, dict):
                    continue
                stats.append(
                    PlayerStat(
                        user_id=str(uid),
                        name=str(rec.get("name") or uid),
                        score=int(rec.get("score", 0)),
                        correct=int(rec.get("correct", 0)),
                        snipes=int(rec.get("snipes", 0)),
                        current_streak=int(rec.get("current_streak", 0)),
                        best_streak=int(rec.get("best_streak", 0)),
                        updated_at=int(rec.get("updated_at", 0)),
                    )
                )
            stats.sort(
                key=lambda s: (
                    -s.score,
                    -s.correct,
                    -s.snipes,
                    -s.best_streak,
                    s.user_id,
                )
            )
            return stats[:limit]
