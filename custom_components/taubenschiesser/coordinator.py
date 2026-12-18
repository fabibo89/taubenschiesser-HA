"""Data update coordinator for Taubenschiesser."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
from datetime import datetime, timedelta
from typing import Any

import aiohttp
import paho.mqtt.client as mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    API_ENDPOINT_DEVICES,
    API_ENDPOINT_REFRESH,
    ATTR_DEVICE_IP,
    ATTR_LAST_MQTT,
    ATTR_LAST_SEEN,
    ATTR_LASER,
    ATTR_MONITOR_STATUS,
    ATTR_MOVING,
    ATTR_ROTATION,
    ATTR_STATUS,
    ATTR_TILT,
    ATTR_WATERTANK,
    ATTR_WIFI,
    CONF_API_URL,
    CONF_ACCESS_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_MQTT_BROKER,
    CONF_MQTT_PASSWORD,
    CONF_MQTT_PORT,
    CONF_MQTT_USERNAME,
    normalize_api_url,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    MQTT_TOPIC_STATUS,
)

_LOGGER = logging.getLogger(__name__)


class TaubenschiesserDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API and MQTT."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_UPDATE_INTERVAL),
        )
        self.hass = hass
        self.entry = entry

        # Token management (kept in memory; URL/MQTT always read from entry)
        self.access_token = entry.data[CONF_ACCESS_TOKEN]
        self.refresh_token = entry.data.get(CONF_REFRESH_TOKEN)
        try:
            self.session = async_get_clientsession(hass, family=socket.AF_INET)
        except TypeError:
            self.session = async_get_clientsession(hass)

        self.mqtt_broker = entry.data.get(CONF_MQTT_BROKER)
        self.mqtt_port = entry.data.get(CONF_MQTT_PORT, 1883)
        self.mqtt_username = entry.data.get(CONF_MQTT_USERNAME)
        self.mqtt_password = entry.data.get(CONF_MQTT_PASSWORD)
        self.connection_key = self._connection_key_from_entry()
        
        self.mqtt_client: mqtt.Client | None = None
        self.devices: dict[str, dict[str, Any]] = {}
        self.device_positions: dict[str, dict[str, Any]] = {}
        self._mqtt_debounce_handle: asyncio.TimerHandle | None = None
        self._mqtt_debounce_seconds: float = 3.0
        self._token_expired_notified = False

    @property
    def api_url(self) -> str:
        """Current API URL from the config entry (picks up reconfigure without stale cache)."""
        return normalize_api_url(str(self.entry.data[CONF_API_URL]))

    @property
    def email(self) -> str | None:
        """Login email from the config entry."""
        return self.entry.data.get(CONF_EMAIL)

    @property
    def password(self) -> str | None:
        """Login password from the config entry."""
        return self.entry.data.get(CONF_PASSWORD)

    def _connection_key_from_entry(self) -> tuple:
        """Settings that require a full reload when they change."""
        return (
            normalize_api_url(str(self.entry.data.get(CONF_API_URL, ""))),
            self.entry.data.get(CONF_MQTT_BROKER),
            self.entry.data.get(CONF_MQTT_PORT),
            self.entry.data.get(CONF_MQTT_USERNAME),
            self.entry.data.get(CONF_MQTT_PASSWORD),
        )

    def connection_settings_changed(self) -> bool:
        """Return True if API URL or MQTT settings changed on the config entry."""
        return self.connection_key != self._connection_key_from_entry()

    @staticmethod
    def build_shoot_command(taubenschiesser: dict[str, Any] | None) -> dict[str, Any]:
        """Build ESP shoot payload from device taubenschiesser settings."""
        config = taubenschiesser if isinstance(taubenschiesser, dict) else {}
        duration_ms = config.get("shootingTimeMs", 500)
        try:
            duration_ms = max(0, int(duration_ms))
        except (TypeError, ValueError):
            duration_ms = 500

        use_laser = config.get("shootUseLaser", True)
        if use_laser is None:
            use_laser = True
        use_audio = bool(config.get("shootUseAudio", False))
        use_flash = bool(config.get("shootUseFlash", False))
        use_water = config.get("shootUseWater", True)
        if use_water is None:
            use_water = True

        payload: dict[str, Any] = {
            "type": "shoot",
            "duration": duration_ms,
            "useLaser": bool(use_laser),
            "useAudio": use_audio,
            "useFlash": use_flash,
            "useWater": bool(use_water),
        }

        if use_laser and config.get("shootLaserBlink"):
            blink_ms = config.get("shootLaserBlinkMs", 100)
            try:
                blink_ms = int(blink_ms)
            except (TypeError, ValueError):
                blink_ms = 100
            payload["laserBlink"] = True
            payload["laserBlinkMs"] = min(500, max(20, blink_ms))

        return payload

    def _merge_device_telemetry(self, device: dict[str, Any]) -> None:
        """Merge watertank from MQTT cache or API liveTelemetry (not persisted in MongoDB)."""
        device_ip = device.get("taubenschiesser", {}).get("ip")
        watertank = None
        if device_ip and device_ip in self.device_positions:
            pos = self.device_positions[device_ip]
            if "watertank" in pos:
                watertank = pos.get("watertank")
        live = device.get("liveTelemetry") or {}
        if watertank is None and isinstance(live, dict) and "watertank" in live:
            watertank = live.get("watertank")
        if watertank is not None:
            device[ATTR_WATERTANK] = bool(watertank)

    async def _ensure_token_valid(self) -> None:
        """Ensure access token is valid, refresh if needed."""
        if not self.access_token:
            raise UpdateFailed("Kein Access Token verfügbar")
        
        # Try a test request to check if token is still valid
        headers = {"Authorization": f"Bearer {self.access_token}"}
        try:
            async with self.session.get(
                f"{self.api_url}/api/auth/me",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=5),
            ) as response:
                if response.status == 200:
                    return  # Token is valid
                elif response.status == 401:
                    # Token expired, try refresh
                    _LOGGER.debug("Access Token abgelaufen, versuche Refresh")
                    await self._refresh_token()
        except Exception as e:
            _LOGGER.warning("Fehler beim Token-Check gegen %s: %s", self.api_url, e)
            # Try refresh anyway if we have refresh token
            if self.refresh_token:
                await self._refresh_token()

    async def _refresh_token(self) -> None:
        """Refresh access token using refresh token."""
        if not self.refresh_token:
            raise UpdateFailed("Kein Refresh Token verfügbar")
        
        try:
            async with self.session.post(
                f"{self.api_url}{API_ENDPOINT_REFRESH}",
                json={"refresh_token": self.refresh_token},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status == 200:
                    token_data = await response.json()
                    new_access_token = token_data.get("access_token")
                    new_refresh_token = token_data.get("refresh_token")
                    
                    if not new_access_token:
                        raise UpdateFailed("Kein Access Token in Refresh-Antwort erhalten")
                    
                    self.access_token = new_access_token
                    if new_refresh_token:
                        self.refresh_token = new_refresh_token
                    
                    # Update config entry with new tokens (keep current URL/MQTT)
                    new_data = dict(self.entry.data)
                    new_data[CONF_ACCESS_TOKEN] = self.access_token
                    if new_refresh_token:
                        new_data[CONF_REFRESH_TOKEN] = self.refresh_token

                    self.hass.config_entries.async_update_entry(self.entry, data=new_data)
                    
                    _LOGGER.debug("Token erfolgreich aktualisiert")
                    
                    # Dismiss notification if shown
                    if self._token_expired_notified:
                        self.hass.async_create_task(
                            self.hass.services.async_call(
                                "persistent_notification",
                                "dismiss",
                                {"notification_id": f"{DOMAIN}_token_expired"},
                            )
                        )
                        self._token_expired_notified = False
                else:
                    error_text = await response.text()
                    
                    # Check if refresh token expired - try re-authentication
                    if response.status == 401 and "Refresh token expired" in error_text:
                        _LOGGER.warning("Refresh Token abgelaufen, versuche automatische Re-Authentifizierung...")
                        try:
                            await self._reauthenticate()
                            return  # Successfully re-authenticated
                        except Exception as reauth_err:
                            _LOGGER.error("Re-Authentifizierung fehlgeschlagen: %s", reauth_err)
                            raise UpdateFailed(
                                f"Refresh Token abgelaufen und Re-Authentifizierung fehlgeschlagen: {reauth_err}"
                            )
                    
                    raise UpdateFailed(f"Token-Refresh fehlgeschlagen: HTTP {response.status} - {error_text}")
        except aiohttp.ClientError as e:
            _LOGGER.error("Fehler beim Token-Refresh: %s", e)
            raise UpdateFailed(f"Token-Refresh fehlgeschlagen: {e}")
        except Exception as e:
            _LOGGER.error("Fehler beim Token-Refresh: %s", e)
            raise UpdateFailed(f"Token-Refresh fehlgeschlagen: {e}")

    def _show_token_expired_notification(self) -> None:
        """Show persistent notification about expired token."""
        if not self._token_expired_notified:
            # Use service call instead of direct import
            self.hass.async_create_task(
                self.hass.services.async_call(
                    "persistent_notification",
                    "create",
                    {
                        "title": "🔑 Taubenschiesser: Token abgelaufen",
                        "message": (
                            "Dein Access Token ist abgelaufen.\n\n"
                            "**Automatische Erneuerung:**\n"
                            "Die Integration versucht automatisch, den Token zu erneuern. "
                            "Falls dies fehlschlägt, bitte die Integration neu konfigurieren.\n\n"
                            "Gehe zu: Einstellungen → Geräte & Dienste → Taubenschiesser → Konfigurieren"
                        ),
                        "notification_id": f"{DOMAIN}_token_expired",
                    },
                )
            )
            self._token_expired_notified = True
            _LOGGER.error(
                "Access Token ist abgelaufen. Versuche automatische Erneuerung..."
            )

    async def _reauthenticate(self) -> None:
        """Re-authenticate using email and password when refresh token expired."""
        if not self.email or not self.password:
            raise UpdateFailed(
                "Refresh Token abgelaufen und keine Anmeldedaten gespeichert. "
                "Bitte Integration neu konfigurieren."
            )
        
        try:
            # Import validate_login from config_flow
            from .config_flow import validate_login
            
            _LOGGER.info("Starte Re-Authentifizierung mit E-Mail: %s", self.email)
            tokens = await validate_login(self.api_url, self.email, self.password)
            
            self.access_token = tokens["access_token"]
            self.refresh_token = tokens.get("refresh_token", "")
            
            # Update config entry with new tokens (keep current URL/MQTT)
            new_data = dict(self.entry.data)
            new_data[CONF_ACCESS_TOKEN] = self.access_token
            if self.refresh_token:
                new_data[CONF_REFRESH_TOKEN] = self.refresh_token

            self.hass.config_entries.async_update_entry(self.entry, data=new_data)
            
            _LOGGER.info("Erfolgreich neu authentifiziert")
            
            # Dismiss notification if shown
            if self._token_expired_notified:
                self.hass.async_create_task(
                    self.hass.services.async_call(
                        "persistent_notification",
                        "dismiss",
                        {"notification_id": f"{DOMAIN}_token_expired"},
                    )
                )
                self._token_expired_notified = False
            
        except Exception as e:
            _LOGGER.error("Re-Authentifizierung fehlgeschlagen: %s", e)
            raise UpdateFailed(f"Re-Authentifizierung fehlgeschlagen: {e}")

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from API."""
        try:
            # Pick up tokens written by reconfigure if this coordinator was not reloaded yet
            self.access_token = self.entry.data.get(CONF_ACCESS_TOKEN, self.access_token)
            self.refresh_token = self.entry.data.get(CONF_REFRESH_TOKEN, self.refresh_token)

            # Ensure token is valid (will refresh if needed)
            if self.refresh_token:
                await self._ensure_token_valid()
            
            headers = {"Authorization": f"Bearer {self.access_token}"}
            async with self.session.get(
                f"{self.api_url}{API_ENDPOINT_DEVICES}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status == 200:
                    # Reset notification flag on successful request
                    if self._token_expired_notified:
                        self.hass.async_create_task(
                            self.hass.services.async_call(
                                "persistent_notification",
                                "dismiss",
                                {"notification_id": f"{DOMAIN}_token_expired"},
                            )
                        )
                        self._token_expired_notified = False
                    
                    devices = await response.json()
                    self.devices = {device["_id"]: device for device in devices}
                    
                    # Merge with MQTT position data
                    for device_id, device in self.devices.items():
                        device_ip = device.get("taubenschiesser", {}).get("ip")
                        if device_ip and device_ip in self.device_positions:
                            pos_data = self.device_positions[device_ip]
                            device[ATTR_ROTATION] = pos_data.get("rot", 0)
                            device[ATTR_TILT] = pos_data.get("tilt", 0)
                            device[ATTR_MOVING] = pos_data.get("moving", False)
                            # Extract timeMQTT if available
                            if "timeMQTT" in pos_data:
                                device[ATTR_LAST_MQTT] = pos_data.get("timeMQTT")
                            if "wifi" in pos_data:
                                device[ATTR_WIFI] = pos_data.get("wifi")
                        else:
                            device[ATTR_ROTATION] = 0
                            device[ATTR_TILT] = 0
                            device[ATTR_MOVING] = False
                        self._merge_device_telemetry(device)
                        
                        # Set status - use overall status from device, or calculate from taubenschiesserStatus/cameraStatus
                        device[ATTR_STATUS] = device.get("status", "unknown")
                        if device[ATTR_STATUS] == "unknown" or not device.get("status"):
                            # Calculate status from component statuses
                            taubenschiesser_status = device.get("taubenschiesserStatus", "offline")
                            camera_status = device.get("cameraStatus", "offline")
                            if taubenschiesser_status == "online" and camera_status == "online":
                                device[ATTR_STATUS] = "online"
                            elif taubenschiesser_status == "error" or camera_status == "error":
                                device[ATTR_STATUS] = "error"
                            elif taubenschiesser_status == "maintenance" or camera_status == "maintenance":
                                device[ATTR_STATUS] = "maintenance"
                            else:
                                device[ATTR_STATUS] = "offline"
                    
                    # Subscribe to new devices if MQTT is connected
                    if self.mqtt_client and self.mqtt_client.is_connected():
                        await self.hass.async_add_executor_job(
                            self._subscribe_to_devices, self.mqtt_client
                        )
                    
                    return {"devices": self.devices}
                elif response.status == 401:
                    # Token expired or invalid
                    error_text = await response.text()
                    
                    # Try to refresh if we have refresh token
                    if self.refresh_token:
                        try:
                            self._show_token_expired_notification()
                            await self._refresh_token()
                            # Retry request with new token
                            headers = {"Authorization": f"Bearer {self.access_token}"}
                            async with self.session.get(
                                f"{self.api_url}{API_ENDPOINT_DEVICES}",
                                headers=headers,
                                timeout=aiohttp.ClientTimeout(total=10),
                            ) as retry_response:
                                if retry_response.status == 200:
                                    devices = await retry_response.json()
                                    self.devices = {device["_id"]: device for device in devices}
                                    
                                    # Merge with MQTT position data
                                    for device_id, device in self.devices.items():
                                        device_ip = device.get("taubenschiesser", {}).get("ip")
                                        if device_ip and device_ip in self.device_positions:
                                            pos_data = self.device_positions[device_ip]
                                            device[ATTR_ROTATION] = pos_data.get("rot", 0)
                                            device[ATTR_TILT] = pos_data.get("tilt", 0)
                                            device[ATTR_MOVING] = pos_data.get("moving", False)
                                            # Extract timeMQTT if available
                                            if "timeMQTT" in pos_data:
                                                device[ATTR_LAST_MQTT] = pos_data.get("timeMQTT")
                                            if "wifi" in pos_data:
                                                device[ATTR_WIFI] = pos_data.get("wifi")
                                        else:
                                            device[ATTR_ROTATION] = 0
                                            device[ATTR_TILT] = 0
                                            device[ATTR_MOVING] = False
                                        self._merge_device_telemetry(device)
                                        
                                        # Set status
                                        device[ATTR_STATUS] = device.get("status", "unknown")
                                        if device[ATTR_STATUS] == "unknown" or not device.get("status"):
                                            taubenschiesser_status = device.get("taubenschiesserStatus", "offline")
                                            camera_status = device.get("cameraStatus", "offline")
                                            if taubenschiesser_status == "online" and camera_status == "online":
                                                device[ATTR_STATUS] = "online"
                                            elif taubenschiesser_status == "error" or camera_status == "error":
                                                device[ATTR_STATUS] = "error"
                                            elif taubenschiesser_status == "maintenance" or camera_status == "maintenance":
                                                device[ATTR_STATUS] = "maintenance"
                                            else:
                                                device[ATTR_STATUS] = "offline"
                                    
                                    return {"devices": self.devices}
                                else:
                                    raise UpdateFailed(
                                        f"API-Fehler nach Token-Refresh (Status {retry_response.status})"
                                    )
                        except Exception as refresh_err:
                            _LOGGER.error("Fehler beim Token-Refresh: %s", refresh_err)
                            raise UpdateFailed(
                                "API Token ist abgelaufen und konnte nicht erneuert werden. "
                                "Bitte konfiguriere die Integration neu."
                            )
                    else:
                        self._show_token_expired_notification()
                        raise UpdateFailed(
                            "API Token ist abgelaufen. Bitte konfiguriere die Integration neu."
                        )
                else:
                    error_text = await response.text()
                    raise UpdateFailed(
                        f"API-Fehler (Status {response.status}): {error_text}"
                    )
        except aiohttp.ClientError as err:
            _LOGGER.error(
                "Netzwerkfehler bei API-Verbindung zu %s: %s",
                self.api_url,
                err,
            )
            raise UpdateFailed(
                f"Netzwerkfehler bei API-Verbindung ({self.api_url}): {err}"
            ) from err

    async def async_config_entry_first_refresh(self) -> None:
        """Refresh data for the first time and setup MQTT if configured."""
        await super().async_config_entry_first_refresh()

        if self.mqtt_broker:
            try:
                await self._setup_mqtt()
            except Exception as err:
                _LOGGER.error(
                    "MQTT broker %s:%s not reachable (%s). "
                    "Integration continues without live updates — "
                    "fix the broker under Neu konfigurieren or leave MQTT empty.",
                    self.mqtt_broker,
                    self.mqtt_port,
                    err,
                )
                await self._teardown_mqtt()

    async def _teardown_mqtt(self) -> None:
        """Drop a half-open MQTT client so setup can continue."""
        client = self.mqtt_client
        self.mqtt_client = None
        if client is None:
            return
        try:
            await self.hass.async_add_executor_job(client.loop_stop)
        except Exception:
            pass
        try:
            await self.hass.async_add_executor_job(client.disconnect)
        except Exception:
            pass

    def _schedule_mqtt_debounced_update(self) -> None:
        """Schedule a single coordinator update after a quiet period (debounce)."""
        if self._mqtt_debounce_handle is not None:
            self._mqtt_debounce_handle.cancel()
        self._mqtt_debounce_handle = self.hass.loop.call_later(
            self._mqtt_debounce_seconds,
            self._mqtt_debounce_flush,
        )

    def _mqtt_debounce_flush(self) -> None:
        """Run after debounce delay; notify entities of MQTT data."""
        self._mqtt_debounce_handle = None
        self.hass.async_create_task(self._async_mqtt_flush())

    async def _async_mqtt_flush(self) -> None:
        """Push current device data to coordinator (called after debounce)."""
        await self.async_set_updated_data({"devices": self.devices})

    def _subscribe_to_devices(self, client: mqtt.Client) -> None:
        """Subscribe to MQTT topics for all devices."""
        for device in self.devices.values():
            device_ip = device.get("taubenschiesser", {}).get("ip")
            if device_ip:
                topic = MQTT_TOPIC_STATUS.format(ip=device_ip)
                client.subscribe(topic)
                _LOGGER.info("Subscribed to %s", topic)

    async def _setup_mqtt(self) -> None:
        """Setup MQTT connection for real-time updates."""
        if self.mqtt_client:
            return

        def on_connect(client, userdata, flags, rc):
            if rc == 0:
                _LOGGER.info("MQTT connected")
                # Subscribe to all device status topics
                self._subscribe_to_devices(client)
            else:
                _LOGGER.error("MQTT connection failed with code %s", rc)

        def on_message(client, userdata, msg):
            try:
                payload = json.loads(msg.payload.decode())
                topic_parts = msg.topic.split("/")
                if len(topic_parts) >= 2:
                    device_ip = topic_parts[1]
                    
                    # Update position data - extract timeMQTT and wifi if available
                    position_data = {
                        "rot": payload.get("Rot", 0),
                        "tilt": payload.get("Tilt", 0),
                        "moving": payload.get("moving", False),
                        "watertank": payload.get("watertank", True),
                        "cam": payload.get("Cam", False),
                        "laser": payload.get("laser", False),
                    }
                    # Extract timeMQTT if present
                    if "timeMQTT" in payload:
                        position_data["timeMQTT"] = payload.get("timeMQTT")
                    if "wifi" in payload:
                        position_data["wifi"] = payload.get("wifi")
                    
                    self.device_positions[device_ip] = position_data
                    
                    # Update device data if we have it
                    for device_id, device in self.devices.items():
                        if device.get("taubenschiesser", {}).get("ip") == device_ip:
                            device[ATTR_ROTATION] = payload.get("Rot", 0)
                            device[ATTR_TILT] = payload.get("Tilt", 0)
                            device[ATTR_MOVING] = payload.get("moving", False)
                            device[ATTR_LASER] = payload.get("laser", False)
                            # Update timeMQTT if available
                            if "timeMQTT" in payload:
                                device[ATTR_LAST_MQTT] = payload.get("timeMQTT")
                            if "wifi" in payload:
                                device[ATTR_WIFI] = payload.get("wifi")
                            self._merge_device_telemetry(device)
                            break
                    
                    # Debounce: notify HA only after a short quiet period (so API refresh can run)
                    self.hass.loop.call_soon_threadsafe(
                        self._schedule_mqtt_debounced_update
                    )
            except Exception as err:
                _LOGGER.error("Error processing MQTT message: %s", err)

        def on_disconnect(client, userdata, rc):
            _LOGGER.warning("MQTT disconnected with code %s", rc)

        self.mqtt_client = mqtt.Client()
        if self.mqtt_username:
            self.mqtt_client.username_pw_set(self.mqtt_username, self.mqtt_password)
        
        self.mqtt_client.on_connect = on_connect
        self.mqtt_client.on_message = on_message
        self.mqtt_client.on_disconnect = on_disconnect

        # Connect in executor to avoid blocking
        await self.hass.async_add_executor_job(
            self.mqtt_client.connect, self.mqtt_broker, self.mqtt_port, 60
        )
        self.mqtt_client.loop_start()
        _LOGGER.info("MQTT client started")
        
        # Subscribe to devices after initial data load
        if self.devices:
            await self.hass.async_add_executor_job(
                self._subscribe_to_devices, self.mqtt_client
            )

    async def async_shutdown(self) -> None:
        """Shutdown coordinator and MQTT connection."""
        if self._mqtt_debounce_handle is not None:
            self._mqtt_debounce_handle.cancel()
            self._mqtt_debounce_handle = None
        if self.mqtt_client:
            self.mqtt_client.loop_stop()
            self.mqtt_client.disconnect()
            self.mqtt_client = None

    async def send_mqtt_command(self, device_ip: str, command: dict[str, Any]) -> None:
        """Send MQTT command to device."""
        if not self.mqtt_client or not self.mqtt_client.is_connected():
            raise Exception("MQTT client not connected")
        
        topic = f"taubenschiesser/{device_ip}"
        payload = json.dumps(command)
        
        def publish():
            result = self.mqtt_client.publish(topic, payload)
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                raise Exception(f"MQTT publish failed: {result.rc}")
        
        await self.hass.async_add_executor_job(publish)
        _LOGGER.info("Sent MQTT command to %s: %s", topic, payload)

    async def send_api_command(self, device_id: str, action: str) -> None:
        """Send command via API."""
        # Ensure token is valid
        if self.refresh_token:
            await self._ensure_token_valid()
        
        headers = {"Authorization": f"Bearer {self.access_token}"}
        try:
            async with self.session.post(
                f"{self.api_url}/api/device-control/{device_id}/control",
                headers=headers,
                json={"action": action},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status == 401:
                    # Try refresh if we have refresh token
                    if self.refresh_token:
                        await self._refresh_token()
                        headers = {"Authorization": f"Bearer {self.access_token}"}
                        async with self.session.post(
                            f"{self.api_url}/api/device-control/{device_id}/control",
                            headers=headers,
                            json={"action": action},
                            timeout=aiohttp.ClientTimeout(total=10),
                        ) as retry_response:
                            if retry_response.status != 200:
                                error_text = await retry_response.text()
                                raise Exception(
                                    f"API-Befehl fehlgeschlagen (Status {retry_response.status}): {error_text}"
                                )
                    else:
                        raise Exception(
                            "API Token ist abgelaufen. Bitte konfiguriere die Integration neu."
                        )
                elif response.status != 200:
                    error_text = await response.text()
                    raise Exception(
                        f"API-Befehl fehlgeschlagen (Status {response.status}): {error_text}"
                    )
        except aiohttp.ClientError as err:
            raise Exception(f"Netzwerkfehler beim Senden des Befehls: {err}") from err

    async def send_api_start_pause(self, device_id: str, action: str) -> None:
        """Send start/pause command via API."""
        # Ensure token is valid
        if self.refresh_token:
            await self._ensure_token_valid()
        
        headers = {"Authorization": f"Bearer {self.access_token}"}
        try:
            async with self.session.post(
                f"{self.api_url}/api/device-control/{device_id}/{action}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status == 401:
                    # Try refresh if we have refresh token
                    if self.refresh_token:
                        await self._refresh_token()
                        headers = {"Authorization": f"Bearer {self.access_token}"}
                        async with self.session.post(
                            f"{self.api_url}/api/device-control/{device_id}/{action}",
                            headers=headers,
                            timeout=aiohttp.ClientTimeout(total=10),
                        ) as retry_response:
                            if retry_response.status != 200:
                                error_text = await retry_response.text()
                                raise Exception(
                                    f"API-Befehl fehlgeschlagen (Status {retry_response.status}): {error_text}"
                                )
                    else:
                        raise Exception(
                            "API Token ist abgelaufen. Bitte konfiguriere die Integration neu."
                        )
                elif response.status != 200:
                    error_text = await response.text()
                    raise Exception(
                        f"API-Befehl fehlgeschlagen (Status {response.status}): {error_text}"
                    )
        except aiohttp.ClientError as err:
            raise Exception(f"Netzwerkfehler beim Senden des Befehls: {err}") from err

    async def send_api_arm(self, device_id: str, armed: bool) -> None:
        """Set monitor armed state via API (shoot on detection vs. save only)."""
        if self.refresh_token:
            await self._ensure_token_valid()

        headers = {"Authorization": f"Bearer {self.access_token}"}
        payload = {"armed": armed}
        try:
            async with self.session.patch(
                f"{self.api_url}/api/device-control/{device_id}/arm",
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status == 401:
                    if self.refresh_token:
                        await self._refresh_token()
                        headers = {"Authorization": f"Bearer {self.access_token}"}
                        async with self.session.patch(
                            f"{self.api_url}/api/device-control/{device_id}/arm",
                            headers=headers,
                            json=payload,
                            timeout=aiohttp.ClientTimeout(total=10),
                        ) as retry_response:
                            if retry_response.status != 200:
                                error_text = await retry_response.text()
                                raise Exception(
                                    f"API armed fehlgeschlagen (Status {retry_response.status}): {error_text}"
                                )
                    else:
                        raise Exception(
                            "API Token ist abgelaufen. Bitte konfiguriere die Integration neu."
                        )
                elif response.status != 200:
                    error_text = await response.text()
                    raise Exception(
                        f"API armed fehlgeschlagen (Status {response.status}): {error_text}"
                    )
        except aiohttp.ClientError as err:
            raise Exception(f"Netzwerkfehler beim Setzen von armed: {err}") from err

    async def send_api_update_taubenschiesser(
        self, device_id: str, fields: dict[str, Any]
    ) -> None:
        """Update taubenschiesser settings on a device via API."""
        if self.refresh_token:
            await self._ensure_token_valid()

        headers = {"Authorization": f"Bearer {self.access_token}"}
        payload = {"taubenschiesser": fields}
        try:
            async with self.session.put(
                f"{self.api_url}/api/devices/{device_id}",
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status == 401:
                    if self.refresh_token:
                        await self._refresh_token()
                        headers = {"Authorization": f"Bearer {self.access_token}"}
                        async with self.session.put(
                            f"{self.api_url}/api/devices/{device_id}",
                            headers=headers,
                            json=payload,
                            timeout=aiohttp.ClientTimeout(total=10),
                        ) as retry_response:
                            if retry_response.status != 200:
                                error_text = await retry_response.text()
                                raise Exception(
                                    f"API Geräte-Update fehlgeschlagen (Status {retry_response.status}): {error_text}"
                                )
                    else:
                        raise Exception(
                            "API Token ist abgelaufen. Bitte konfiguriere die Integration neu."
                        )
                elif response.status != 200:
                    error_text = await response.text()
                    raise Exception(
                        f"API Geräte-Update fehlgeschlagen (Status {response.status}): {error_text}"
                    )
        except aiohttp.ClientError as err:
            raise Exception(f"Netzwerkfehler beim Geräte-Update: {err}") from err

        if device_id in self.devices:
            current = self.devices[device_id].get("taubenschiesser", {})
            self.devices[device_id]["taubenschiesser"] = {**current, **fields}

    async def send_esp_device_config(
        self,
        device_ip: str,
        use_laser_on_shoot: bool | None = None,
        use_audio_on_shoot: bool | None = None,
        use_water_on_shoot: bool | None = None,
        use_flash_on_shoot: bool | None = None,
    ) -> None:
        """Sync persisted shoot settings to ESP via MQTT config command."""
        command: dict[str, Any] = {"type": "config"}
        if use_laser_on_shoot is not None:
            command["useLaserOnShoot"] = use_laser_on_shoot
        if use_audio_on_shoot is not None:
            command["useAudioOnShoot"] = use_audio_on_shoot
        if use_water_on_shoot is not None:
            command["useWaterOnShoot"] = use_water_on_shoot
        if use_flash_on_shoot is not None:
            command["useFlashOnShoot"] = use_flash_on_shoot
        if len(command) == 1:
            return
        await self.send_mqtt_command(device_ip, command)

    async def async_fetch_camera_jpeg(
        self, device_id: str, camera_id: str | None
    ) -> bytes | None:
        """Fetch a JPEG still via the backend snapshot API (master or slave)."""
        if self.refresh_token:
            await self._ensure_token_valid()
        params: dict[str, str] = {}
        if camera_id:
            params["cameraId"] = camera_id
        headers = {"Authorization": f"Bearer {self.access_token}"}
        try:
            async with self.session.get(
                f"{self.api_url}/api/device-image/{device_id}",
                headers=headers,
                params=params,
                timeout=aiohttp.ClientTimeout(total=25),
            ) as response:
                if response.status != 200:
                    body = await response.text()
                    _LOGGER.warning(
                        "Camera snapshot failed for %s cameraId=%s: HTTP %s %s",
                        device_id,
                        camera_id,
                        response.status,
                        body[:200],
                    )
                    return None
                content_type = (response.headers.get("Content-Type") or "").lower()
                data = await response.read()
                if "json" in content_type:
                    _LOGGER.warning(
                        "Camera snapshot returned JSON for %s cameraId=%s",
                        device_id,
                        camera_id,
                    )
                    return None
                return data
        except aiohttp.ClientError as err:
            _LOGGER.warning(
                "Camera snapshot network error for %s cameraId=%s: %s",
                device_id,
                camera_id,
                err,
            )
            return None
