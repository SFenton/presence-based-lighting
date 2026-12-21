"""Tests for separate trigger vs clearing sensors."""
import asyncio
from unittest.mock import MagicMock

import pytest
from custom_components.presence_based_lighting import _autofill_aod_clearing_sensors
from custom_components.presence_based_lighting import (
    _get_exact_room_aod_clearing_sensor,
)
from custom_components.presence_based_lighting import ActuationStatus
from custom_components.presence_based_lighting import async_setup
from custom_components.presence_based_lighting import EntityAutomationState
from custom_components.presence_based_lighting import IntentReason
from custom_components.presence_based_lighting import PresenceBasedLightingCoordinator
from custom_components.presence_based_lighting.const import (
    ACTIVATION_CATCHUP_ANY_TRIGGER,
)
from custom_components.presence_based_lighting.const import (
    ACTIVATION_CATCHUP_CLEARING_AUTHORITY,
)
from custom_components.presence_based_lighting.const import ACTIVATION_CATCHUP_NONE
from custom_components.presence_based_lighting.const import CONF_ACTIVATION_CATCHUP_MODE
from custom_components.presence_based_lighting.const import CONF_ACTIVATION_CONDITIONS
from custom_components.presence_based_lighting.const import CONF_CLEARING_SENSORS
from custom_components.presence_based_lighting.const import (
    CONF_CLEARING_SENSORS_AUTO_DISCOVERED,
)
from custom_components.presence_based_lighting.const import CONF_CONTROLLED_ENTITIES
from custom_components.presence_based_lighting.const import (
    CONF_DISABLE_ON_EXTERNAL_CONTROL,
)
from custom_components.presence_based_lighting.const import CONF_OFF_DELAY
from custom_components.presence_based_lighting.const import (
    CONF_PRESENCE_CLEARED_SERVICE,
)
from custom_components.presence_based_lighting.const import (
    CONF_PRESENCE_DETECTED_SERVICE,
)
from custom_components.presence_based_lighting.const import (
    CONF_PRESENCE_LOCK_RESPECTS_MANUAL_OVERRIDE,
)
from custom_components.presence_based_lighting.const import CONF_PRESENCE_SENSORS
from custom_components.presence_based_lighting.const import (
    CONF_REQUIRE_OCCUPANCY_FOR_DETECTED,
)
from custom_components.presence_based_lighting.const import (
    CONF_REQUIRE_VACANCY_FOR_CLEARED,
)
from custom_components.presence_based_lighting.const import DOMAIN
from homeassistant.const import STATE_OFF
from homeassistant.const import STATE_ON
from tests.conftest import assert_service_called
from tests.conftest import assert_service_not_called
from tests.conftest import setup_entity_states

_OFFICE = "light.office"
_PIR = "binary_sensor.office_pir"
_OCCUPANCY = "binary_sensor.office_occupancy"
_HOLD = "binary_sensor.office_hold"
_GATE = "binary_sensor.office_gate"


def _entity_event(
    mock_hass, entity_id, old_state, new_state, old_attrs=None, new_attrs=None
):
    mock_hass.states.set(entity_id, new_state, attributes=new_attrs or {})
    return type(
        "Event",
        (),
        {
            "data": {
                "entity_id": entity_id,
                "old_state": type(
                    "State",
                    (),
                    {
                        "state": old_state,
                        "attributes": old_attrs or {},
                        "context": type("Ctx", (), {"id": "old", "parent_id": None})(),
                    },
                )(),
                "new_state": type(
                    "State",
                    (),
                    {
                        "state": new_state,
                        "attributes": new_attrs or {},
                        "context": type("Ctx", (), {"id": "ctx", "parent_id": None})(),
                    },
                )(),
            }
        },
    )()


@pytest.fixture
def office_coordinator(mock_hass, mock_config_entry_separate_clearing):
    """Build generic office scenarios and always stop outstanding timers."""
    coordinators = []

    def build(
        *,
        light=STATE_OFF,
        pir=STATE_OFF,
        clearing=STATE_OFF,
        mode=None,
        gate=STATE_ON,
        hold_only=False,
        no_separate_clearing=False,
        presence_lock=False,
    ):
        entry = mock_config_entry_separate_clearing
        entry.data[CONF_OFF_DELAY] = 30
        if mode is not None:
            entry.data[CONF_ACTIVATION_CONDITIONS] = [_GATE]
            entry.data[CONF_ACTIVATION_CATCHUP_MODE] = mode
            mock_hass.states.set(_GATE, gate)
        if hold_only:
            entry.data[CONF_CLEARING_SENSORS] = [_HOLD]
        elif no_separate_clearing:
            entry.data[CONF_CLEARING_SENSORS] = []
        if presence_lock:
            entry.data[CONF_CONTROLLED_ENTITIES][0].update(
                {
                    CONF_DISABLE_ON_EXTERNAL_CONTROL: False,
                    CONF_REQUIRE_OCCUPANCY_FOR_DETECTED: True,
                    CONF_REQUIRE_VACANCY_FOR_CLEARED: True,
                    CONF_PRESENCE_LOCK_RESPECTS_MANUAL_OVERRIDE: False,
                }
            )
        mock_hass.states.set(_OFFICE, light)
        mock_hass.states.set(_PIR, pir)
        mock_hass.states.set(_HOLD if hold_only else _OCCUPANCY, clearing)
        coordinator = PresenceBasedLightingCoordinator(mock_hass, entry)
        coordinators.append(coordinator)
        return coordinator

    yield build
    for coordinator in coordinators:
        coordinator.async_stop()


