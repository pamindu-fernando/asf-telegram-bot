"""Thin client for the ArchiSteamFarm IPC API.

Docs: https://github.com/JustArchiNET/ArchiSteamFarm/wiki/IPC
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

import requests

LOG = logging.getLogger(__name__)


class ASFError(RuntimeError):
    """Base class for ASF IPC failures."""


class ASFUnreachable(ASFError):
    """ASF IPC could not be reached (container down, wrong host/port)."""


class ASFAuthError(ASFError):
    """IPC password is missing or wrong (401/403)."""


class ASFClient:
    """Minimal, dependency-light wrapper around the ASF HTTP API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:1242",
        password: Optional[str] = None,
        timeout: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.password = password
        self.timeout = timeout
        self._session = requests.Session()

    # ---------------------------------------------------------------- plumbing

    @property
    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.password:
            headers["Authentication"] = self.password
        return headers

    def _request(self, method: str, path: str, payload: Optional[dict] = None) -> Any:
        url = f"{self.base_url}/Api/{path.lstrip('/')}"
        try:
            response = self._session.request(
                method, url, headers=self._headers, json=payload, timeout=self.timeout
            )
        except requests.RequestException as exc:
            raise ASFUnreachable(f"{self.base_url}: {exc}") from exc

        if response.status_code in (401, 403):
            raise ASFAuthError("IPC rejected the request (check ASF_IPC_PASSWORD)")
        if response.status_code >= 400:
            raise ASFError(f"HTTP {response.status_code}: {response.text[:200]}")

        try:
            return response.json()
        except ValueError as exc:
            raise ASFError("ASF returned a non-JSON response") from exc

    # ----------------------------------------------------------------- queries

    def asf_info(self) -> Dict[str, Any]:
        """Global ASF info (version, memory usage, config)."""
        return self._request("GET", "ASF")["Result"]

    def bots(self) -> Dict[str, Dict[str, Any]]:
        """All bots keyed by name. `ASF` is ASF's "all bots" keyword."""
        return self._request("GET", "Bot/ASF")["Result"]

    def bot(self, name: str) -> Dict[str, Any]:
        """Single bot, including its live state and BotConfig."""
        result = self._request("GET", f"Bot/{name}")["Result"]
        if name not in result:
            raise ASFError(f"bot {name!r} not found")
        return result[name]

    def bot_config(self, name: str) -> Dict[str, Any]:
        return self.bot(name)["BotConfig"]

    def command(self, command: str) -> Dict[str, Any]:
        """Run a regular ASF command, e.g. `status steam_helper`."""
        return self._request("POST", "Command", {"Command": command})

    def idle_games(self, name: str) -> List[int]:
        return list(self.bot_config(name).get("GamesPlayedWhileIdle") or [])

    # --------------------------------------------------------------- mutations

    def update_bot_config(self, name: str, config: Dict[str, Any]) -> Dict[str, Any]:
        """Write a full bot config back.

        ASF expects the `BotConfig` wrapper. Always send the whole object you
        got from :meth:`bot_config` (with your edits applied) instead of a
        partial payload, so unrelated properties such as `Enabled` survive.
        """
        return self._request("POST", f"Bot/{name}", {"BotConfig": config})

    def set_idle_games(self, name: str, games: List[int]) -> List[int]:
        """Replace GamesPlayedWhileIdle, preserving the rest of the config.

        Writing a bot config makes ASF restart the bot, so the caller may want
        to call :meth:`wait_online` afterwards.
        """
        config = self.bot_config(name)
        config["GamesPlayedWhileIdle"] = games
        self.update_bot_config(name, config)
        return games

    def wait_online(self, name: str, timeout: float = 30.0, interval: float = 2.0) -> bool:
        """Poll until the bot reports a Steam connection, or the timeout hits."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.bot(name).get("IsConnectedAndLoggedOn"):
                    return True
            except ASFError:
                pass
            time.sleep(interval)
        return False
