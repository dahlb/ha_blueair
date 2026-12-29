"""Tests for the Blueair fan platform."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

from aiohttp import ClientConnectionError
from homeassistant.components.fan import (
    ATTR_PERCENTAGE,
    ATTR_PRESET_MODE,
    DOMAIN as FAN_DOMAIN,
    SERVICE_SET_PERCENTAGE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.ha_blueair.coordinator import BlueairUpdateCoordinator
from custom_components.ha_blueair.fan import (
    _CLASSIC_PRESETS,
    _COMBO_PRESETS,
    _SIGNATURE_PRESETS,
    _percentage_speed,
    _preset_family,
    _speed_percentage,
)

from .conftest import (
    FakeAwsApi,
    entity_object,
    make_aws_device,
    make_combo,
    make_legacy_device,
    make_purifier,
    make_two_in_one_pro,
)

PURIFIER = "fan.bedroom_fan"


async def _call(hass: HomeAssistant, service: str, entity_id: str, **data: Any) -> None:
    """Call a fan service and wait for it.

    Args:
        hass: Home Assistant instance.
        service: Fan service name.
        entity_id: Target fan.
        data: Service data.
    """
    await hass.services.async_call(
        FAN_DOMAIN, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )


@pytest.fixture(autouse=True)
def no_night_mode_wait() -> Any:
    """Skip the 2 s wait the AWS fan makes after leaving night mode.

    Yields:
        AsyncMock: The patched sleep.
    """
    with patch("custom_components.ha_blueair.fan.sleep", AsyncMock()) as mock_sleep:
        yield mock_sleep


@pytest.mark.asyncio
async def test_aws_fan_reports_speed_and_presets(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Show the speed as a percentage of the device's speed count, with auto/night presets."""
    await setup_blueair(aws=[make_purifier()])

    state = hass.states.get(PURIFIER)

    assert state is not None
    assert state.state == "on"
    # high_* purifiers use a 0-91 speed scale; 37 is the second gear.
    assert state.attributes[ATTR_PERCENTAGE] == 40
    assert state.attributes["preset_modes"] == ["auto", "night"]
    assert state.attributes[ATTR_PRESET_MODE] is None


@pytest.mark.asyncio
async def test_aws_fan_night_preset_can_be_turned_off_in_options(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave Night out of the presets when the night_preset option is off."""
    await setup_blueair(aws=[make_purifier()], options={"night_preset": False})

    assert hass.states.get(PURIFIER).attributes["preset_modes"] == ["auto"]


@pytest.mark.asyncio
async def test_aws_fan_set_percentage_leaves_auto_and_night_first(
    hass: HomeAssistant, setup_blueair: Callable[..., Any], no_night_mode_wait: AsyncMock
) -> None:
    """Turn off auto and night mode before writing a manual speed."""
    device = make_purifier(fan_auto_mode=True, night_mode=True)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_PERCENTAGE, PURIFIER, percentage=100)

    assert device.fan_auto_mode is False
    assert device.night_mode is False
    assert device.fan_speed == 91
    no_night_mode_wait.assert_awaited_once_with(2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("preset", "attribute"), [("auto", "fan_auto_mode"), ("night", "night_mode")]
)
async def test_aws_fan_set_preset(
    hass: HomeAssistant, setup_blueair: Callable[..., Any], preset: str, attribute: str
) -> None:
    """Switch the auto or night preset on."""
    device = make_purifier()
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_PRESET_MODE, PURIFIER, preset_mode=preset)

    assert getattr(device, attribute) is True
    assert hass.states.get(PURIFIER).attributes[ATTR_PRESET_MODE] == preset


@pytest.mark.asyncio
async def test_aws_fan_turn_off_and_on(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Put the device in standby, and bring it back at 50% if it forgot its speed."""
    device = make_purifier()
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_TURN_OFF, PURIFIER)
    assert device.standby is True

    device.fan_speed = 0
    await _call(hass, SERVICE_TURN_ON, PURIFIER)
    assert device.standby is False
    assert device.fan_speed == round(0.5 * 91)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({ATTR_PRESET_MODE: "auto"}, {"fan_auto_mode": True}),
        ({ATTR_PERCENTAGE: 100}, {"fan_speed": 91}),
        ({}, {"fan_speed": 37}),
    ],
)
async def test_aws_fan_turn_on_resumes_or_applies_the_request(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    data: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Apply a preset or speed with turn_on, or resume the last speed when none is given."""
    device = make_purifier(standby=True)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_TURN_ON, PURIFIER, **data)

    assert device.standby is False
    for attribute, value in expected.items():
        assert getattr(device, attribute) == value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("service", "data", "expected"),
    [
        (SERVICE_SET_PERCENTAGE, {ATTR_PERCENTAGE: 30}, {"fan_speed": 28}),
        (SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: "auto"}, {"fan_auto_mode": True}),
        (SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: "night"}, {"night_mode": True}),
        (SERVICE_TURN_ON, {ATTR_PRESET_MODE: "auto"}, {"fan_auto_mode": True}),
        (SERVICE_TURN_ON, {ATTR_PERCENTAGE: 100}, {"fan_speed": 91}),
    ],
)
async def test_aws_fan_speed_or_preset_turns_an_off_purifier_on(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    service: str,
    data: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Leave standby once, first, when a speed or preset is set on an off purifier (#443)."""
    api = FakeAwsApi()
    device = make_purifier(standby=True, api=api)
    await setup_blueair(aws=[device])

    await _call(hass, service, PURIFIER, **data)

    assert device.standby is False
    state = hass.states.get(PURIFIER)
    assert state is not None
    assert state.state == "on"
    for attribute, value in expected.items():
        assert getattr(device, attribute) == value
    standby_writes = [write for write in api.writes if write[1] == "standby"]
    assert standby_writes == [("purifier-1", "standby", False)]
    assert api.writes[0][1] == "standby"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("service", "data"),
    [
        (SERVICE_SET_PERCENTAGE, {ATTR_PERCENTAGE: 30}),
        (SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: "auto"}),
    ],
)
async def test_aws_fan_speed_or_preset_on_a_running_purifier_skips_power_on(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    service: str,
    data: dict[str, Any],
) -> None:
    """Send no standby write when the purifier is already on."""
    api = FakeAwsApi()
    await setup_blueair(aws=[make_purifier(api=api)])

    await _call(hass, service, PURIFIER, **data)

    assert all(write[1] != "standby" for write in api.writes)