class TestSeparateClearingSensors:
    """Test separate trigger and clearing sensors."""

    @pytest.mark.asyncio
    async def test_pir_triggers_but_occupancy_clears(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        """PIR turning on should trigger detected, but only occupancy turning off should clear."""
        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_ON)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_separate_clearing
        )
        await coordinator.async_start()

        # PIR triggers detected action
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.office")

        # PIR going off should NOT start cleared timer because occupancy is still on
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_ON, STATE_OFF)
        )
        # No service calls since occupancy still on
        assert mock_hass.services.calls == []

        # Now occupancy goes off, should start cleared timer
        mock_hass.states.set("light.office", STATE_ON)
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass, "binary_sensor.office_occupancy", STATE_ON, STATE_OFF
            )
        )
        # Timer started, after delay it would call turn_off (tested separately)

    @pytest.mark.asyncio
    async def test_occupancy_on_does_not_trigger_if_not_in_presence_sensors(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        """Occupancy sensor turning on should NOT trigger detected since it's only a clearing sensor."""
        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_separate_clearing
        )
        await coordinator.async_start()

        # Occupancy turning on should NOT trigger detected (it's only in clearing_sensors)
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass, "binary_sensor.office_occupancy", STATE_OFF, STATE_ON
            )
        )
        assert mock_hass.services.calls == []

    @pytest.mark.asyncio
    async def test_fallback_to_presence_sensors_when_no_clearing_sensors(
        self, mock_hass, mock_config_entry
    ):
        """When no clearing sensors configured, presence sensors are used for both."""
        setup_entity_states(mock_hass, lights_state=STATE_ON, occupancy_state=STATE_ON)

        coordinator = PresenceBasedLightingCoordinator(mock_hass, mock_config_entry)
        await coordinator.async_start()

        # Motion going off should start cleared timer (using presence sensors as fallback)
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass, "binary_sensor.living_room_motion", STATE_ON, STATE_OFF
            )
        )
        # Timer started - the cleared action happens after delay

    @pytest.mark.asyncio
    async def test_pir_cancels_timer_even_if_only_in_trigger_sensors(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        """PIR going on should cancel timers even if occupancy was the one that started them."""
        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_separate_clearing
        )
        await coordinator.async_start()

        # Occupancy going off starts timer
        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass, "binary_sensor.office_occupancy", STATE_ON, STATE_OFF
            )
        )

        # PIR going on should cancel the timer and trigger detected
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        # Detected action called
        assert_service_called(mock_hass, "light", "turn_on", "light.office")

    @pytest.mark.asyncio
    async def test_aod_clearing_sensor_blocks_raw_clearing_flap(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        """Raw trigger flaps off must not clear while the AOD clearing sensor is still on."""
        aod_clearing = "sensor.office_occupancy_status_last_changed"
        mock_config_entry_separate_clearing.data[CONF_OFF_DELAY] = 0
        mock_config_entry_separate_clearing.data[CONF_PRESENCE_SENSORS] = [
            "binary_sensor.office_pir",
            "binary_sensor.office_occupancy",
        ]
        mock_config_entry_separate_clearing.data[CONF_CLEARING_SENSORS] = [aod_clearing]

        mock_hass.states.set("light.office", STATE_ON)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)
        mock_hass.states.set(
            aod_clearing,
            "2026-06-16T06:08:28+00:00",
            attributes={"previous_valid_state": STATE_ON},
        )

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_separate_clearing
        )
        await coordinator.async_start()
        entity_state = coordinator._entity_states["light.office"]
        if entity_state["off_timer"]:
            entity_state["off_timer"].cancel()
            entity_state["off_timer"] = None
        coordinator._set_entity_state(
            "light.office",
            entity_state,
            EntityAutomationState.OCCUPIED,
            "test occupied",
        )

        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass, "binary_sensor.office_occupancy", STATE_ON, STATE_OFF
            )
        )
        await asyncio.sleep(0.08)

        turn_off_calls = [
            call
            for call in mock_hass.services.calls
            if call["service"] == "turn_off"
            and call["service_data"]["entity_id"] == "light.office"
        ]
        assert turn_off_calls == []
        assert (
            coordinator._entity_states["light.office"]["state"]
            == EntityAutomationState.OCCUPIED
        )

    @pytest.mark.asyncio
    async def test_aod_clearing_sensor_occupied_cancels_pending_clear(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        """Stable occupancy turning on cancels a pending clear."""
        aod_clearing = "sensor.office_occupancy_status_last_changed"
        mock_config_entry_separate_clearing.data[CONF_OFF_DELAY] = 10
        mock_config_entry_separate_clearing.data[CONF_CLEARING_SENSORS] = [aod_clearing]

        mock_hass.states.set("light.office", STATE_ON)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)
        mock_hass.states.set(
            aod_clearing,
            "2026-06-16T06:00:06+00:00",
            attributes={"previous_valid_state": STATE_OFF},
        )

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_separate_clearing
        )
        await coordinator.async_start()
        entity_state = coordinator._entity_states["light.office"]
        if entity_state["off_timer"]:
            entity_state["off_timer"].cancel()
            entity_state["off_timer"] = None
        coordinator._set_entity_state(
            "light.office",
            entity_state,
            EntityAutomationState.OCCUPIED,
            "test occupied",
        )

        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass,
                aod_clearing,
                "2026-06-16T06:08:28+00:00",
                "2026-06-16T06:00:06+00:00",
                old_attrs={"previous_valid_state": STATE_ON},
                new_attrs={"previous_valid_state": STATE_OFF},
            )
        )
        assert (
            coordinator._entity_states["light.office"]["state"]
            == EntityAutomationState.CLEARING
        )

        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass,
                aod_clearing,
                "2026-06-16T06:00:06+00:00",
                "2026-06-16T06:08:28+00:00",
                old_attrs={"previous_valid_state": STATE_OFF},
                new_attrs={"previous_valid_state": STATE_ON},
            )
        )
        await asyncio.sleep(0.08)

        turn_off_calls = [
            call
            for call in mock_hass.services.calls
            if call["service"] == "turn_off"
            and call["service_data"]["entity_id"] == "light.office"
        ]
        assert turn_off_calls == []
        assert (
            coordinator._entity_states["light.office"]["state"]
            == EntityAutomationState.OCCUPIED
        )


