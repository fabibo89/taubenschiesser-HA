"""Constants for Taubenschiesser integration."""
from typing import Final

DOMAIN: Final = "taubenschiesser"
PLATFORMS: Final = ["sensor", "switch", "button", "binary_sensor", "camera"]

# Configuration keys
CONF_API_URL: Final = "api_url"
CONF_EMAIL: Final = "email"
CONF_PASSWORD: Final = "password"
CONF_ACCESS_TOKEN: Final = "access_token"
CONF_REFRESH_TOKEN: Final = "refresh_token"
CONF_MQTT_BROKER: Final = "mqtt_broker"
CONF_MQTT_PORT: Final = "mqtt_port"
CONF_MQTT_USERNAME: Final = "mqtt_username"
CONF_MQTT_PASSWORD: Final = "mqtt_password"


def normalize_api_url(api_url: str) -> str:
    """Strip whitespace/slash and add http:// if the scheme is missing."""
    url = (api_url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = f"http://{url}"
    return url


# Defaults
DEFAULT_MQTT_PORT: Final = 1883
DEFAULT_UPDATE_INTERVAL: Final = 30

# API endpoints
API_ENDPOINT_DEVICES: Final = "/api/devices"
API_ENDPOINT_CONTROL: Final = "/api/device-control"
API_ENDPOINT_AUTH: Final = "/api/auth/login"
API_ENDPOINT_REFRESH: Final = "/api/auth/refresh"

# MQTT topics
MQTT_TOPIC_COMMAND: Final = "taubenschiesser/{ip}"
MQTT_TOPIC_STATUS: Final = "taubenschiesser/{ip}/info"

# Device attributes
ATTR_ROTATION: Final = "rotation"
ATTR_TILT: Final = "tilt"
ATTR_MONITOR_STATUS: Final = "monitor_status"
ATTR_DEVICE_IP: Final = "device_ip"
ATTR_LAST_SEEN: Final = "last_seen"
ATTR_MOVING: Final = "moving"
ATTR_LAST_MQTT: Final = "last_mqtt"
ATTR_WIFI: Final = "wifi"
ATTR_LASER: Final = "laser"
ATTR_SHOOT_USE_LASER: Final = "shoot_use_laser"
ATTR_SHOOT_USE_AUDIO: Final = "shoot_use_audio"
ATTR_SHOOT_USE_WATER: Final = "shoot_use_water"
ATTR_SHOOT_USE_FLASH: Final = "shoot_use_flash"
ATTR_SHOOT_LASER_BLINK: Final = "shoot_laser_blink"
ATTR_WATERTANK: Final = "watertank"
ATTR_STATUS: Final = "status"
ATTR_TODAY_DETECTIONS: Final = "today_detections"
ATTR_YESTERDAY_DETECTIONS: Final = "yesterday_detections"

# Hardware monitor (persisted on device by backend)
ATTR_DYNAMIC_THRESHOLD: Final = "dynamic_threshold"
ATTR_HOLDING: Final = "holding"

# Monitor status values
MONITOR_STATUS_RUNNING: Final = "running"
MONITOR_STATUS_PAUSED: Final = "paused"
MONITOR_STATUS_STOPPED: Final = "stopped"