@pytest.mark.asyncio
@pytest.mark.parametrize("standby", [True, None])
async def test_aws_fan_zero_percent_or_unknown_power_does_not_power_on(
    hass: HomeAssistant, setup_blueair: Callable[..., Any], standby: bool | None
) -> None:
    """Leave the power alone for a 0% speed, or while the power state is unknown."""
    api = FakeAwsApi()
    device = make_purifier(standby=standby, api=api)
    await setup_blueair(aws=[device])
    fan = entity_object(hass, PURIFIER)

    await fan.async_set_percentage(0 if standby else 30)

    assert device.standby is standby
    assert all(write[1] != "standby" for write in api.writes)


@pytest.mark.asyncio
async def test_signature_fan_uses_ap_sub_mode_presets(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Switch Signature presets through apsubmode, resetting the stored manual speed."""
    device = make_aws_device(
        uuid="sig-1", name="Study", hw="l_blue40", standby=False, fan_speed=37, ap_sub_mode=1
    )
    await setup_blueair(aws=[device])
    entity_id = "fan.study_fan"

    state = hass.states.get(entity_id)
    assert state.attributes["preset_modes"] == ["manual_fan", "auto", "night", "eco"]
    assert state.attributes[ATTR_PRESET_MODE] == "manual_fan"
    assert state.attributes[ATTR_PERCENTAGE] == 40

    await _call(hass, SERVICE_SET_PRESET_MODE, entity_id, preset_mode="eco")
    assert device.ap_sub_mode == 4
    assert device.fan_speed == 11
    assert hass.states.get(entity_id).attributes[ATTR_PERCENTAGE] is None

    await _call(hass, SERVICE_SET_PERCENTAGE, entity_id, percentage=100)
    assert device.ap_sub_mode == 1
    assert device.fan_speed == 91


@pytest.mark.asyncio
async def test_heater_cooler_fan_has_no_signature_presets(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Offer no presets on a T10i, whose apsubmode the climate entity controls (#268)."""
    # Shape of a US T10i (firmware 1.1.6): no automode, nightmode or fanspeed.
    device = make_aws_device(
        uuid="t10i-1",
        name="Bedroom",
        hw="t10i",
        standby=False,
        ap_sub_mode=1,
        main_mode=0,
        heat_sub_mode=1,
        heat_temp=220,
        cool_sub_mode=1,
        temperature=20,
    )
    await setup_blueair(aws=[device])

    state = hass.states.get("fan.bedroom_fan")
    assert state is not None
    assert state.attributes.get("preset_modes") is None
    assert entity_object(hass, "fan.bedroom_fan")._presets is _CLASSIC_PRESETS


@pytest.mark.asyncio
async def test_signature_fan_with_main_mode_keeps_presets(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Keep the Signature presets on a blue40 whose firmware declares mainmode (#491)."""
    # Shape of a US Signature (l_blue40, firmware 1.1.0) from the #491
    # diagnostics: mainmode=0 but no automode, nightmode, temperature or
    # heating/cooling fields.
    device = make_aws_device(
        uuid="blue40-1",
        name="Bedroom",
        hw="l_blue40",
        type_name="blue40",
        standby=False,
        fan_speed=11,
        ap_sub_mode=2,
        main_mode=0,
    )
    await setup_blueair(aws=[device])

    state = hass.states.get("fan.bedroom_fan")
    assert state is not None
    assert state.attributes["preset_modes"] == ["manual_fan", "auto", "night", "eco"]
    assert state.attributes["preset_mode"] == "auto"
    assert entity_object(hass, "fan.bedroom_fan")._presets is _SIGNATURE_PRESETS


@pytest.mark.asyncio
async def test_two_in_one_pro_fan_keeps_presets(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Keep the apsubmode presets on a 2-in-1 Pro, which reports a temperature (#493)."""
    # Shape of a US 2-in-1 Pro (cmb2in1_ii_n, firmware 1.1.2) from the #493
    # debug log: mainmode, apsubmode and a temperature sensor, but no
    # automode, nightmode, mode, hummode or heating/cooling fields.
    device = make_aws_device(
        uuid="two-in-one-pro-1",
        name="Bedroom",
        hw="cmb2in1_ii_n",
        type_name="cmb2in120",
        standby=False,
        fan_speed=11,
        ap_sub_mode=1,
        main_mode=0,
        auto_regulated_humidity=40,
        temperature=19,
        humidity=56,
    )
    await setup_blueair(aws=[device])
    entity_id = "fan.bedroom_fan"

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["preset_modes"] == ["manual_fan", "auto", "night", "eco"]
    assert state.attributes["preset_mode"] == "manual_fan"

    await _call(hass, SERVICE_SET_PRESET_MODE, entity_id, preset_mode="night")
    assert device.ap_sub_mode == 3
    assert hass.states.get(entity_id).attributes["preset_mode"] == "night"


TWO_IN_ONE_PRO_FAN = "fan.unit_fan"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "preset", "percentage"),
    [
        ({"main_mode": 5, "hum_sub_mode": 2, "fan_speed": 64, "ap_sub_mode": 1}, "auto", None),
        (
            {"main_mode": 5, "hum_sub_mode": 1, "fan_speed": 37, "ap_sub_mode": 2},
            "manual_fan",
            40,
        ),
        ({"main_mode": 5, "hum_sub_mode": 3, "fan_speed": 64, "ap_sub_mode": 1}, "night", None),
    ],
)
async def test_two_in_one_pro_fan_reads_humidify_mode_and_speed(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    overrides: dict[str, Any],
    preset: str,
    percentage: int | None,
) -> None:
    """Read humidify Auto/Manual from humsubmode and speed from fanspeed."""
    await setup_blueair(aws=[make_two_in_one_pro(**overrides)])

    state = hass.states.get(TWO_IN_ONE_PRO_FAN)

    assert state is not None
    assert state.attributes[ATTR_PRESET_MODE] == preset
    assert state.attributes[ATTR_PERCENTAGE] == percentage


@pytest.mark.asyncio
async def test_two_in_one_pro_fan_humidify_auto_writes_humsubmode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Write humidify Auto through humsubmode, not the purify apsubmode."""
    device = make_two_in_one_pro(main_mode=5, hum_sub_mode=1, ap_sub_mode=1, fan_speed=37)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_PRESET_MODE, TWO_IN_ONE_PRO_FAN, preset_mode="auto")

    assert device.hum_sub_mode == 2
    assert device.ap_sub_mode == 1
    assert [write[1] for write in device.api.writes] == ["humsubmode"]


@pytest.mark.asyncio
async def test_two_in_one_pro_fan_humidify_speed_writes_manual_and_fanspeed(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave humidify Auto and write the requested speed on the humidify fan."""
    device = make_two_in_one_pro(main_mode=5, hum_sub_mode=2, ap_sub_mode=2, fan_speed=64)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_PERCENTAGE, TWO_IN_ONE_PRO_FAN, percentage=40)

    assert device.hum_sub_mode == 1
    assert device.fan_speed == 37
    assert device.ap_sub_mode == 2
    assert [write[1] for write in device.api.writes] == ["humsubmode", "fanspeed"]


@pytest.mark.asyncio
async def test_two_in_one_pro_fan_off_still_uses_standby(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Turn the whole 2-in-1 Pro off from the fan entity while humidifying."""
    device = make_two_in_one_pro(main_mode=5, hum_sub_mode=2)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_TURN_OFF, TWO_IN_ONE_PRO_FAN)

    assert device.standby is True
    assert device.main_mode == 5


@pytest.mark.asyncio
async def test_two_in_one_pro_fan_humidify_night_and_manual_write_humsubmode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Write humidify Night and Manual through humsubmode."""
    device = make_two_in_one_pro(main_mode=5, hum_sub_mode=2, ap_sub_mode=2)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_PRESET_MODE, TWO_IN_ONE_PRO_FAN, preset_mode="night")
    assert device.hum_sub_mode == 3
    assert device.ap_sub_mode == 2

    await _call(hass, SERVICE_SET_PRESET_MODE, TWO_IN_ONE_PRO_FAN, preset_mode="manual_fan")
    assert device.hum_sub_mode == 1
    assert device.ap_sub_mode == 2


@pytest.mark.asyncio
async def test_two_in_one_pro_fan_humidify_turn_on_leaves_night(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave humidify Night on a plain turn_on of an already-running fan."""
    device = make_two_in_one_pro(main_mode=5, hum_sub_mode=3, ap_sub_mode=3)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_TURN_ON, TWO_IN_ONE_PRO_FAN)

    assert device.hum_sub_mode == 1
    assert device.ap_sub_mode == 3
    assert [write[1] for write in device.api.writes] == ["humsubmode"]


@pytest.mark.asyncio
async def test_two_in_one_pro_fan_hides_eco_while_humidifying(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave Eco out of the fan presets while humidifying, and keep it in purify-only."""
    humidifying = make_two_in_one_pro(main_mode=5, hum_sub_mode=2)
    await setup_blueair(aws=[humidifying])

    humidify_state = hass.states.get(TWO_IN_ONE_PRO_FAN)
    assert humidify_state is not None
    assert humidify_state.attributes["preset_modes"] == ["manual_fan", "auto", "night"]

    purifying = make_two_in_one_pro(
        uuid="two-in-one-pro-2",
        name="Purify",
        main_mode=0,
        hum_sub_mode=1,
        ap_sub_mode=1,
    )
    await setup_blueair(aws=[purifying])

    purify_state = hass.states.get("fan.purify_fan")
    assert purify_state is not None
    assert purify_state.attributes["preset_modes"] == ["manual_fan", "auto", "night", "eco"]


@pytest.mark.asyncio
async def test_two_in_one_pro_fan_purify_still_writes_apsubmode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Keep purify-only 2-in-1 Pro fan presets on apsubmode."""
    device = make_two_in_one_pro(main_mode=0, hum_sub_mode=1, ap_sub_mode=1, fan_speed=37)
    await setup_blueair(aws=[device])

    state = hass.states.get(TWO_IN_ONE_PRO_FAN)
    assert state is not None
    assert state.attributes[ATTR_PRESET_MODE] == "manual_fan"

    await _call(hass, SERVICE_SET_PRESET_MODE, TWO_IN_ONE_PRO_FAN, preset_mode="auto")

    assert device.ap_sub_mode == 2
    assert device.hum_sub_mode == 1
    assert "apsubmode" in [write[1] for write in device.api.writes]
    assert "humsubmode" not in [write[1] for write in device.api.writes]


@pytest.mark.asyncio
async def test_combo_fan_uses_combo_mode_presets(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Switch 2-in-1 presets through the combo mode, entering manual before a speed write."""
    device = make_combo()
    await setup_blueair(aws=[device])
    entity_id = "fan.living_room_fan"

    state = hass.states.get(entity_id)
    assert state.attributes[ATTR_PRESET_MODE] == "auto"
    assert state.attributes[ATTR_PERCENTAGE] is None

    await _call(hass, SERVICE_SET_PRESET_MODE, entity_id, preset_mode="night")
    assert device.combo_mode == 3

    await _call(hass, SERVICE_SET_PERCENTAGE, entity_id, percentage=40)
    assert device.combo_mode == 1
    # 40% rounds up to 37, the second gear, which the fan reports back as 40%.
    assert device.fan_speed == 37


@pytest.mark.asyncio
async def test_aws_fan_command_failure_raises_a_translated_error(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Raise HomeAssistantError, not a raw aiohttp error, when a command cannot be sent."""
    device = make_purifier()
    await setup_blueair(aws=[device])
    device.api.error = ClientConnectionError("offline")

    with pytest.raises(HomeAssistantError) as raised:
        await _call(hass, SERVICE_SET_PERCENTAGE, PURIFIER, percentage=50)

    assert raised.value.translation_key == "command_failed"
    assert raised.value.translation_placeholders["device"] == "Bedroom"


@pytest.mark.asyncio
async def test_legacy_fan_maps_percentages_to_three_speeds(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Map percentages onto the legacy 1-3 speeds; only turning off writes speed 0."""
    device = make_legacy_device()
    await setup_blueair(legacy=[device])
    entity_id = "fan.hallway_fan"

    state = hass.states.get(entity_id)
    assert state.attributes[ATTR_PERCENTAGE] == 66
    # The legacy API cannot set night mode, so Night is not offered.
    assert state.attributes["preset_modes"] == ["auto"]

    for percentage, speed in [(100, "3"), (60, "2"), (30, "1"), (10, "1")]:
        await _call(hass, SERVICE_SET_PERCENTAGE, entity_id, percentage=percentage)
        assert device.api.writes[-1] == ("fan_speed", speed)

    await _call(hass, SERVICE_TURN_OFF, entity_id)
    assert device.api.writes[-1] == ("fan_speed", "0")

    await _call(hass, SERVICE_SET_PRESET_MODE, entity_id, preset_mode="auto")
    assert device.api.writes[-1] == ("fan_auto_mode", True)


@pytest.mark.asyncio
async def test_legacy_fan_turn_on_variants(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Turn a legacy fan on at speed 1, to a speed, to auto, or leave a running fan alone."""
    device = make_legacy_device()
    device.api.attributes["fan_speed"] = "0"
    device.api.attributes["mode"] = "auto"
    await setup_blueair(legacy=[device])
    entity_id = "fan.hallway_fan"
    assert hass.states.get(entity_id).attributes[ATTR_PRESET_MODE] == "auto"

    await _call(hass, SERVICE_TURN_ON, entity_id)
    assert device.api.writes[-1] == ("fan_speed", "1")

    # A manual speed turns auto mode off first.
    await _call(hass, SERVICE_TURN_ON, entity_id, percentage=100)
    assert device.api.writes[-2:] == [("fan_auto_mode", False), ("fan_speed", "3")]

    await _call(hass, SERVICE_TURN_ON, entity_id, preset_mode="auto")
    assert device.api.writes[-1] == ("fan_auto_mode", True)

    writes = len(device.api.writes)
    await _call(hass, SERVICE_TURN_ON, entity_id)
    assert len(device.api.writes) == writes


@pytest.mark.asyncio
async def test_legacy_fan_without_auto_mode_has_no_presets(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Offer no presets, and no preset feature, on legacy models without auto mode."""
    await setup_blueair(legacy=[make_legacy_device(compatibility="classic_205")])

    state = hass.states.get("fan.hallway_fan")

    assert state.attributes.get("preset_modes") in (None, [])
    assert not state.attributes["supported_features"] & 8


@pytest.mark.asyncio
@pytest.mark.parametrize("ap_sub_mode", [None, "x"])
async def test_signature_fan_treats_unknown_ap_sub_mode_as_manual(
    hass: HomeAssistant, setup_blueair: Callable[..., Any], ap_sub_mode: Any
) -> None:
    """Show the speed, and switch to manual before a speed write, when apsubmode is unreadable."""
    device = make_aws_device(
        uuid="sig-1", name="Study", hw="l_blue40", standby=False, fan_speed=37, ap_sub_mode=1
    )
    await setup_blueair(aws=[device])
    entity = entity_object(hass, "fan.study_fan")
    device.ap_sub_mode = ap_sub_mode

    assert entity.preset_mode is None
    assert entity.percentage == 40
    device.fan_speed = None
    assert entity.percentage is None

    await entity.async_set_percentage(100)
    assert device.ap_sub_mode == 1

    writes = len(device.api.writes)
    await entity.async_set_preset_mode("turbo")
    assert len(device.api.writes) == writes


@pytest.mark.asyncio
@pytest.mark.parametrize("combo_mode", [None, "x"])
async def test_combo_fan_treats_unknown_combo_mode_as_manual(
    hass: HomeAssistant, setup_blueair: Callable[..., Any], combo_mode: Any
) -> None:
    """Show the speed, and switch to manual before a speed write, when the combo mode is unreadable."""
    device = make_combo()
    await setup_blueair(aws=[device])
    entity = entity_object(hass, "fan.living_room_fan")
    device.combo_mode = combo_mode

    assert entity.preset_mode is None
    assert entity.percentage == 40
    device.fan_speed = None
    assert entity.percentage is None

    await entity.async_set_percentage(100)
    assert device.combo_mode == 1

    writes = len(device.api.writes)
    await entity.async_set_preset_mode("turbo")
    assert len(device.api.writes) == writes


@pytest.mark.asyncio
async def test_aws_fan_turns_on_into_night_mode(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave standby and switch straight into the night preset."""
    device = make_purifier(standby=True)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_TURN_ON, PURIFIER, preset_mode="night")

    assert device.standby is False
    assert device.night_mode is True
    assert hass.states.get(PURIFIER).attributes[ATTR_PERCENTAGE] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("standby", "night_mode", "fan_auto_mode", "data", "expected_night", "expected_auto"),
    [
        # HomeKit Night-off is a plain turn_on on a running fan (#508).
        (False, True, False, {}, False, False),
        # Turning on from standby with no preset still resumes Night (#390).
        (True, True, False, {}, True, False),
        # A running fan in Auto stays in Auto.
        (False, False, True, {}, False, True),
        # An explicit night preset still enters Night.
        (False, False, False, {ATTR_PRESET_MODE: "night"}, True, False),
    ],
)
async def test_aws_fan_plain_turn_on_leaves_night_only_when_already_running(
    hass: HomeAssistant,
    setup_blueair: Callable[..., Any],
    standby: bool,
    night_mode: bool,
    fan_auto_mode: bool,
    data: dict[str, Any],
    expected_night: bool,
    expected_auto: bool,
) -> None:
    """Leave Night on a running fan's plain turn_on, and keep the other turn_on paths."""
    device = make_purifier(standby=standby, night_mode=night_mode, fan_auto_mode=fan_auto_mode)
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_TURN_ON, PURIFIER, **data)

    assert device.standby is False
    assert device.night_mode is expected_night
    assert device.fan_auto_mode is expected_auto
    state = hass.states.get(PURIFIER)
    assert state is not None
    assert state.state == "on"
    if expected_night:
        assert state.attributes[ATTR_PRESET_MODE] == "night"
    elif expected_auto:
        assert state.attributes[ATTR_PRESET_MODE] == "auto"
    else:
        assert state.attributes[ATTR_PRESET_MODE] is None


@pytest.mark.asyncio
async def test_aws_fan_before_the_device_reports_power_and_speed(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Report an unknown state and no percentage until the device reports them."""
    await setup_blueair(aws=[make_purifier(standby=None, fan_speed=None)])

    fan = entity_object(hass, PURIFIER)

    assert fan.is_on is None
    assert fan.percentage is None


@pytest.mark.asyncio
async def test_legacy_fan_without_a_reported_speed_has_no_percentage(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Leave the legacy fan's percentage empty when it reports no speed."""
    device = make_legacy_device()
    await setup_blueair(legacy=[device])
    device.fan_speed = None

    assert entity_object(hass, "fan.hallway_fan").percentage is None


@pytest.mark.parametrize(
    ("speed_count", "percentage", "speed"),
    [
        (3, 0, 0),
        (3, 1, 1),
        (3, 10, 1),
        (3, 33, 1),
        (3, 34, 2),
        (3, 66, 2),
        (3, 67, 3),
        (3, 100, 3),
        (91, 1, 1),
        (91, 40, 37),
        (91, 100, 91),
    ],
)
def test_percentages_round_up_to_a_running_speed(
    speed_count: int, percentage: int, speed: int
) -> None:
    """Never turn a fan off for a non-zero percentage, and round-trip reported speeds."""
    coordinator = SimpleNamespace(speed_count=speed_count, fan_speed=speed)

    assert _percentage_speed(coordinator, percentage) == speed
    if percentage:
        # Reading a speed back and setting it again keeps the same speed.
        assert _percentage_speed(coordinator, _speed_percentage(coordinator)) == speed


def _family_coordinator(**attributes: Any) -> SimpleNamespace:
    """Return a stand-in coordinator for the preset families.

    Every preset field defaults to NotImplemented, and every setter is an
    AsyncMock so tests can check what was written.

    Args:
        attributes: Preset field values the device reports.

    Returns:
        SimpleNamespace: The coordinator.
    """
    fields = {
        "ap_sub_mode": NotImplemented,
        "combo_mode": NotImplemented,
        "fan_auto_mode": NotImplemented,
        "night_mode": NotImplemented,
        "main_mode": NotImplemented,
        "temperature": NotImplemented,
        "heat_sub_mode": NotImplemented,
        "heat_temp": NotImplemented,
        "cool_sub_mode": NotImplemented,
        **attributes,
    }
    setters = {
        name: AsyncMock()
        for name in (
            "set_ap_sub_mode",
            "set_combo_mode",
            "set_fan_auto_mode",
            "set_night_mode",
            "set_fan_speed",
        )
    }
    coordinator = SimpleNamespace(**fields, **setters)
    # Use the real check, so the family tests cover what the fan relies on.
    coordinator.is_heater_cooler = lambda: BlueairUpdateCoordinator.is_heater_cooler(
        cast("BlueairUpdateCoordinator", coordinator)
    )
    return coordinator


@pytest.mark.parametrize(
    ("attributes", "family"),
    [
        ({"ap_sub_mode": 0}, _SIGNATURE_PRESETS),
        # A device with automode as well uses the classic fields, not apsubmode.
        ({"ap_sub_mode": 0, "fan_auto_mode": False}, _CLASSIC_PRESETS),
        # A T10i heater/cooler has apsubmode in its own climate namespace.
        ({"ap_sub_mode": 1, "main_mode": 0, "heat_sub_mode": 1}, _CLASSIC_PRESETS),
        ({"ap_sub_mode": 1, "main_mode": 0, "cool_sub_mode": 1}, _CLASSIC_PRESETS),
        ({"ap_sub_mode": 1, "main_mode": 0, "heat_temp": 220}, _CLASSIC_PRESETS),
        # Newer Signature firmware declares mainmode too, with no climate fields (#491).
        ({"ap_sub_mode": 2, "main_mode": 0}, _SIGNATURE_PRESETS),
        # The 2-in-1 Pro has mainmode and a room temperature sensor (#493).
        ({"ap_sub_mode": 1, "main_mode": 2, "temperature": 19}, _SIGNATURE_PRESETS),
        ({"combo_mode": 1}, _COMBO_PRESETS),
        ({"fan_auto_mode": False, "night_mode": False}, _CLASSIC_PRESETS),
        ({}, _CLASSIC_PRESETS),
    ],
)
def test_preset_family_follows_the_device_fields(
    attributes: dict[str, Any], family: object
) -> None:
    """Pick the preset family from the shadow fields the device declares."""
    assert _preset_family(_family_coordinator(**attributes)) is family


@pytest.mark.parametrize(
    ("attributes", "preset_modes"),
    [
        ({"fan_auto_mode": False, "night_mode": False}, ["auto", "night"]),
        ({"fan_auto_mode": False}, ["auto"]),
        ({"night_mode": False}, ["night"]),
        ({}, []),
    ],
)
def test_classic_presets_offer_the_fields_the_device_has(
    attributes: dict[str, Any], preset_modes: list[str]
) -> None:
    """Offer Auto and Night only for the fields the device declares."""
    assert _CLASSIC_PRESETS.preset_modes(_family_coordinator(**attributes)) == preset_modes


@pytest.mark.parametrize("family", [_SIGNATURE_PRESETS, _COMBO_PRESETS])
@pytest.mark.parametrize("value", [None, "x", NotImplemented])
def test_mode_field_presets_treat_unreadable_values_as_manual(family: Any, value: object) -> None:
    """Show the speed, and no preset, while the mode field can't be read."""
    coordinator = _family_coordinator(ap_sub_mode=value, combo_mode=value)

    assert family.preset_mode(coordinator) is None
    assert family.shows_speed(coordinator)


@pytest.mark.asyncio
@pytest.mark.parametrize("family", [_SIGNATURE_PRESETS, _COMBO_PRESETS, _CLASSIC_PRESETS])
async def test_unknown_presets_write_nothing(family: Any) -> None:
    """Ignore a preset label the family doesn't know."""
    coordinator = _family_coordinator()

    await family.set_preset_mode(coordinator, "turbo")

    for name in vars(coordinator):
        if name.startswith("set_"):
            getattr(coordinator, name).assert_not_awaited()


@pytest.mark.asyncio
async def test_signature_fan_writes_match_upstream_main(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Keep Signature fan speed, preset, and off writes the same as dahlb main."""
    device = make_aws_device(
        uuid="sig-1", name="Study", hw="l_blue40", standby=False, fan_speed=37, ap_sub_mode=1
    )
    await setup_blueair(aws=[device])
    entity_id = "fan.study_fan"

    await _call(hass, SERVICE_SET_PERCENTAGE, entity_id, percentage=100)
    assert device.api.writes == [("sig-1", "fanspeed", 91)]

    device.api.writes.clear()
    await _call(hass, SERVICE_SET_PRESET_MODE, entity_id, preset_mode="auto")
    assert device.api.writes == [("sig-1", "apsubmode", 2), ("sig-1", "fanspeed", 11)]

    device.api.writes.clear()
    await _call(hass, SERVICE_SET_PRESET_MODE, entity_id, preset_mode="eco")
    assert device.api.writes == [("sig-1", "apsubmode", 4), ("sig-1", "fanspeed", 11)]

    device.api.writes.clear()
    await _call(hass, SERVICE_TURN_OFF, entity_id)
    assert device.api.writes == [("sig-1", "standby", True)]


@pytest.mark.asyncio
async def test_combo_fan_writes_match_upstream_main(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Keep DH3i combo fan speed, preset, and off writes the same as dahlb main."""
    device = make_combo(combo_mode=1, fan_speed=37)
    await setup_blueair(aws=[device])
    entity_id = "fan.living_room_fan"

    await _call(hass, SERVICE_SET_PERCENTAGE, entity_id, percentage=100)
    assert device.api.writes == [("combo-1", "fanspeed", 91)]

    device.api.writes.clear()
    await _call(hass, SERVICE_SET_PRESET_MODE, entity_id, preset_mode="night")
    assert device.api.writes == [("combo-1", "mode", 3)]

    device.api.writes.clear()
    await _call(hass, SERVICE_TURN_OFF, entity_id)
    assert device.api.writes == [("combo-1", "standby", True)]


@pytest.mark.asyncio
async def test_classic_fan_writes_match_upstream_main(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Keep classic AWS purifier fan speed, preset, and off writes the same as dahlb main."""
    device = make_purifier()
    await setup_blueair(aws=[device])

    await _call(hass, SERVICE_SET_PERCENTAGE, PURIFIER, percentage=100)
    assert device.api.writes == [("purifier-1", "fanspeed", 91)]

    device.api.writes.clear()
    await _call(hass, SERVICE_SET_PRESET_MODE, PURIFIER, preset_mode="auto")
    assert device.api.writes == [("purifier-1", "automode", True)]

    device.api.writes.clear()
    await _call(hass, SERVICE_SET_PRESET_MODE, PURIFIER, preset_mode="night")
    assert device.api.writes == [("purifier-1", "nightmode", True)]

    device.api.writes.clear()
    await _call(hass, SERVICE_TURN_OFF, PURIFIER)
    assert device.api.writes == [("purifier-1", "standby", True)]


@pytest.mark.asyncio
async def test_legacy_fan_writes_match_upstream_main(
    hass: HomeAssistant, setup_blueair: Callable[..., Any]
) -> None:
    """Keep legacy purifier fan speed, preset, and off writes the same as dahlb main."""
    device = make_legacy_device()
    await setup_blueair(legacy=[device])
    entity_id = "fan.hallway_fan"

    await _call(hass, SERVICE_SET_PERCENTAGE, entity_id, percentage=100)
    assert device.api.writes == [("fan_speed", "3")]

    device.api.writes.clear()
    await _call(hass, SERVICE_SET_PRESET_MODE, entity_id, preset_mode="auto")
    assert device.api.writes == [("fan_auto_mode", True)]

    device.api.writes.clear()
    await _call(hass, SERVICE_TURN_OFF, entity_id)
    assert device.api.writes == [("fan_speed", "0")]