class TestAodClearingAutoFill:
    """Test exact room-level AOD clearing auto-discovery."""

    def test_prefers_exact_room_rlc_occupancy_status(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        mock_config_entry_separate_clearing.data[CONF_CLEARING_SENSORS] = []
        mock_config_entry_separate_clearing.data[
            CONF_CLEARING_SENSORS_AUTO_DISCOVERED
        ] = False
        mock_hass.states.set(
            "sensor.office_office_occupancy_status_last_changed",
            "2026-06-16T06:08:28+00:00",
            attributes={"previous_valid_state": STATE_ON},
        )
        mock_hass.states.set("binary_sensor.office_office_occupancy_status", STATE_ON)

        assert _autofill_aod_clearing_sensors(
            mock_hass,
            mock_config_entry_separate_clearing,
        )
        assert mock_config_entry_separate_clearing.data[CONF_CLEARING_SENSORS] == [
            "sensor.office_office_occupancy_status_last_changed"
        ]
        assert mock_config_entry_separate_clearing.data[
            CONF_CLEARING_SENSORS_AUTO_DISCOVERED
        ]

    def test_uses_non_repeated_exact_room_binary_when_needed(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        mock_config_entry_separate_clearing.data["room_name"] = "Upper Deck"
        mock_hass.states.set("binary_sensor.upper_deck_occupancy_status", STATE_OFF)

        assert (
            _get_exact_room_aod_clearing_sensor(
                mock_hass,
                "Upper Deck",
            )
            == "binary_sensor.upper_deck_occupancy_status"
        )

    def test_does_not_use_parent_room_for_scoped_room(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        mock_config_entry_separate_clearing.data["room_name"] = "Master Bedroom Closet"
        mock_config_entry_separate_clearing.data[CONF_CLEARING_SENSORS] = []
        mock_config_entry_separate_clearing.data[
            CONF_CLEARING_SENSORS_AUTO_DISCOVERED
        ] = False
        mock_hass.states.set(
            "sensor.master_bedroom_master_bedroom_occupancy_status_last_changed",
            STATE_ON,
        )

        assert not _autofill_aod_clearing_sensors(
            mock_hass,
            mock_config_entry_separate_clearing,
        )
        assert (
            mock_config_entry_separate_clearing.data.get(CONF_CLEARING_SENSORS, [])
            == []
        )

    def test_manual_clear_after_auto_discovery_is_respected(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        mock_config_entry_separate_clearing.data[CONF_CLEARING_SENSORS] = []
        mock_config_entry_separate_clearing.data[
            CONF_CLEARING_SENSORS_AUTO_DISCOVERED
        ] = True
        mock_hass.states.set(
            "sensor.office_office_occupancy_status_last_changed",
            "2026-06-16T06:08:28+00:00",
            attributes={"previous_valid_state": STATE_ON},
        )

        assert not _autofill_aod_clearing_sensors(
            mock_hass,
            mock_config_entry_separate_clearing,
        )
        assert mock_config_entry_separate_clearing.data[CONF_CLEARING_SENSORS] == []


class TestPrimerSensorScenario:
    """Test scenarios where primer sensor triggers but clearing sensor is never activated."""

    @pytest.fixture
    def mock_config_entry_primer_scenario(self):
        """Config entry with 0 delay for faster tests."""
        from unittest.mock import MagicMock
        from custom_components.presence_based_lighting.const import (
            CONF_ROOM_NAME,
            CONF_PRESENCE_SENSORS,
            CONF_CLEARING_SENSORS,
            CONF_OFF_DELAY,
            CONF_CONTROLLED_ENTITIES,
            CONF_ENTITY_ID,
            CONF_PRESENCE_DETECTED_SERVICE,
            CONF_PRESENCE_CLEARED_SERVICE,
            CONF_PRESENCE_DETECTED_STATE,
            CONF_PRESENCE_CLEARED_STATE,
            CONF_RESPECTS_PRESENCE_ALLOWED,
            CONF_DISABLE_ON_EXTERNAL_CONTROL,
            DEFAULT_DETECTED_SERVICE,
            DEFAULT_CLEARED_SERVICE,
            DEFAULT_DETECTED_STATE,
            DEFAULT_CLEARED_STATE,
            DOMAIN,
        )

        entry = MagicMock()
        entry.domain = DOMAIN
        entry.version = 2
        entry.data = {
            CONF_ROOM_NAME: "Office",
            CONF_PRESENCE_SENSORS: ["binary_sensor.office_pir"],
            CONF_CLEARING_SENSORS: ["binary_sensor.office_occupancy"],
            CONF_OFF_DELAY: 0,  # Zero delay for immediate timer firing
            CONF_CONTROLLED_ENTITIES: [
                {
                    CONF_ENTITY_ID: "light.office",
                    CONF_PRESENCE_DETECTED_SERVICE: DEFAULT_DETECTED_SERVICE,
                    CONF_PRESENCE_CLEARED_SERVICE: DEFAULT_CLEARED_SERVICE,
                    CONF_PRESENCE_DETECTED_STATE: DEFAULT_DETECTED_STATE,
                    CONF_PRESENCE_CLEARED_STATE: DEFAULT_CLEARED_STATE,
                    CONF_RESPECTS_PRESENCE_ALLOWED: True,
                    CONF_DISABLE_ON_EXTERNAL_CONTROL: True,
                }
            ],
        }
        entry.entry_id = "test_entry_primer"
        entry.unique_id = "Office"
        entry.options = {}
        entry.async_on_unload = MagicMock()
        entry.add_update_listener = MagicMock()
        return entry

    @pytest.mark.asyncio
    async def test_primer_triggers_clearing_never_on_timer_turns_off(
        self, mock_hass, mock_config_entry_primer_scenario
    ):
        """When primer triggers but person never enters main room, lights should still turn off.

        Scenario:
        - Presence sensors: PIR (primer)
        - Clearing sensors: occupancy sensor
        - PIR triggers (person near entrance)
        - Person never enters main room (occupancy sensor never goes "on")
        - After timeout, lights should turn off because clearing sensor is already cleared
        """
        import asyncio

        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set(
            "binary_sensor.office_occupancy", STATE_OFF
        )  # Never goes on

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_primer_scenario
        )
        await coordinator.async_start()

        # PIR triggers (primer) - lights turn on
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.office")

        # Update light state to reflect it's now on
        mock_hass.states.set("light.office", STATE_ON)

        # Wait for timer task to complete (delay is 0)
        for _ in range(5):
            await asyncio.sleep(0.01)

        # The cleared action should have been called because:
        # 1. Timer fired after off_delay (0)
        # 2. Clearing sensor (occupancy) was already in cleared state
        assert_service_called(mock_hass, "light", "turn_off", "light.office")

    @pytest.mark.asyncio
    async def test_primer_triggers_person_enters_lights_stay_on(
        self, mock_hass, mock_config_entry_primer_scenario
    ):
        """When primer triggers and person enters main room, lights should stay on.

        Scenario:
        - PIR triggers (person near entrance)
        - Person enters main room (occupancy sensor goes "on")
        - Timer fires but clearing sensor is NOT cleared -> lights stay on
        """
        import asyncio

        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_primer_scenario
        )
        await coordinator.async_start()

        # PIR triggers (primer) - lights turn on
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.office")
        mock_hass.states.set("light.office", STATE_ON)

        # Person enters main room BEFORE timer fires - occupancy goes on
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_ON)

        # Wait for timer to fire
        for _ in range(5):
            await asyncio.sleep(0.01)

        # turn_off should NOT have been called because occupancy sensor is on
        turn_off_calls = [
            c
            for c in mock_hass.services.calls
            if c["service"] == "turn_off" and c["entity_id"] == "light.office"
        ]
        assert (
            len(turn_off_calls) == 0
        ), "Lights should not turn off when occupancy sensor is on"

    @pytest.mark.asyncio
    async def test_primer_timer_respects_vacancy_requirement(
        self, mock_hass, mock_config_entry_primer_scenario
    ):
        """A primer-only sensor still on should not veto explicit clearing sensors."""
        mock_config_entry_primer_scenario.data[CONF_OFF_DELAY] = 0.01
        mock_config_entry_primer_scenario.data[CONF_PRESENCE_SENSORS] = [
            "binary_sensor.office_pir",
        ]
        mock_config_entry_primer_scenario.data[CONF_CONTROLLED_ENTITIES][0][
            CONF_REQUIRE_VACANCY_FOR_CLEARED
        ] = True

        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_primer_scenario
        )
        await coordinator.async_start()

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.office")
        mock_hass.states.set("light.office", STATE_ON)
        mock_hass.services.clear()

        await asyncio.sleep(0.03)

        assert_service_called(mock_hass, "light", "turn_off", "light.office")

    @pytest.mark.asyncio
    async def test_shared_presence_and_clearing_sensor_still_blocks_vacancy_requirement(
        self, mock_hass, mock_config_entry_primer_scenario
    ):
        """A sensor that is also a clearing authority blocks clear until it clears."""
        mock_config_entry_primer_scenario.data[CONF_OFF_DELAY] = 0.01
        mock_config_entry_primer_scenario.data[CONF_PRESENCE_SENSORS] = [
            "binary_sensor.office_pir",
            "binary_sensor.office_occupancy",
        ]
        mock_config_entry_primer_scenario.data[CONF_CLEARING_SENSORS] = [
            "binary_sensor.office_occupancy",
        ]
        mock_config_entry_primer_scenario.data[CONF_CONTROLLED_ENTITIES][0][
            CONF_REQUIRE_VACANCY_FOR_CLEARED
        ] = True

        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_ON)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_primer_scenario
        )
        await coordinator.async_start()

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.office")
        mock_hass.states.set("light.office", STATE_ON)
        mock_hass.services.clear()

        await asyncio.sleep(0.03)

        turn_off_calls = [
            call
            for call in mock_hass.services.calls
            if call["service"] == "turn_off"
            and call["service_data"]["entity_id"] == "light.office"
        ]
        assert turn_off_calls == []
        assert (
            coordinator._entity_states["light.office"]["state"]
            == EntityAutomationState.OCCUPIED
        )

        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass, "binary_sensor.office_occupancy", STATE_ON, STATE_OFF
            )
        )
        await asyncio.sleep(0.03)

        assert_service_called(mock_hass, "light", "turn_off", "light.office")

    @pytest.mark.asyncio
    async def test_presence_sensors_block_clear_when_no_explicit_clearing_sensors(
        self, mock_hass, mock_config_entry_primer_scenario
    ):
        """Without clearing sensors, presence sensors are the fallback clearing authority."""
        mock_config_entry_primer_scenario.data[CONF_OFF_DELAY] = 0.01
        mock_config_entry_primer_scenario.data[CONF_PRESENCE_SENSORS] = [
            "binary_sensor.office_pir",
        ]
        mock_config_entry_primer_scenario.data[CONF_CLEARING_SENSORS] = []
        mock_config_entry_primer_scenario.data[CONF_CONTROLLED_ENTITIES][0][
            CONF_REQUIRE_VACANCY_FOR_CLEARED
        ] = True

        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_primer_scenario
        )
        await coordinator.async_start()

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.office")
        mock_hass.states.set("light.office", STATE_ON)
        mock_hass.services.clear()

        await asyncio.sleep(0.03)

        turn_off_calls = [
            call
            for call in mock_hass.services.calls
            if call["service"] == "turn_off"
            and call["service_data"]["entity_id"] == "light.office"
        ]
        assert turn_off_calls == []
        assert (
            coordinator._entity_states["light.office"]["state"]
            == EntityAutomationState.OCCUPIED
        )

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_ON, STATE_OFF)
        )
        await asyncio.sleep(0.03)

        assert_service_called(mock_hass, "light", "turn_off", "light.office")

    @pytest.mark.asyncio
    async def test_presence_overrides_inflight_clear_even_when_light_still_reports_on(
        self, mock_hass, mock_config_entry_primer_scenario
    ):
        """Presence should send turn_on when superseding a pending turn_off actuation."""
        mock_hass.states.set("light.office", STATE_ON)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_primer_scenario
        )
        await coordinator.async_start()

        entity_state = coordinator._entity_states["light.office"]
        if entity_state["off_timer"]:
            entity_state["off_timer"].cancel()
            entity_state["off_timer"] = None

        mock_hass.states.set("binary_sensor.office_pir", STATE_ON)
        coordinator._set_entity_state(
            "light.office",
            entity_state,
            EntityAutomationState.SETTLING_OFF,
            "test pending cleared actuation",
        )
        entity_state["actuation"].update(
            {
                "status": ActuationStatus.PENDING,
                "target_state": STATE_OFF,
                "service_key": CONF_PRESENCE_CLEARED_SERVICE,
            }
        )

        mock_hass.services.clear()
        await coordinator._apply_service_intent(
            "light.office",
            entity_state,
            CONF_PRESENCE_DETECTED_SERVICE,
            IntentReason.PRESENCE,
        )

        assert_service_called(mock_hass, "light", "turn_on", "light.office")

    @pytest.mark.asyncio
    async def test_clearing_sensor_transition_restarts_timer(
        self, mock_hass, mock_config_entry_primer_scenario
    ):
        """When clearing sensor actually clears, it should restart the timer.

        Scenario:
        - PIR triggers, person enters (occupancy on)
        - Timer fires, occupancy on -> lights stay on
        - Person leaves (occupancy off)
        - Clearing sensor transition should restart timer
        - Timer fires, occupancy off -> lights turn off
        """
        import asyncio

        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_primer_scenario
        )
        await coordinator.async_start()

        # PIR triggers, lights on
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        mock_hass.states.set("light.office", STATE_ON)

        # Person enters BEFORE initial timer fires - occupancy on
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_ON)

        # Wait for initial timer to fire (won't turn off because occupancy on)
        for _ in range(5):
            await asyncio.sleep(0.01)

        # Clear service calls
        mock_hass.services.clear()

        # Person leaves - occupancy clears
        mock_hass.states.set("binary_sensor.office_occupancy", STATE_OFF)
        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass, "binary_sensor.office_occupancy", STATE_ON, STATE_OFF
            )
        )

        # Wait for new timer to fire
        for _ in range(5):
            await asyncio.sleep(0.01)

        # Now lights should turn off
        assert_service_called(mock_hass, "light", "turn_off", "light.office")


