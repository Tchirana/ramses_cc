"""Actions to pull a schedule from a controller, and to push one to it."""

from __future__ import annotations

import json
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any, cast

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from ramses_rf.const import HW
from ramses_rf.exceptions import (
    RamsesException,
    ScheduleError,
    ScheduleFlowError,
)
from ramses_rf.schedules import StoredSchedule
from ramses_rf.systems import DhwZone, Zone
from ramses_rf.typing import WeeklySchedule

from .const import ATTR_SCHEDULE, DOMAIN

if TYPE_CHECKING:
    from .coordinator import RamsesCoordinator


async def async_pull_schedule(
    coordinator: RamsesCoordinator,
    zone: Zone | DhwZone,
    force_io: bool = False,
) -> dict[str, Any]:
    """Return the schedule that is in the controller, and its version.

    :param coordinator: The coordinator of the zone.
    :type coordinator: RamsesCoordinator
    :param zone: The zone, or the DHW.
    :type zone: Zone | DhwZone
    :param force_io: Read the schedule even if it did not change.
    :type force_io: bool
    :returns: The schedule, and its version (None if not known).
    :rtype: dict[str, Any]
    :raises HomeAssistantError: If the schedule could not be read.
    """
    try:
        return await _response(
            coordinator.schedules.pull(
                zone.tcs.id, _zone_index(zone), force=force_io
            )
        )
    except (RamsesException, TimeoutError) as err:
        raise HomeAssistantError(f"Failed to pull schedule: {err}") from err


async def async_push_schedule(
    coordinator: RamsesCoordinator,
    zone: Zone | DhwZone,
    schedule: str | dict[str, Any] | list[Any],
) -> dict[str, Any]:
    """Write a schedule to the controller.

    :param coordinator: The coordinator of the zone.
    :type coordinator: RamsesCoordinator
    :param zone: The zone, or the DHW.
    :type zone: Zone | DhwZone
    :param schedule: The schedule, or a JSON string of it.
    :type schedule: str | dict[str, Any] | list[Any]
    :returns: The schedule, and its new version (None if not known).
    :rtype: dict[str, Any]
    :raises ServiceValidationError: If the schedule is not valid.
    :raises HomeAssistantError: If the schedule was not accepted.
    """
    try:
        payload = (
            json.loads(schedule) if isinstance(schedule, str) else schedule
        )
        if isinstance(payload, dict):
            payload = payload.get(ATTR_SCHEDULE)
        if not isinstance(payload, list):
            raise ScheduleError("The schedule is not a list of days")

        return await _response(
            coordinator.schedules.push(
                zone.tcs.id, _zone_index(zone), cast(WeeklySchedule, payload)
            )
        )
    except ScheduleFlowError as err:
        raise HomeAssistantError(f"Failed to push schedule: {err}") from err
    except (ScheduleError, json.JSONDecodeError) as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="error_set_schedule",
            translation_placeholders={"error": str(err)},
        ) from err
    except (RamsesException, TimeoutError) as err:
        raise HomeAssistantError(f"Failed to push schedule: {err}") from err


async def _response(stored: Awaitable[StoredSchedule]) -> dict[str, Any]:
    """Return a stored schedule as the response of an action."""
    result = await stored
    return {"schedule": result["schedule"], "version": result["version"]}


def _zone_index(zone: Zone | DhwZone) -> str:
    """Return the zone number, or 'HW' for the DHW."""
    return HW if isinstance(zone, DhwZone) else zone.index
