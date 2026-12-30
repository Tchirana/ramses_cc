"""Tests for the actions to pull and push a schedule."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.ramses_cc import async_setup
from custom_components.ramses_cc.climate import RamsesZone
from custom_components.ramses_cc.const import DOMAIN
from custom_components.ramses_cc.coordinator import RamsesCoordinator
from custom_components.ramses_cc.water_heater import RamsesWaterHeater
from ramses_rf.exceptions import ScheduleError, ScheduleFlowError
from ramses_rf.gateway import Gateway, GatewayConfig
from ramses_rf.schedules import Schedules
from ramses_rf.schemas import load_schema
from ramses_tx.exceptions import ProtocolSendFailed

CTL = "01:145038"
OLD = [{"day_of_week": 0, "switchpoints": []}]
NEW = [{"day_of_week": 1, "switchpoints": []}]

type Entity = RamsesZone | RamsesWaterHeater


@pytest.fixture(params=["02", "HW"])
async def entity(
    request: pytest.FixtureRequest, hass: HomeAssistant
) -> AsyncGenerator[Entity]:
    """Return the entity of a real zone and of a real DHW."""
    gwy = Gateway("/dev/null", config=GatewayConfig(disable_discovery=True))
    load_schema(
        gwy,
        main_tcs=CTL,
        **{
            CTL: {
                "zones": {"02": {"actuators": ["04:111111"]}},
                "stored_hotwater": {"sensor": "07:111111"},
            }
        },
    )
    tcs = gwy.device_registry.system_by_id[CTL]
    coordinator = MagicMock()
    coordinator.schedules = MagicMock(spec=Schedules)
    coordinator.schedules.pull = AsyncMock(
        return_value={"version": 5, "schedule": OLD}
    )
    coordinator.schedules.push = AsyncMock(
        return_value={"version": 6, "schedule": NEW}
    )
    description = MagicMock(key="test")
    result: Entity = (
        RamsesWaterHeater(coordinator, tcs.dhw, description)
        if request.param == "HW"
        else RamsesZone(coordinator, tcs.zones[0], description)
    )
    result.hass = hass
    with patch.object(result, "async_write_ha_state"):
        yield result
    await gwy.stop()


def _args(entity: Entity) -> tuple[str, str]:
    return CTL, "HW" if isinstance(entity, RamsesWaterHeater) else "02"


async def _pull(entity: Entity, **kwargs: Any) -> dict[str, Any]:
    if isinstance(entity, RamsesWaterHeater):
        return await entity.async_pull_dhw_schedule(**kwargs)
    return await entity.async_pull_zone_schedule(**kwargs)


async def _push(entity: Entity, schedule: Any) -> dict[str, Any]:
    if isinstance(entity, RamsesWaterHeater):
        return await entity.async_push_dhw_schedule(schedule)
    return await entity.async_push_zone_schedule(schedule)


def _shown(entity: Entity) -> tuple[Any, Any]:
    attrs = entity.extra_state_attributes
    return attrs["schedule"], attrs["schedule_version"]


@pytest.mark.parametrize("force_io", [False, True])
async def test_pull(entity: Entity, force_io: bool) -> None:
    """The schedule is returned, and shown in the attributes."""
    result = await _pull(entity, force_io=force_io)

    assert result == {"schedule": OLD, "version": 5}
    assert _shown(entity) == (OLD, 5)
    entity.async_write_ha_state.assert_called_once()
    entity.coordinator.schedules.pull.assert_awaited_once_with(
        *_args(entity), force=force_io
    )


@pytest.mark.parametrize(
    "schedule",
    [NEW, {"schedule": NEW}, json.dumps(NEW), json.dumps({"schedule": NEW})],
)
async def test_push(entity: Entity, schedule: Any) -> None:
    """The new schedule replaces the one that was pulled."""
    await _pull(entity)

    assert await _push(entity, schedule) == {"schedule": NEW, "version": 6}

    assert _shown(entity) == (NEW, 6)
    entity.coordinator.schedules.push.assert_awaited_once_with(
        *_args(entity), NEW
    )


@pytest.mark.parametrize("schedule", ["{", "{}", {"day": 1}, "1"])
async def test_push_of_what_is_no_schedule(
    entity: Entity, schedule: Any
) -> None:
    """Nothing is sent."""
    with pytest.raises(ServiceValidationError):
        await _push(entity, schedule)

    entity.coordinator.schedules.push.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ScheduleError("invalid"), ServiceValidationError),
        (ScheduleFlowError("rejected"), HomeAssistantError),
        (ProtocolSendFailed("no gateway"), HomeAssistantError),
    ],
)
async def test_failed_push(
    entity: Entity, error: Exception, expected: type[Exception]
) -> None:
    """The attributes keep the schedule that is in the controller."""
    await _pull(entity)
    entity.coordinator.schedules.push.side_effect = error

    with pytest.raises(HomeAssistantError) as err:
        await _push(entity, NEW)

    assert type(err.value) is expected
    assert _shown(entity) == (OLD, 5)


@pytest.mark.parametrize(
    "error",
    [ScheduleFlowError("no reply"), ProtocolSendFailed("no gateway")],
)
async def test_failed_pull(entity: Entity, error: Exception) -> None:
    """The error is one that Home Assistant can show."""
    entity.coordinator.schedules.pull.side_effect = error

    with pytest.raises(HomeAssistantError, match=str(error)):
        await _pull(entity)


@pytest.mark.parametrize("action", ["get", "set"])
async def test_the_other_actions_take_over(
    entity: Entity, action: str
) -> None:
    """What they read or wrote is newer than what was pulled."""
    await _pull(entity)
    kind = "dhw" if isinstance(entity, RamsesWaterHeater) else "zone"
    args = [NEW] if action == "set" else []

    with patch.object(entity._device, f"{action}_schedule", AsyncMock()):
        await getattr(entity, f"async_{action}_{kind}_schedule")(*args)

    assert _shown(entity) != (OLD, 5)


async def test_schedules_of_the_coordinator() -> None:
    """They are kept, and need a gateway."""
    schedules: Any = RamsesCoordinator.__dict__["schedules"].func
    with pytest.raises(HomeAssistantError, match="not ready"):
        schedules(MagicMock(client=None))

    client = MagicMock()
    assert schedules(MagicMock(client=client))._gateway is client


async def test_actions_are_registered(hass: HomeAssistant) -> None:
    """They can return the schedule."""
    assert await async_setup(hass, {})

    for action in ("pull", "push"):
        for kind in ("zone", "dhw"):
            assert (
                hass.services.supports_response(
                    DOMAIN, f"{action}_{kind}_schedule"
                )
                is SupportsResponse.OPTIONAL
            )