class TestOccupiedDoesNotTransitionToClearingWhileSensorsActive:
    """Test that OCCUPIED entities do NOT start the off-timer when clearing sensors are still active.

    This was a bug where every presence-ON event unconditionally started the off-timer,
    pushing the entity through OCCUPIED → CLEARING → WAITING_FOR_CLEAR → safety timeout →
    IDLE (forced off), even though sensors never indicated absence.
    """

    @pytest.mark.asyncio
    async def test_presence_on_stays_occupied_when_clearing_sensors_active(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        """When PIR triggers and occupancy sensor is ON, entity should stay OCCUPIED (no timer)."""
        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set(
            "binary_sensor.office_occupancy", STATE_ON
        )  # clearing sensor active

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_separate_clearing
        )
        await coordinator.async_start()

        # PIR triggers detected
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.office")

        es = coordinator._entity_states["light.office"]
        # Entity should be OCCUPIED, NOT CLEARING, because clearing sensor is still on
        assert es["state"] == EntityAutomationState.OCCUPIED
        assert (
            es["off_timer"] is None
        ), "Off-timer should not start while clearing sensors are active"

    @pytest.mark.asyncio
    async def test_presence_on_starts_timer_when_clearing_sensors_clear(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        """When PIR triggers and occupancy sensor is OFF (primer case), timer should start."""
        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set(
            "binary_sensor.office_occupancy", STATE_OFF
        )  # clearing sensor clear

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_separate_clearing
        )
        await coordinator.async_start()

        # PIR triggers detected
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.office")

        es = coordinator._entity_states["light.office"]
        # Entity should be CLEARING because clearing sensors are already clear (primer case)
        assert es["state"] == EntityAutomationState.CLEARING
        assert (
            es["off_timer"] is not None
        ), "Off-timer should start when clearing sensors are clear"

    @pytest.mark.asyncio
    async def test_same_sensor_for_presence_and_clearing_starts_timer(
        self, mock_hass, mock_config_entry
    ):
        """When same sensor is used for presence AND clearing, ON event should NOT start timer.

        The sensor going ON means the room is occupied. The off-timer should only start
        when ALL clearing sensors go OFF.
        """
        setup_entity_states(mock_hass, lights_state="off", occupancy_state="off")

        coordinator = PresenceBasedLightingCoordinator(mock_hass, mock_config_entry)
        await coordinator.async_start()

        # Motion triggers
        mock_hass.services.clear()
        await coordinator._handle_presence_change(
            _entity_event(
                mock_hass, "binary_sensor.living_room_motion", STATE_OFF, STATE_ON
            )
        )
        assert_service_called(mock_hass, "light", "turn_on", "light.living_room")

        es = coordinator._entity_states["light.living_room"]
        # Same sensor = presence + clearing. Sensor is ON so clearing is NOT clear.
        # Entity should stay OCCUPIED.
        assert es["state"] == EntityAutomationState.OCCUPIED
        assert (
            es["off_timer"] is None
        ), "Off-timer should not start when the sole sensor (also clearing) is ON"

    @pytest.mark.asyncio
    async def test_continuous_presence_never_reaches_waiting_for_clear(
        self, mock_hass, mock_config_entry_separate_clearing
    ):
        """Simulate continuous presence: repeated PIR events should not push entity into CLEARING.

        This is the core bug scenario: user is in the room, sensors keep firing,
        but the entity should stay in OCCUPIED the entire time.
        """
        mock_hass.states.set("light.office", STATE_OFF)
        mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
        mock_hass.states.set(
            "binary_sensor.office_occupancy", STATE_ON
        )  # person in room

        coordinator = PresenceBasedLightingCoordinator(
            mock_hass, mock_config_entry_separate_clearing
        )
        await coordinator.async_start()

        # Initial trigger
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON)
        )

        es = coordinator._entity_states["light.office"]
        assert es["state"] == EntityAutomationState.OCCUPIED

        # Simulate repeated PIR triggers (sensor goes off/on a few times)
        for _ in range(5):
            mock_hass.states.set("binary_sensor.office_pir", STATE_OFF)
            await coordinator._handle_presence_change(
                _entity_event(
                    mock_hass, "binary_sensor.office_pir", STATE_ON, STATE_OFF
                )
            )
            mock_hass.states.set("binary_sensor.office_pir", STATE_ON)
            await coordinator._handle_presence_change(
                _entity_event(
                    mock_hass, "binary_sensor.office_pir", STATE_OFF, STATE_ON
                )
            )

            # Must never leave OCCUPIED while occupancy sensor is active
            assert (
                es["state"] == EntityAutomationState.OCCUPIED
            ), f"Entity left OCCUPIED after PIR cycle, got {es['state']}"
            assert (
                es["off_timer"] is None
            ), "Off-timer should never start while clearing sensors are active"


