"""Tests for the Blueair humidifier platform."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.components.humidifier import (
    ATTR_AVAILABLE_MODES,
    ATTR_HUMIDITY,
    ATTR_MAX_HUMIDITY,
    ATTR_MIN_HUMIDITY,
    ATTR_MODE,
    DOMAIN as HUMIDIFIER_DOMAIN,
    SERVICE_SET_HUMIDITY,
    SERVICE_SET_MODE,
)
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_OFF, SERVICE_TURN_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
import pytest

from .conftest import entity_object, make_combo, make_humidifier, make_two_in_one_pro

HUMIDIFIER = "humidifier.nursery_humidifier"
COMBO = "humidifier.living_room_humidifier"
TWO_IN_ONE_PRO = "humidifier.unit_humidifier"


async def _call(hass: HomeAssistant, service: str, entity_id: str, **data: Any) -> None:
    """Call a humidifier service and wait for it.

    Args:
        hass: Home Assistant instance.
        service: Humidifier service name.
        entity_id: Target humidifier.
        data: Service data.
    """
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )


@pytest.mark.asyncio
async def test_humidifier_reports_humidity_and_mode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Report the target and current humidity and the active mode."""
    await setup_blueair(aws=[make_humidifier()])

    state = hass.states.get(HUMIDIFIER)

    assert state.state == "on"
    assert state.attributes[ATTR_HUMIDITY] == 45
    assert state.attributes["current_humidity"] == 38
    assert state.attributes[ATTR_MODE] == "fan_speed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("auto", {"night_mode": False, "fan_auto_mode": True, "standby": False}),
        ("sleep", {"night_mode": True, "fan_auto_mode": False, "standby": False}),
        ("fan_speed", {"fan_auto_mode": False, "night_mode": False, "standby": False}),
    ],
)
async def test_humidifier_set_mode(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    mode: str,
    expected: dict[str, Any],
) -> None:
    """Switch between auto, sleep and fan-speed modes."""
    device = make_humidifier()
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_MODE, HUMIDIFIER, mode=mode)

    for attribute, value in expected.items():
        assert getattr(device, attribute) is value


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["auto", "fan_speed"])
async def test_humidifier_leaves_sleep_mode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any], target: str
) -> None:
    """Keep the device running in sleep and clear night mode when leaving it."""
    device = make_humidifier()
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_MODE, HUMIDIFIER, mode="sleep")
    await hass.async_block_till_done()
    state = hass.states.get(HUMIDIFIER)
    assert state.state == "on"
    assert state.attributes[ATTR_MODE] == "sleep"

    await _call(hass, SERVICE_SET_MODE, HUMIDIFIER, mode=target)
    await hass.async_block_till_done()
    state = hass.states.get(HUMIDIFIER)
    assert state.state == "on"
    assert state.attributes[ATTR_MODE] == target
    assert device.night_mode is False


@pytest.mark.asyncio
async def test_humidifier_rejects_an_unknown_mode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Raise a translated validation error for a mode the humidifier lacks."""
    await setup_blueair(aws=[make_humidifier()])

    with pytest.raises(ServiceValidationError) as raised:
        await entity_object(hass, HUMIDIFIER).async_set_mode("turbo")

    assert raised.value.translation_key == "invalid_mode"
    assert raised.value.translation_placeholders == {"mode": "turbo"}


@pytest.mark.asyncio
async def test_humidifier_set_humidity_turns_on_auto(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Store the target humidity and switch to auto, the mode that uses it."""
    device = make_humidifier(standby=True)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_HUMIDITY, HUMIDIFIER, humidity=55)

    assert device.auto_regulated_humidity == 55
    assert device.fan_auto_mode is True
    assert device.standby is False


