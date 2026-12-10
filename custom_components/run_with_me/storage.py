"""Persistence for finished runs and for crash-safe active-run state."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    MAX_HISTORY_RUNS,
    STORAGE_KEY_ACTIVE,
    STORAGE_KEY_HISTORY,
    STORAGE_VERSION,
)
from .models import HistoryStats, RunSummary

_LOGGER = logging.getLogger(__name__)


class RunHistoryStore:
    """Stores finished runs and derives aggregates and personal records."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialise the store for one config entry."""
        self._store = Store[dict[str, Any]](
            hass, STORAGE_VERSION, STORAGE_KEY_HISTORY.format(entry_id=entry_id)
        )
        self._runs: list[RunSummary] = []
        self._loaded = False

    @property
    def runs(self) -> list[RunSummary]:
        """Finished runs, newest first."""
        return self._runs

    async def async_load(self) -> list[RunSummary]:
        """Load history from disk once."""
        if self._loaded:
            return self._runs
        data = await self._store.async_load()
        runs: list[RunSummary] = []
        if data:
            for raw in data.get("runs", []):
                summary = RunSummary.from_dict(raw)
                if summary is not None:
                    runs.append(summary)
        runs.sort(key=lambda run: run.started_at, reverse=True)
        self._runs = runs
        self._loaded = True
        return self._runs

    async def async_add(self, summary: RunSummary) -> None:
        """Append a finished run and persist."""
        await self.async_load()
        self._runs.insert(0, summary)
        del self._runs[MAX_HISTORY_RUNS:]
        await self._async_save()

    async def async_delete(self, run_id: str) -> bool:
        """Remove a run by id. Returns whether anything was removed."""
        await self.async_load()
        before = len(self._runs)
        self._runs = [run for run in self._runs if run.run_id != run_id]
        if len(self._runs) == before:
            return False
        await self._async_save()
        return True

    async def _async_save(self) -> None:
        await self._store.async_save({"runs": [run.to_dict() for run in self._runs]})

    def stats(self) -> HistoryStats:
        """Aggregate weekly/monthly totals and personal records."""
        if not self._runs:
            return HistoryStats()

        now = dt_util.now()
        week_start = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        month_start = now.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )

        runs_this_week = 0
        distance_week = 0.0
        distance_month = 0.0
        pr_5k: float | None = None
        pr_10k: float | None = None
        longest = 0.0

        for run in self._runs:
            started_local = dt_util.as_local(run.started_at)
            if started_local >= week_start:
                runs_this_week += 1
                distance_week += run.distance_m
            if started_local >= month_start:
                distance_month += run.distance_m
            longest = max(longest, run.distance_m)
            if run.time_to_5k_s and (pr_5k is None or run.time_to_5k_s < pr_5k):
                pr_5k = run.time_to_5k_s
            if run.time_to_10k_s and (pr_10k is None or run.time_to_10k_s < pr_10k):
                pr_10k = run.time_to_10k_s

        return HistoryStats(
            total_runs=len(self._runs),
            runs_this_week=runs_this_week,
            distance_this_week_m=distance_week,
            distance_this_month_m=distance_month,
            pr_5k_s=pr_5k,
            pr_10k_s=pr_10k,
            longest_run_m=longest,
            last_run_at=self._runs[0].started_at,
        )


class ActiveRunStore:
    """Persists the in-flight run so a restart resumes instead of losing it."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialise the store for one config entry."""
        self._store = Store[dict[str, Any]](
            hass, STORAGE_VERSION, STORAGE_KEY_ACTIVE.format(entry_id=entry_id)
        )

    async def async_load(self) -> dict[str, Any] | None:
        """Load a previously persisted active run, if any."""
        try:
            return await self._store.async_load()
        except Exception as err:  # pragma: no cover - corrupt store
            _LOGGER.warning("Could not read active run state: %s", err)
            return None

    async def async_save(self, data: dict[str, Any]) -> None:
        """Persist the active run snapshot."""
        await self._store.async_save(data)

    async def async_clear(self) -> None:
        """Drop the active run snapshot."""
        await self._store.async_remove()