class TestTriggerOnlyCatchupAndHoldOnlySensors:
    """Regression coverage for held primers and hold-only clearing sensors."""

    @pytest.mark.parametrize(
        "mode",
        [None, ACTIVATION_CATCHUP_ANY_TRIGGER, ACTIVATION_CATCHUP_CLEARING_AUTHORITY],
    )
    @pytest.mark.asyncio
    async def test_periodic_idle_never_relights_held_trigger_only(
        self, mock_hass, office_coordinator, mode
    ):
        """A held trigger alone cannot turn a cleared idle room back on."""
        coordinator = office_coordinator(pir=STATE_ON, mode=mode)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        assert es["state"] == EntityAutomationState.IDLE
        assert not coordinator._has_authoritative_occupancy()
        assert not coordinator._idle_catchup_allowed()
        mock_hass.services.clear()

        for _ in range(2):
            await coordinator._periodic_reconciliation(None)
            assert es["state"] == EntityAutomationState.IDLE
            assert es["off_timer"] is None
        assert_service_not_called(mock_hass, "light", "turn_on")

    @pytest.mark.parametrize("mode", [None, ACTIVATION_CATCHUP_CLEARING_AUTHORITY])
    @pytest.mark.parametrize("unknown", ["unavailable", "unknown"])
    @pytest.mark.asyncio
    async def test_untrusted_clearing_never_enables_catchup(
        self, mock_hass, office_coordinator, mode, unknown
    ):
        """Unknown clearing states neither count as occupied nor enable catch-up."""
        coordinator = office_coordinator(pir=STATE_ON, clearing=unknown, mode=mode)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        assert es["state"] == EntityAutomationState.IDLE
        assert not coordinator._activation_catchup_allowed()
        assert not coordinator._idle_catchup_allowed()
        assert not coordinator._is_clearing_authority_occupied()
        assert not coordinator._can_clear_room()
        mock_hass.services.clear()

        await coordinator._periodic_reconciliation(None)
        assert es["state"] == EntityAutomationState.IDLE
        assert_service_not_called(mock_hass, "light", "turn_on")

        if mode is not None:
            mock_hass.states.set(_GATE, STATE_OFF)
            await coordinator._handle_presence_change(
                _entity_event(mock_hass, _PIR, STATE_OFF, STATE_ON)
            )
            assert es["state"] == EntityAutomationState.PENDING_ACTIVATION
            mock_hass.services.clear()
            await coordinator._handle_activation_condition_change(
                _entity_event(mock_hass, _GATE, STATE_OFF, STATE_ON)
            )
            assert es["state"] == EntityAutomationState.PENDING_ACTIVATION
            assert_service_not_called(mock_hass, "light", "turn_on")

    @pytest.mark.parametrize("light", [STATE_OFF, STATE_ON])
    @pytest.mark.parametrize("route", ["startup", "resume"])
    @pytest.mark.parametrize(
        "mode",
        [None, ACTIVATION_CATCHUP_ANY_TRIGGER, ACTIVATION_CATCHUP_CLEARING_AUTHORITY],
    )
    @pytest.mark.asyncio
    async def test_startup_and_resume_handle_held_trigger_only(
        self, mock_hass, office_coordinator, light, route, mode
    ):
        """Startup and resume keep a dark room IDLE, but time a stray ON light."""
        coordinator = office_coordinator(light=light, pir=STATE_ON, mode=mode)
        if route == "resume":
            mock_hass.states.set(_PIR, STATE_OFF)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        if route == "resume":
            coordinator.set_automation_paused(_OFFICE, True)
            mock_hass.states.set(_PIR, STATE_ON)
            mock_hass.states.set(_OFFICE, light)
            await async_setup(mock_hass, {})
            mock_hass.data.setdefault(DOMAIN, {})[
                coordinator.entry.entry_id
            ] = coordinator
            call = MagicMock()
            call.target = {"entity_id": ["switch.office_presence_lighting"]}
            call.data = {}
            mock_hass.services.clear()
            await mock_hass.services._registered[(DOMAIN, "resume_automation")](call)

        if light == STATE_OFF:
            assert es["state"] == EntityAutomationState.IDLE
            assert es["off_timer"] is None
            assert_service_not_called(mock_hass, "light", "turn_on")
        else:
            assert es["state"] == EntityAutomationState.CLEARING
            assert es["off_timer"] is not None
            assert_service_not_called(mock_hass, "light", "turn_on")
            assert_service_not_called(mock_hass, "light", "turn_off")

    @pytest.mark.parametrize("route", ["entity", "periodic"])
    @pytest.mark.asyncio
    async def test_occupied_with_clear_authority_starts_missing_off_timer(
        self, mock_hass, office_coordinator, route
    ):
        """A held primer cannot pin OCCUPIED or reassert turn_on when already clear."""
        coordinator = office_coordinator(light=STATE_OFF, pir=STATE_ON)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        coordinator._set_entity_state(_OFFICE, es, EntityAutomationState.OCCUPIED)
        mock_hass.services.clear()

        if route == "entity":
            await coordinator._reconcile_entity(_OFFICE, es)
        else:
            await coordinator._periodic_reconciliation(None)

        assert es["state"] == EntityAutomationState.CLEARING
        assert es["off_timer"] is not None
        assert_service_not_called(mock_hass, "light", "turn_on")

    @pytest.mark.parametrize("route", ["service", "state"])
    @pytest.mark.asyncio
    async def test_presence_lock_correction_starts_off_timer_when_hold_only_clears(
        self, mock_hass, office_coordinator, route
    ):
        """A hold-only clearing edge times out a corrected external OFF, not an immediate clear."""
        coordinator = office_coordinator(
            clearing=STATE_ON, hold_only=True, presence_lock=True
        )
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        assert es["state"] == EntityAutomationState.IDLE
        assert es["off_timer"] is None
        mock_hass.states.set(_OFFICE, STATE_ON)
        mock_hass.services.clear()

        if route == "service":
            await coordinator._handle_external_action(_OFFICE, "turn_off")
            mock_hass.states.set(_OFFICE, STATE_OFF)
        else:
            await coordinator._handle_controlled_entity_change(
                _entity_event(mock_hass, _OFFICE, STATE_ON, STATE_OFF)
            )

        assert_service_called(mock_hass, "light", "turn_on", _OFFICE)
        assert es["state"] == EntityAutomationState.SETTLING_ON
        assert es["actuation"]["status"] == ActuationStatus.PENDING
        assert es["actuation"]["timer"] is not None
        assert es["off_timer"] is None
        actuation_timer = es["actuation"]["timer"]
        mock_hass.services.clear()

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, _HOLD, STATE_ON, STATE_OFF)
        )

        assert es["state"] == EntityAutomationState.CLEARING
        assert es["off_timer"] is not None
        assert not es["off_timer"].done()
        assert es["actuation"]["status"] == ActuationStatus.CANCELED
        assert es["actuation"]["timer"] is None
        assert_service_not_called(mock_hass, "light", "turn_off")
        off_timer = es["off_timer"]
        mock_hass.states.set(_OFFICE, STATE_ON)

        await coordinator._periodic_reconciliation(None)
        await asyncio.sleep(0)

        assert actuation_timer.cancelled()
        assert es["state"] == EntityAutomationState.CLEARING
        assert es["off_timer"] is off_timer
        assert not off_timer.done()
        assert_service_not_called(mock_hass, "light", "turn_off")

    @pytest.mark.asyncio
    async def test_settling_on_with_held_primer_starts_missing_off_timer(
        self, mock_hass, office_coordinator
    ):
        """Reconciliation times out SETTLING_ON when only a held primer remains."""
        coordinator = office_coordinator(pir=STATE_ON, hold_only=True)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        coordinator._set_entity_state(_OFFICE, es, EntityAutomationState.SETTLING_ON)
        mock_hass.services.clear()

        await coordinator._reconcile_entity(_OFFICE, es)

        assert es["state"] == EntityAutomationState.CLEARING
        assert es["off_timer"] is not None
        assert not es["off_timer"].done()
        assert_service_not_called(mock_hass, "light", "turn_on")
        assert_service_not_called(mock_hass, "light", "turn_off")

    @pytest.mark.parametrize("mode", [None, ACTIVATION_CATCHUP_ANY_TRIGGER])
    @pytest.mark.asyncio
    async def test_clearing_rising_edge_relights_idle_held_trigger_immediately(
        self, mock_hass, office_coordinator, mode
    ):
        """A clearing sensor rise immediately releases a held trigger in IDLE."""
        coordinator = office_coordinator(pir=STATE_ON, mode=mode)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        mock_hass.services.clear()

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, _OCCUPANCY, STATE_OFF, STATE_ON)
        )

        assert_service_called(mock_hass, "light", "turn_on", _OFFICE)
        assert es["state"] in (
            EntityAutomationState.OCCUPIED,
            EntityAutomationState.SETTLING_ON,
        )
        assert es["off_timer"] is None

    @pytest.mark.parametrize("route", ["edge", "startup", "reconcile", "periodic"])
    @pytest.mark.asyncio
    async def test_clearing_only_never_cold_triggers_dark_room(
        self, mock_hass, office_coordinator, route
    ):
        """A clearing-only sensor cannot cold-trigger a dark IDLE room."""
        coordinator = office_coordinator(
            hold_only=True, clearing=STATE_OFF if route == "edge" else STATE_ON
        )
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        mock_hass.services.clear()

        if route == "edge":
            await coordinator._handle_presence_change(
                _entity_event(mock_hass, _HOLD, STATE_OFF, STATE_ON)
            )
        elif route == "reconcile":
            await coordinator._reconcile_entity(_OFFICE, es)
        elif route == "periodic":
            await coordinator._periodic_reconciliation(None)

        assert es["state"] == EntityAutomationState.IDLE
        assert es["off_timer"] is None
        assert_service_not_called(mock_hass, "light", "turn_on")

    @pytest.mark.parametrize(
        "state", [EntityAutomationState.CLEARING, EntityAutomationState.SETTLING_OFF]
    )
    @pytest.mark.asyncio
    async def test_clearing_only_rescues_without_self_canceling_detected_actuation(
        self, mock_hass, office_coordinator, state
    ):
        """A hold-only sensor rescues clearing and settling without canceling turn_on."""
        coordinator = office_coordinator(hold_only=True)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        coordinator._set_entity_state(_OFFICE, es, state)
        if state == EntityAutomationState.CLEARING:
            await coordinator._start_entity_off_timer(_OFFICE, es)
        else:
            mock_hass.states.set(_OFFICE, STATE_ON)
            await coordinator._apply_service_intent(
                _OFFICE, es, CONF_PRESENCE_CLEARED_SERVICE, IntentReason.CLEARING
            )
            assert es["actuation"]["status"] == ActuationStatus.PENDING
            assert coordinator._actuation_target_is_still_valid(_OFFICE, es)
            mock_hass.states.set(_OFFICE, STATE_OFF)
        mock_hass.services.clear()

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, _HOLD, STATE_OFF, STATE_ON)
        )

        assert es["state"] == EntityAutomationState.OCCUPIED
        assert es["off_timer"] is None
        assert es["actuation"]["status"] == ActuationStatus.PENDING
        assert es["actuation"]["service_key"] == CONF_PRESENCE_DETECTED_SERVICE
        assert coordinator._actuation_target_is_still_valid(_OFFICE, es)
        assert_service_called(mock_hass, "light", "turn_on", _OFFICE)

    @pytest.mark.parametrize("route", ["entity", "periodic"])
    @pytest.mark.parametrize(
        "state",
        [
            EntityAutomationState.OCCUPIED,
            EntityAutomationState.CLEARING,
            EntityAutomationState.SETTLING_ON,
        ],
    )
    @pytest.mark.asyncio
    async def test_active_session_is_held_by_clearing_only_sensor(
        self, mock_hass, office_coordinator, route, state
    ):
        """An active session held only by clearing authority never starts an off timer."""
        coordinator = office_coordinator(light=STATE_ON, hold_only=True)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        coordinator._cancel_entity_timer(es)
        coordinator._set_entity_state(_OFFICE, es, state)
        if state == EntityAutomationState.CLEARING:
            await coordinator._start_entity_off_timer(_OFFICE, es)
        elif state == EntityAutomationState.SETTLING_ON:
            mock_hass.states.set(_HOLD, STATE_ON)
            mock_hass.states.set(_OFFICE, STATE_OFF)
            await coordinator._apply_service_intent(
                _OFFICE, es, CONF_PRESENCE_DETECTED_SERVICE, IntentReason.PRESENCE
            )
            mock_hass.states.set(_OFFICE, STATE_ON)
        mock_hass.states.set(_HOLD, STATE_ON)
        mock_hass.services.clear()

        if route == "entity":
            await coordinator._reconcile_entity(_OFFICE, es)
        else:
            await coordinator._periodic_reconciliation(None)

        assert es["state"] == (
            EntityAutomationState.SETTLING_ON
            if state == EntityAutomationState.SETTLING_ON
            else EntityAutomationState.OCCUPIED
        )
        assert es["off_timer"] is None
        assert_service_not_called(mock_hass, "light", "turn_on")
        assert_service_not_called(mock_hass, "light", "turn_off")

    @pytest.mark.parametrize("timer_running", [False, True])
    @pytest.mark.asyncio
    async def test_periodic_reconciliation_rescues_clearing_with_trigger_and_hold_on(
        self, mock_hass, office_coordinator, timer_running
    ):
        """Periodic reconciliation rescues CLEARING when both authorities are ON."""
        coordinator = office_coordinator(
            light=STATE_ON, pir=STATE_ON, clearing=STATE_ON
        )
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        coordinator._set_entity_state(_OFFICE, es, EntityAutomationState.CLEARING)
        if timer_running:
            await coordinator._start_entity_off_timer(_OFFICE, es)
        assert (es["off_timer"] is not None) == timer_running
        mock_hass.services.clear()

        await coordinator._periodic_reconciliation(None)

        assert es["state"] == EntityAutomationState.OCCUPIED
        assert es["off_timer"] is None
        assert_service_not_called(mock_hass, "light", "turn_on")
        assert_service_not_called(mock_hass, "light", "turn_off")

    @pytest.mark.parametrize("route", ["entity", "periodic"])
    @pytest.mark.parametrize("pir", [STATE_OFF, STATE_ON])
    @pytest.mark.asyncio
    async def test_reconciliation_reapplies_detected_service_when_clearing_light_off(
        self, mock_hass, office_coordinator, route, pir
    ):
        """Rescuing CLEARING re-applies detected intent if the light is physically OFF."""
        coordinator = office_coordinator(
            light=STATE_ON, pir=pir, clearing=STATE_ON, hold_only=True
        )
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        coordinator._set_entity_state(_OFFICE, es, EntityAutomationState.CLEARING)
        await coordinator._start_entity_off_timer(_OFFICE, es)
        mock_hass.states.set(_OFFICE, STATE_OFF)
        mock_hass.services.clear()

        if route == "entity":
            await coordinator._reconcile_entity(_OFFICE, es)
        else:
            await coordinator._periodic_reconciliation(None)

        assert es["state"] == EntityAutomationState.OCCUPIED
        assert es["off_timer"] is None
        assert es["actuation"]["service_key"] == CONF_PRESENCE_DETECTED_SERVICE
        assert es["actuation"]["status"] == ActuationStatus.PENDING
        assert coordinator._actuation_target_is_still_valid(_OFFICE, es)
        assert_service_called(mock_hass, "light", "turn_on", _OFFICE)
        assert_service_not_called(mock_hass, "light", "turn_off")

    @pytest.mark.parametrize("route", ["startup", "resume"])
    @pytest.mark.asyncio
    async def test_already_on_light_adopts_clearing_only_hold_and_later_clears(
        self, mock_hass, office_coordinator, route
    ):
        """Startup/resume adopts an ON light held only by clearing authority."""
        coordinator = office_coordinator(
            light=STATE_ON, clearing=STATE_ON, hold_only=True
        )
        if route == "resume":
            mock_hass.states.set(_HOLD, STATE_OFF)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        if route == "resume":
            coordinator._set_entity_state(_OFFICE, es, EntityAutomationState.PAUSED)
            coordinator.set_automation_paused(_OFFICE, False)
            mock_hass.states.set(_HOLD, STATE_ON)
            await coordinator._reconcile_entity(_OFFICE, es)

        assert es["state"] == EntityAutomationState.OCCUPIED
        assert es["off_timer"] is None
        assert_service_not_called(mock_hass, "light", "turn_on")
        mock_hass.services.clear()

        await coordinator._periodic_reconciliation(None)
        assert es["state"] == EntityAutomationState.OCCUPIED
        assert es["off_timer"] is None
        assert_service_not_called(mock_hass, "light", "turn_off")

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, _HOLD, STATE_ON, STATE_OFF)
        )
        assert es["state"] == EntityAutomationState.CLEARING
        assert es["off_timer"] is not None
        assert_service_not_called(mock_hass, "light", "turn_off")

    @pytest.mark.parametrize(
        ("state", "pir", "clearing", "expected"),
        [
            (
                EntityAutomationState.SETTLING_OFF,
                STATE_ON,
                STATE_OFF,
                EntityAutomationState.IDLE,
            ),
            (
                EntityAutomationState.SETTLING_OFF,
                STATE_ON,
                STATE_ON,
                EntityAutomationState.OCCUPIED,
            ),
            (
                EntityAutomationState.SETTLING_OFF,
                STATE_OFF,
                STATE_ON,
                EntityAutomationState.WAITING_FOR_CLEAR,
            ),
            (
                EntityAutomationState.SETTLING_ON,
                STATE_OFF,
                STATE_ON,
                EntityAutomationState.OCCUPIED,
            ),
            (
                EntityAutomationState.SETTLING_ON,
                STATE_OFF,
                STATE_OFF,
                EntityAutomationState.IDLE,
            ),
            (
                EntityAutomationState.SETTLING_OFF,
                STATE_ON,
                "unknown",
                EntityAutomationState.WAITING_FOR_CLEAR,
            ),
        ],
    )
    @pytest.mark.parametrize("hold_only", [False, True])
    @pytest.mark.asyncio
    async def test_invalid_actuation_recovery_distinguishes_trigger_and_clearing(
        self, mock_hass, office_coordinator, state, pir, clearing, expected, hold_only
    ):
        """Recovery distinguishes held triggers from clearing authority evidence."""
        coordinator = office_coordinator(
            pir=pir, clearing=clearing, hold_only=hold_only
        )
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        coordinator._set_entity_state(_OFFICE, es, state)

        coordinator._recover_entity_after_invalid_actuation(_OFFICE, es)

        assert es["state"] == expected

    @pytest.mark.asyncio
    async def test_orphaned_settling_off_waits_for_clearing_without_an_intent(
        self, mock_hass, office_coordinator
    ):
        """A canceled settling state without an off intent still waits for vacancy."""
        coordinator = office_coordinator(
            light=STATE_ON, clearing=STATE_ON, hold_only=True
        )
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        coordinator._set_entity_state(_OFFICE, es, EntityAutomationState.SETTLING_OFF)
        es["actuation"]["status"] = ActuationStatus.CANCELED
        assert es["intent"]["desired"].value == "none"
        mock_hass.services.clear()

        await coordinator._periodic_reconciliation(None)

        assert es["state"] == EntityAutomationState.WAITING_FOR_CLEAR
        assert_service_not_called(mock_hass, "light", "turn_off")
        await coordinator._handle_presence_change(
            _entity_event(mock_hass, _HOLD, STATE_ON, STATE_OFF)
        )
        assert_service_called(mock_hass, "light", "turn_off", _OFFICE)

    @pytest.mark.parametrize("mode", [None, ACTIVATION_CATCHUP_NONE])
    @pytest.mark.parametrize("route", ["startup", "reconcile", "periodic"])
    @pytest.mark.asyncio
    async def test_no_separate_clearing_preserves_catchup(
        self, mock_hass, office_coordinator, mode, route
    ):
        """A sole trigger/clearing sensor still catches up normally without a gate."""
        coordinator = office_coordinator(
            pir=STATE_ON, mode=mode, no_separate_clearing=True
        )
        if mode is not None:
            coordinator.entry.data.pop(CONF_ACTIVATION_CONDITIONS)
        if route != "startup":
            mock_hass.states.set(_PIR, STATE_OFF)
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        assert coordinator._clearing_sensors == coordinator._presence_sensors
        assert (
            coordinator._is_clearing_authority_occupied()
            == coordinator._is_any_occupied()
        )
        assert (
            coordinator._has_authoritative_occupancy() == coordinator._is_any_occupied()
        )
        if route != "startup":
            mock_hass.states.set(_PIR, STATE_ON)
            if route == "reconcile":
                await coordinator._reconcile_entity(_OFFICE, es)
            else:
                await coordinator._periodic_reconciliation(None)

        assert_service_called(mock_hass, "light", "turn_on", _OFFICE)
        assert es["state"] in (
            EntityAutomationState.OCCUPIED,
            EntityAutomationState.SETTLING_ON,
        )
        assert es["off_timer"] is None

    @pytest.mark.asyncio
    async def test_gate_open_any_trigger_catches_up_pending_activation(
        self, mock_hass, office_coordinator
    ):
        """A gated pending session keeps any-trigger catch-up when the gate opens."""
        coordinator = office_coordinator(
            pir=STATE_ON, mode=ACTIVATION_CATCHUP_ANY_TRIGGER, gate=STATE_OFF
        )
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        assert es["state"] == EntityAutomationState.PENDING_ACTIVATION
        mock_hass.services.clear()

        await coordinator._handle_activation_condition_change(
            _entity_event(mock_hass, _GATE, STATE_OFF, STATE_ON)
        )

        assert_service_called(mock_hass, "light", "turn_on", _OFFICE)
        assert es["state"] == EntityAutomationState.CLEARING
        assert es["off_timer"] is not None

    @pytest.mark.asyncio
    async def test_fresh_trigger_only_edge_still_pre_lights_normally(
        self, mock_hass, office_coordinator
    ):
        """A fresh trigger-only edge still lights and starts the vacancy timer."""
        coordinator = office_coordinator()
        await coordinator.async_start()
        es = coordinator._entity_states[_OFFICE]
        mock_hass.services.clear()

        await coordinator._handle_presence_change(
            _entity_event(mock_hass, _PIR, STATE_OFF, STATE_ON)
        )

        assert_service_called(mock_hass, "light", "turn_on", _OFFICE)
        assert es["state"] == EntityAutomationState.CLEARING
        assert es["off_timer"] is not None