@pytest.mark.asyncio
async def test_humidifier_turn_off_and_on(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Put the humidifier in standby and back."""
    device = make_humidifier()
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_TURN_OFF, HUMIDIFIER)
    assert device.standby is True
    await _call(hass, SERVICE_TURN_ON, HUMIDIFIER)
    assert device.standby is False


@pytest.mark.asyncio
async def test_combo_humidifier_toggles_humidification_only(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Switch humidification on a 2-in-1 without powering the purifier down."""
    device = make_combo()
    await setup_blueair(aws=[device])

    state = hass.states.get(COMBO)
    assert state.state == "on"
    assert state.attributes[ATTR_HUMIDITY] == 50

    await _call(hass, SERVICE_TURN_OFF, COMBO)
    assert device.humidifier_mode is False
    assert device.standby is False

    await _call(hass, SERVICE_SET_HUMIDITY, COMBO, humidity=60)
    assert device.auto_regulated_humidity == 60

    await _call(hass, SERVICE_TURN_ON, COMBO)
    assert device.humidifier_mode is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hum_sub_mode", "expected_mode"),
    [
        (1, "fan_speed"),
        (2, "auto"),
        (3, "sleep"),
        (5, "skin"),
    ],
)
async def test_two_in_one_pro_reports_humidify_modes(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    hum_sub_mode: int,
    expected_mode: str,
) -> None:
    """Expose all four 2-in-1 Pro humidify modes and the 30-80 humidity range."""
    await setup_blueair(aws=[make_two_in_one_pro(hum_sub_mode=hum_sub_mode)])

    state = hass.states.get(TWO_IN_ONE_PRO)

    assert state is not None
    assert state.state == "on"
    assert state.attributes[ATTR_MODE] == expected_mode
    assert state.attributes[ATTR_AVAILABLE_MODES] == ["fan_speed", "auto", "sleep", "skin"]
    assert state.attributes[ATTR_MIN_HUMIDITY] == 30
    assert state.attributes[ATTR_MAX_HUMIDITY] == 80
    assert state.attributes[ATTR_HUMIDITY] == 45


