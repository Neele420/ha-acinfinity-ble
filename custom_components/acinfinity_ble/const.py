"""Constants for AC Infinity BLE."""

DOMAIN = "acinfinity_ble"
MANUFACTURER = "AC Infinity"

SERVICE_READ_PORT = "read_port"
EVENT_RESPONSE = f"{DOMAIN}_response"

ATTR_CONFIG_ENTRY = "config_entry"
ATTR_PORT = "port"
ATTR_IDS = "ids"

CONNECT_TIMEOUT = 30
RESPONSE_TIMEOUT = 10
RECONNECT_DELAY = 30
STATUS_STALE_AFTER = 90
SERVICE_SET_FAN_SPEED = "set_fan_speed"
ATTR_SPEED = "speed"

SERVICE_SET_PORT_MODE = "set_port_mode"
ATTR_MODE = "mode"

SERVICE_SET_SCHEDULE = "set_schedule"
ATTR_LIGHT_ON = "light_on"
ATTR_LIGHT_OFF = "light_off"
ATTR_FORCE = "force"
