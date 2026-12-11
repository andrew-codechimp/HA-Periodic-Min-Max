"""Sensor platform for periodic_min_max."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_TYPE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .const import ATTR_LAST_MODIFIED, CONF_EQUAL_UPDATES, LOGGER

ATTR_MIN_VALUE = "min_value"
ATTR_MAX_VALUE = "max_value"

ICON = "mdi:calculator"

SENSOR_TYPES = {
    ATTR_MIN_VALUE: "min",
    ATTR_MAX_VALUE: "max",
}

SENSOR_TYPE_TO_ATTR = {v: k for k, v in SENSOR_TYPES.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize periodic min/max config entry."""
    entity_registry = er.async_get(hass)
    source_entity_id = er.async_validate_entity_id(
        entity_registry, config_entry.options[CONF_ENTITY_ID]
    )

    sensor_type = config_entry.options[CONF_TYPE]
    equal_updates = config_entry.options.get(CONF_EQUAL_UPDATES, False)

    async_add_entities(
        [
            PeriodicMinMaxSensor(
                hass,
                source_entity_id,
                config_entry.title,
                sensor_type,
                equal_updates,
                config_entry.entry_id,
            )
        ]
    )


class PeriodicMinMaxSensor(SensorEntity, RestoreEntity):
    """Representation of a periodic min/max sensor."""

    _attr_icon = ICON
    _attr_should_poll = False
    _attr_state_class = SensorStateClass.MEASUREMENT
    _state_had_real_change = False
    _attr_last_modified: str = dt_util.utcnow().isoformat()

    def __init__(  # noqa: PLR0913
        self,
        hass: HomeAssistant,
        source_entity_id: str,
        name: str | None,
        sensor_type: str,
        equal_updates: bool,
        unique_id: str | None,
    ) -> None:
        """Initialize the min/max sensor."""
        self._attr_unique_id = unique_id
        self._source_entity_id = source_entity_id
        self._sensor_type = sensor_type
        self._equal_updates = equal_updates

        if name:
            self._attr_name = name
        else:
            self._attr_name = f"{sensor_type} sensor".capitalize()
        self._sensor_attr = SENSOR_TYPE_TO_ATTR[self._sensor_type]

        self._unit_of_measurement: str | None = None
        self._unit_of_measurement_mismatch = False
        self.min_value: float | None = None
        self.max_value: float | None = None
        self._state: Any = None

        registry = er.async_get(hass)
        device_registry = dr.async_get(hass)
        source_entity = registry.async_get(source_entity_id)
        device_id = source_entity.device_id if source_entity else None

        if device_id and (device := device_registry.async_get(device_id)):
            self.device_entry = device

    async def async_added_to_hass(self) -> None:
        """Handle added to Hass."""

        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        if last_state:
            last_attrs = last_state.attributes
            if last_attrs and ATTR_LAST_MODIFIED in last_attrs:
                self._attr_last_modified = last_attrs[ATTR_LAST_MODIFIED]

        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                self._source_entity_id,
                self._async_min_max_sensor_state_listener,
            )
        )

        # Mirror the source entity attributes
        registry = er.async_get(self.hass)
        entry = registry.async_get(self._source_entity_id)

        if not entry:
            LOGGER.warning(
                "Unable to find entity %s",
                self._source_entity_id,
            )
            return

        self._unit_of_measurement = entry.unit_of_measurement
        self._attr_device_class = (
            SensorDeviceClass(entry.device_class) if entry.device_class else None
        )
        self._attr_icon = entry.icon or entry.original_icon or ICON

        state = await self.async_get_last_state()
        if state is not None and state.state not in [
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
        ]:
            self._state = float(state.state)
            self._calc_values()

        # Replay current state of source entitiy
        state = self.hass.states.get(self._source_entity_id)
        state_event: Event[EventStateChangedData] = Event(
            "",
            {
                "entity_id": self._source_entity_id,
                "new_state": state,
                "old_state": None,
            },
        )
        self._async_min_max_sensor_state_listener(
            state_event,
            update_state=False,
        )

        self._calc_values()

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Opt in to in-place entity ID changes."""
        super().async_entity_id_changed(old_entity_id)

    @property
    def native_value(self) -> StateType | datetime:
        """Return the state of the sensor."""
        if self._unit_of_measurement_mismatch:
            return None
        value: StateType | datetime = getattr(self, self._sensor_attr)
        return value

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit the value is expressed in."""
        if self._unit_of_measurement_mismatch:
            return "ERR"
        return self._unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the device specific state attributes."""
        attributes: dict[str, Any] = {}

        attributes[ATTR_LAST_MODIFIED] = self._attr_last_modified

        return attributes

    @callback
    def _async_min_max_sensor_state_listener(
        self, event: Event[EventStateChangedData], update_state: bool = True
    ) -> None:
        """Handle the sensor state changes."""
        new_state = event.data["new_state"]

        if (
            new_state is None
            or new_state.state is None
            or new_state.state
            in [
                STATE_UNKNOWN,
                STATE_UNAVAILABLE,
            ]
        ):
            self._state = STATE_UNKNOWN
            return

        if self._unit_of_measurement is None:
            self._unit_of_measurement = new_state.attributes.get(
                EntityStateAttribute.UNIT_OF_MEASUREMENT
            )

        if self._unit_of_measurement != new_state.attributes.get(
            EntityStateAttribute.UNIT_OF_MEASUREMENT
        ):
            LOGGER.warning(
                "Units of measurement do not match for entity %s", self.entity_id
            )
            self._unit_of_measurement_mismatch = True

        try:
            self._state = float(new_state.state)
        except ValueError:
            LOGGER.warning("Unable to store state. Only numerical states are supported")

        if not update_state:
            return

        self._calc_values()

        if self._state_had_real_change:
            self._attr_last_modified = dt_util.utcnow().isoformat()

        self.async_write_ha_state()

    @callback
    def _calc_values(self) -> None:
        """Calculate the values."""
        self._state_had_real_change = False

        if self._state in [STATE_UNKNOWN, STATE_UNAVAILABLE]:
            return

        if self._sensor_attr == ATTR_MIN_VALUE:
            if self.min_value is None or (
                self.min_value >= self._state
                if self._equal_updates
                else self.min_value > self._state
            ):
                self.min_value = self._state
                self._state_had_real_change = True

        if self._sensor_attr == ATTR_MAX_VALUE:
            if self.max_value is None or (
                self.max_value <= self._state
                if self._equal_updates
                else self.max_value < self._state
            ):
                self.max_value = self._state
                self._state_had_real_change = True

    async def handle_reset(self) -> None:
        """Set the min & max to current state."""
        if self._state is None or self._state in [STATE_UNKNOWN, STATE_UNAVAILABLE]:
            LOGGER.warning(
                "Cannot reset %s, current state is unknown or unavailable",
                self.entity_id,
            )
            return

        self.min_value = self._state
        self.max_value = self._state
        self._attr_last_modified = dt_util.utcnow().isoformat()

        self.async_write_ha_state()