@pytest.mark.asyncio
async def test_two_in_one_pro_is_off_in_purify_only(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Treat purify-only as humidifier off even while the purifier is running."""
    await setup_blueair(aws=[make_two_in_one_pro(main_mode=0, hum_sub_mode=2)])

    state = hass.states.get(TWO_IN_ONE_PRO)

    assert state is not None
    assert state.state == "off"
    assert state.attributes.get(ATTR_MODE) is None


@pytest.mark.asyncio
async def test_two_in_one_pro_mode_is_none_when_hum_sub_mode_is_unknown(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Report no humidifier mode while humidify is on but humsubmode is missing."""
    await setup_blueair(aws=[make_two_in_one_pro(hum_sub_mode=None)])

    state = hass.states.get(TWO_IN_ONE_PRO)

    assert state is not None
    assert state.state == "on"
    assert state.attributes.get(ATTR_MODE) is None


@pytest.mark.asyncio
async def test_two_in_one_pro_turn_off_keeps_purifier_running(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave standby false and switch to purify-only when humidify is turned off."""
    device = make_two_in_one_pro()
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_TURN_OFF, TWO_IN_ONE_PRO)

    assert device.main_mode == 0
    assert device.standby is False
    assert hass.states.get(TWO_IN_ONE_PRO).state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"standby": True, "main_mode": 0},
        {"standby": False, "main_mode": 0},
        {"standby": True, "main_mode": 5},
    ],
)
async def test_two_in_one_pro_turn_on_enters_humidify(
    hass: HomeAssistant, setup_blueair: Callable[..., Any], overrides: dict[str, Any]
) -> None:
    """Power the 2-in-1 Pro on if needed and enter humidify without stopping the fan."""
    device = make_two_in_one_pro(**overrides)
    await setup_blueair(aws=[device])
    entering = overrides.get("main_mode", 5) != 5

    with patch(
        "custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock
    ) as mocked_sleep:
        await _call(hass, SERVICE_TURN_ON, TWO_IN_ONE_PRO)

    if entering:
        mocked_sleep.assert_awaited_once_with(2.0)
    else:
        mocked_sleep.assert_not_awaited()
    assert device.standby is False
    assert device.main_mode == 5
    assert hass.states.get(TWO_IN_ONE_PRO).state == "on"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ap_sub_mode", "fan_speed", "hum_sub_mode", "writes_speed"),
    [
        (1, 37, 1, True),
        (2, 64, 2, False),
        (3, 64, 3, False),
    ],
)
async def test_two_in_one_pro_turn_on_carries_over_purify_fan_mode(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    ap_sub_mode: int,
    fan_speed: int,
    hum_sub_mode: int,
    writes_speed: bool,
) -> None:
    """Keep the purify fan mode when humidify is turned on."""
    device = make_two_in_one_pro(
        main_mode=0,
        ap_sub_mode=ap_sub_mode,
        fan_speed=fan_speed,
        hum_sub_mode=1 if hum_sub_mode != 1 else 2,
    )
    await setup_blueair(aws=[device])

    with patch(
        "custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock
    ) as mocked_sleep:
        await _call(hass, SERVICE_TURN_ON, TWO_IN_ONE_PRO)

    mocked_sleep.assert_awaited_once_with(2.0)
    assert device.main_mode == 5
    assert device.hum_sub_mode == hum_sub_mode
    assert device.fan_speed == fan_speed
    write_keys = [write[1] for write in device.api.writes]
    assert "humsubmode" in write_keys
    if writes_speed:
        assert write_keys[-2:] == ["humsubmode", "fanspeed"]
    else:
        assert "fanspeed" not in write_keys


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"ap_sub_mode": None},
        {"ap_sub_mode": "manual"},
        {"ap_sub_mode": 1, "fan_speed": None},
        {"ap_sub_mode": 1, "fan_speed": "fast"},
    ],
)
async def test_two_in_one_pro_turn_on_carryover_tolerates_unreadable_fan_state(
    hass: HomeAssistant, setup_blueair: Callable[..., Any], overrides: dict[str, Any]
) -> None:
    """Enter humidify when the purify fan mode or speed cannot be read cleanly."""
    device = make_two_in_one_pro(main_mode=0, hum_sub_mode=2, **overrides)
    await setup_blueair(aws=[device])

    with patch("custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock):
        await _call(hass, SERVICE_TURN_ON, TWO_IN_ONE_PRO)

    assert device.main_mode == 5
    if overrides.get("ap_sub_mode") == 1:
        assert device.hum_sub_mode == 1
        assert "fanspeed" not in [write[1] for write in device.api.writes]
    else:
        assert "humsubmode" not in [write[1] for write in device.api.writes]


@pytest.mark.asyncio
async def test_two_in_one_pro_turn_on_skips_unknown_purify_fan_mode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Enter humidify without a fan-mode write when purify apsubmode cannot be carried over."""
    device = make_two_in_one_pro(main_mode=0, ap_sub_mode=4, hum_sub_mode=2, fan_speed=64)
    await setup_blueair(aws=[device])

    with patch(
        "custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock
    ) as mocked_sleep:
        await _call(hass, SERVICE_TURN_ON, TWO_IN_ONE_PRO)

    mocked_sleep.assert_awaited_once_with(2.0)
    assert device.main_mode == 5
    assert "humsubmode" not in [write[1] for write in device.api.writes]
    assert "fanspeed" not in [write[1] for write in device.api.writes]


@pytest.mark.asyncio
async def test_two_in_one_pro_turn_on_keeps_humidify_fan_mode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave the humidify fan mode alone when humidify is already on."""
    device = make_two_in_one_pro(main_mode=5, hum_sub_mode=1, ap_sub_mode=2, fan_speed=37)
    await setup_blueair(aws=[device])

    with patch(
        "custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock
    ) as mocked_sleep:
        await _call(hass, SERVICE_TURN_ON, TWO_IN_ONE_PRO)

    mocked_sleep.assert_not_awaited()
    assert device.hum_sub_mode == 1
    assert device.api.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "hum_sub_mode"),
    [
        ("fan_speed", 1),
        ("auto", 2),
        ("sleep", 3),
        ("skin", 5),
    ],
)
async def test_two_in_one_pro_set_mode_from_purify_waits_for_firmware(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    mode: str,
    hum_sub_mode: int,
) -> None:
    """Enter humidify, wait for the firmware Auto reset, then write humsubmode."""
    device = make_two_in_one_pro(main_mode=0, hum_sub_mode=1)
    await setup_blueair(aws=[device])

    with patch(
        "custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock
    ) as mocked_sleep:
        await _call(hass, SERVICE_SET_MODE, TWO_IN_ONE_PRO, mode=mode)

    mocked_sleep.assert_awaited_once_with(2.0)
    assert device.standby is False
    assert device.main_mode == 5
    assert device.hum_sub_mode == hum_sub_mode
    assert hass.states.get(TWO_IN_ONE_PRO).attributes[ATTR_MODE] == mode


@pytest.mark.asyncio
async def test_two_in_one_pro_set_mode_while_humidifying_skips_wait(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Skip the firmware settle wait when already in humidify."""
    device = make_two_in_one_pro(main_mode=5, hum_sub_mode=2)
    await setup_blueair(aws=[device])

    with patch(
        "custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock
    ) as mocked_sleep:
        await _call(hass, SERVICE_SET_MODE, TWO_IN_ONE_PRO, mode="skin")

    mocked_sleep.assert_not_awaited()
    assert device.hum_sub_mode == 5


@pytest.mark.asyncio
async def test_two_in_one_pro_set_mode_powers_on_from_standby(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Power on a 2-in-1 Pro that was in standby before selecting a humidify mode."""
    device = make_two_in_one_pro(standby=True, main_mode=0, hum_sub_mode=1)
    await setup_blueair(aws=[device])

    with patch("custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock):
        await _call(hass, SERVICE_SET_MODE, TWO_IN_ONE_PRO, mode="sleep")

    assert device.standby is False
    assert device.main_mode == 5
    assert device.hum_sub_mode == 3


@pytest.mark.asyncio
async def test_two_in_one_pro_rejects_an_unknown_mode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Raise a translated validation error for a mode the 2-in-1 Pro lacks."""
    await setup_blueair(aws=[make_two_in_one_pro()])

    with pytest.raises(ServiceValidationError) as raised:
        await entity_object(hass, TWO_IN_ONE_PRO).async_set_mode("turbo")

    assert raised.value.translation_key == "invalid_mode"
    assert raised.value.translation_placeholders == {"mode": "turbo"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested", "clamped"), [(10, 30), (30, 30), (55, 55), (80, 80), (95, 80)]
)
async def test_two_in_one_pro_set_humidity_clamps_and_selects_auto(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    requested: int,
    clamped: int,
) -> None:
    """Clamp the 2-in-1 Pro target to 30-80 and switch humidify to Auto."""
    device = make_two_in_one_pro(main_mode=0, hum_sub_mode=1, auto_regulated_humidity=45)
    await setup_blueair(aws=[device])

    with patch(
        "custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock
    ) as mocked_sleep:
        await entity_object(hass, TWO_IN_ONE_PRO).async_set_humidity(requested)

    mocked_sleep.assert_awaited_once_with(2.0)
    assert device.auto_regulated_humidity == clamped
    assert device.standby is False
    assert device.main_mode == 5
    assert device.hum_sub_mode == 2


@pytest.mark.asyncio
async def test_two_in_one_pro_set_humidity_keeps_auto(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave humsubmode unchanged when the 2-in-1 Pro is already in Auto."""
    device = make_two_in_one_pro(main_mode=5, hum_sub_mode=2)
    await setup_blueair(aws=[device])
    writes_before = [write[1] for write in device.api.writes]

    with patch(
        "custom_components.ha_blueair.humidifier.sleep", new_callable=AsyncMock
    ) as mocked_sleep:
        await _call(hass, SERVICE_SET_HUMIDITY, TWO_IN_ONE_PRO, humidity=50)

    mocked_sleep.assert_not_awaited()
    assert device.auto_regulated_humidity == 50
    assert device.hum_sub_mode == 2
    assert "humsubmode" not in [write[1] for write in device.api.writes[len(writes_before) :]]


@pytest.mark.asyncio
async def test_standalone_humidifier_is_unchanged_without_hum_sub_mode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Keep standalone humidifier power and mode handling when humsubmode is absent."""
    device = make_humidifier()
    await setup_blueair(aws=[device])

    state = hass.states.get(HUMIDIFIER)
    assert state.attributes[ATTR_AVAILABLE_MODES] == ["auto", "sleep", "fan_speed"]
    assert ATTR_MIN_HUMIDITY not in state.attributes or state.attributes[ATTR_MIN_HUMIDITY] == 0

    await _call(hass, SERVICE_TURN_OFF, HUMIDIFIER)
    assert device.standby is True
