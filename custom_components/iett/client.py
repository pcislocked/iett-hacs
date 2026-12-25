"""Standalone asynchronous client for İETT, NTCAPI, and İBB services.

Handles direct SOAP, REST, and OAuth2 calls with in-memory caching and
fault-tolerant parsing. No external middleware required.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, cast
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

import aiohttp
from bs4 import BeautifulSoup

from .const import (
    ANNOUNCEMENT_RAM_CACHE_TTL,
    FLEET_RAM_CACHE_TTL,
    IETT_REST_BASE,
    IETT_SOAP_BASE,
    NTC_CLIENT_ID,
    NTC_CLIENT_SECRET,
    NTC_SCOPE,
    NTC_SERVICE_URL,
    NTC_TOKEN_URL,
    NTC_YBS_PASS,
    NTC_YBS_USER,
    SCHEDULE_RAM_CACHE_TTL,
    TKM_TRAFFIC_INDEX_URL,
)
from .models import (
    Amenities,
    Announcement,
    Arrival,
    BusPosition,
    RootStatus,
    RouteSearchResult,
    ScheduledDeparture,
    StopMetadata,
    _parse_amenity,
)
from .normalizers import (
    clean_destination,
    extract_depar_code,
    normalize_kapino,
    normalize_plate,
    parse_son_konum,
    parse_ybs_timestamp_pair,
)

_LOGGER = logging.getLogger(__name__)

SOAP_THROTTLE_BACKOFF_SECONDS: float = 120.0
MAX_PLATE_CACHE: int = 5000
PLATE_CACHE_POS_TTL: float = 86400.0
PLATE_CACHE_NEG_TTL: float = 900.0
MAX_ROUTE_STOPS_CACHE: int = 100
ROUTE_STOPS_CACHE_TTL: float = 86400.0

_TEMPURI = "http://tempuri.org/"
_SOAP_ENV = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
    ' xmlns:xsd="http://www.w3.org/2001/XMLSchema"'
    ' xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
    "<soap:Body>{body}</soap:Body></soap:Envelope>"
)


@dataclass(slots=True)
class _CachedRouteStops:
    """Cached route stop topology and true-depar classification for a route."""

    cached_mono: float
    hat_id: int | None
    by_durak_id: dict[int, tuple[str, str]]
    by_variant_seq: dict[tuple[str, int], tuple[str, str]]
    by_dir_canonical_seq: dict[tuple[str, int], tuple[str, str]]
    true_depar_by_variant: dict[str, bool]


def _extract_soap_json_sync(xml_text: str, result_tag: str) -> list[dict[str, Any]]:
    """Extract and JSON-parse payload embedded inside SOAP XML (sync helper)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    el = root.find(f".//{{{_TEMPURI}}}{result_tag}")
    if el is None or not el.text:
        return []
    try:
        data = json.loads(el.text)
    except json.JSONDecodeError:
        return []
    return cast(list[dict[str, Any]], data) if isinstance(data, list) else []


def _parse_station_detail_html(html: str) -> dict[str, Any]:
    """Parse StationDetail HTML in a worker thread."""
    soup = BeautifulSoup(html, "html.parser")
    info: dict[str, Any] = {"district": None, "stop_type": None, "smart_stop": None}
    tab = soup.find(id="info")
    if tab:
        for item in tab.find_all("div", class_="station-item"):
            b_tag, p_tag = item.find("b"), item.find("p")
            if b_tag and p_tag:
                k, v = b_tag.get_text(strip=True), p_tag.get_text(strip=True)
                if "İlçe" in k:
                    info["district"] = v
                elif "Fiziki Durum" in k:
                    info["stop_type"] = v
                elif "Akıllı Durak" in k:
                    info["smart_stop"] = v == "VAR"
    return info


def _parse_routes_at_stop_html(html: str) -> list[str]:
    """Parse GetRouteByStation HTML in a worker thread."""
    soup = BeautifulSoup(html, "html.parser")
    return sorted(
        {
            span.text.strip().upper()
            for item in soup.select("div.line-item")
            for span in item.select("a > span:first-child")
            if span.text.strip()
        }
    )


def _parse_stop_arrivals_html(html: str) -> list[Arrival]:
    """Parse GetStationInfo HTML arrivals in a worker thread."""
    soup = BeautifulSoup(html, "html.parser")
    arrivals: list[Arrival] = []
    for item in soup.select("div.line-item div.content:not(.content-header)"):
        route_el = item.select_one("span")
        b = item.select_one("b")
        p = item.select_one("p")
        if not route_el or not b or not p:
            continue
        route_code = route_el.text.strip().upper()
        eta_m = re.search(r"(\d+)\s*dk", b.text)
        eta_min = int(eta_m.group(1)) if eta_m else None
        kapi_m = re.search(r"\b[A-Z]+-?\d+\b", item.get_text(" ", strip=True))
        raw_dest = p.text.replace(b.text, "").strip()
        arrivals.append(
            Arrival(
                route_code=route_code,
                destination=clean_destination(raw_dest, route_code),
                eta_minutes=eta_min,
                eta_raw=b.text.strip(),
                kapino=normalize_kapino(kapi_m.group(0)) if kapi_m else None,
                data_source="iett_html",
            )
        )
    return arrivals


def _parse_prediction_type(raw: Any) -> str | None:
    """Normalize upstream YBS prediction type flag (1 -> 'live', 0 -> 'scheduled')."""
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).strip().lower()
    if s in ("1", "live"):
        return "live"
    if s in ("0", "scheduled"):
        return "scheduled"
    return None


def _parse_fleet_records(xml_text: str) -> dict[str, BusPosition]:
    """Parse massive SOAP XML envelope containing fleet positions in a worker thread.

    Offloaded via asyncio.to_thread to prevent event loop starvation when
    decoding 2-3 MB XML and 1.5 MB embedded JSON with ~7,000 buses.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    el = root.find(f".//{{{_TEMPURI}}}GetFiloAracKonum_jsonResult")
    if el is None or not el.text:
        return {}
    try:
        data = json.loads(el.text)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, list):
        return {}

    result: dict[str, BusPosition] = {}
    for r in data:
        kapi = normalize_kapino(r.get("KapiNo"))
        if not kapi:
            continue
        speed_raw = next(
            (r[k] for k in ("Hiz", "H\u0131z", "HIZ", "hiz", "h\u0131z") if k in r),
            None,
        )
        speed = int(float(speed_raw)) if speed_raw is not None else None
        try:
            lat = float(r.get("Enlem", 0.0))
            lon = float(r.get("Boylam", 0.0))
        except (ValueError, TypeError):
            lat, lon = 0.0, 0.0

        result[kapi] = BusPosition(
            kapino=kapi,
            plate=normalize_plate(r.get("Plaka")),
            latitude=lat if lat != 0.0 else None,
            longitude=lon if lon != 0.0 else None,
            speed=speed,
            operator=r.get("Operator"),
            last_seen=r.get("Saat", ""),
            route_code=(r.get("HatKodu") or r.get("HATKODU") or r.get("hatkodu") or None),
        )
    return result


class IettApiError(Exception):
    """Raised when an IETT, NTCAPI, or IBB service call fails."""


class IettClient:
    """Main client communicating directly with official upstream endpoints."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

        # Locks must be created inside instance to prevent cross-loop errors in pytest
        self._token_lock = asyncio.Lock()
        self._fleet_lock = asyncio.Lock()

        # In-memory caches (RAM only — never written to SQLite)
        self._token: str | None = None
        self._token_expiry: float = 0.0

        self._soap_backoff_until_mono: float = 0.0

        self._fleet_by_kapino: dict[str, BusPosition] = {}
        self._fleet_updated_mono: float = 0.0
        self._fleet_last_full_mono: float = 0.0
        self._fleet_last_harvest_mono: float = 0.0
        self._fleet_is_full_snapshot: bool = False

        self._plate_by_kapino: OrderedDict[str, tuple[str | None, float]] = OrderedDict()
        self._route_stops_cache: OrderedDict[str, _CachedRouteStops] = OrderedDict()

        self._schedule_cache: dict[str, tuple[float, list[ScheduledDeparture]]] = {}
        self._announcements_cache: tuple[float, list[Announcement]] | None = None
        self._announcements_degraded: bool = False
        self._stop_metadata_cache: dict[str, tuple[float, StopMetadata]] = {}
        self._routes_at_stop_cache: dict[str, tuple[float, list[str]]] = {}
        self._hat_id_cache: dict[str, int | None] = {}

    # ------------------------------------------------------------------
    # Bounded Cache & Fleet Freshness Helpers
    # ------------------------------------------------------------------

    def _cache_plate(self, kapino: str, plate: str | None) -> None:
        """Store positive (24h) or negative None (15m) plate mapping in bounded LRU."""
        norm_kapi = normalize_kapino(kapino)
        if not norm_kapi:
            return
        norm_plate = normalize_plate(plate) if plate else None
        ttl = PLATE_CACHE_POS_TTL if norm_plate else PLATE_CACHE_NEG_TTL
        expires_at = time.monotonic() + ttl
        self._plate_by_kapino[norm_kapi] = (norm_plate, expires_at)
        self._plate_by_kapino.move_to_end(norm_kapi)
        while len(self._plate_by_kapino) > MAX_PLATE_CACHE:
            self._plate_by_kapino.popitem(last=False)

    def _get_cached_plate(self, kapino: str) -> tuple[bool, str | None]:
        """Return (is_fresh_hit, plate_or_none) from bounded plate cache."""
        entry = self._plate_by_kapino.get(kapino)
        if entry is None:
            return (False, None)
        plate, expires_at = entry
        if time.monotonic() >= expires_at:
            self._plate_by_kapino.pop(kapino, None)
            return (False, None)
        self._plate_by_kapino.move_to_end(kapino)
        return (True, plate)

    def _harvest_live_positions(self, positions: list[BusPosition]) -> None:
        """Merge valid live Istanbul vehicle positions into RAM fleet without full snapshot reset."""
        harvested = False
        for pos in positions:
            kapi = normalize_kapino(pos.kapino)
            if not kapi:
                continue
            lat, lon = pos.latitude, pos.longitude
            if lat is None or lon is None or not (40.5 <= lat <= 41.7 and 27.5 <= lon <= 30.2):
                continue

            existing = self._fleet_by_kapino.get(kapi)
            merged_plate = pos.plate or (existing.plate if existing else None)
            if merged_plate:
                self._cache_plate(kapi, merged_plate)

            if existing is not None:
                self._fleet_by_kapino[kapi] = BusPosition(
                    kapino=kapi,
                    plate=merged_plate,
                    latitude=lat,
                    longitude=lon,
                    speed=pos.speed if pos.speed is not None else existing.speed,
                    operator=pos.operator or existing.operator,
                    last_seen=pos.last_seen or existing.last_seen,
                    route_code=pos.route_code or existing.route_code,
                    route_name=pos.route_name or existing.route_name,
                    direction=pos.direction or existing.direction,
                    direction_letter=pos.direction_letter or existing.direction_letter,
                    nearest_stop=pos.nearest_stop or existing.nearest_stop,
                    stop_sequence=pos.stop_sequence
                    if pos.stop_sequence is not None
                    else existing.stop_sequence,
                    route_variant=pos.route_variant or existing.route_variant,
                    is_true_depar=pos.is_true_depar
                    if pos.is_true_depar is not None
                    else existing.is_true_depar,
                    last_stop_code=pos.last_stop_code or existing.last_stop_code,
                    last_stop_name=pos.last_stop_name or existing.last_stop_name,
                    last_stop_passed_at=pos.last_stop_passed_at or existing.last_stop_passed_at,
                    last_stop_passed_age_s=pos.last_stop_passed_age_s
                    if pos.last_stop_passed_age_s is not None
                    else existing.last_stop_passed_age_s,
                )
            else:
                self._fleet_by_kapino[kapi] = BusPosition(
                    kapino=kapi,
                    plate=merged_plate,
                    latitude=lat,
                    longitude=lon,
                    speed=pos.speed,
                    operator=pos.operator,
                    last_seen=pos.last_seen,
                    route_code=pos.route_code,
                    route_name=pos.route_name,
                    direction=pos.direction,
                    direction_letter=pos.direction_letter,
                    nearest_stop=pos.nearest_stop,
                    stop_sequence=pos.stop_sequence,
                    route_variant=pos.route_variant,
                    is_true_depar=pos.is_true_depar,
                    last_stop_code=pos.last_stop_code,
                    last_stop_name=pos.last_stop_name,
                    last_stop_passed_at=pos.last_stop_passed_at,
                    last_stop_passed_age_s=pos.last_stop_passed_age_s,
                )
            harvested = True

        if harvested:
            now = time.monotonic()
            self._fleet_last_harvest_mono = now
            if (
                self._fleet_last_full_mono == 0.0
                or (now - self._fleet_last_full_mono) >= FLEET_RAM_CACHE_TTL * 5
            ):
                self._fleet_is_full_snapshot = False

    def get_fleet_meta(self) -> dict[str, Any]:
        """Return RAM fleet health, freshness, SOAP backoff, and cache diagnostics."""
        now = time.monotonic()
        last_mono = max(
            self._fleet_updated_mono,
            self._fleet_last_full_mono,
            self._fleet_last_harvest_mono,
        )
        age_s = round(max(0.0, now - last_mono), 1) if last_mono > 0 else None
        backoff_rem = round(max(0.0, self._soap_backoff_until_mono - now), 1)
        return {
            "bus_count": len(self._fleet_by_kapino),
            "is_full_snapshot": self._fleet_is_full_snapshot,
            "age_seconds": age_s,
            "stale": bool(age_s is None or age_s > 1800),
            "soap_backoff_remaining_s": backoff_rem,
            "plate_cache_size": len(self._plate_by_kapino),
            "route_stops_cached_routes": len(self._route_stops_cache),
        }

    # ------------------------------------------------------------------
    # HTTP and SOAP Helpers
    # ------------------------------------------------------------------

    async def _soap_post(self, url: str, body: str, action: str) -> str:
        """Execute a SOAP POST request with shared CA Layer7 throttle backoff."""
        if time.monotonic() < self._soap_backoff_until_mono:
            raise IettApiError("SOAP gateway in rate-limit backoff")

        envelope = _SOAP_ENV.format(body=body)
        headers = {
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": action,
            "User-Agent": "HomeAssistant-IETT/2.0",
        }
        try:
            async with self._session.post(
                url,
                data=envelope.encode("utf-8"),
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                text = await resp.text()
                if resp.status == 429 or (
                    resp.status >= 500
                    and ("Policy Falsified" in text or "Rate limit exceeded" in text)
                ):
                    self._soap_backoff_until_mono = time.monotonic() + SOAP_THROTTLE_BACKOFF_SECONDS
                    raise IettApiError(f"SOAP rate limited ({resp.status})")
                if resp.status >= 400:
                    resp.raise_for_status()
                return text
        except IettApiError:
            raise
        except Exception as exc:
            raise IettApiError(f"SOAP POST to {url} failed: {exc}") from exc

    async def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        """Execute a GET request expecting JSON."""
        try:
            async with self._session.get(
                url,
                params=params,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                resp.raise_for_status()
                return await resp.json(content_type=None)
        except Exception as exc:
            raise IettApiError(f"GET JSON {url} failed: {exc}") from exc

    async def _get_text(self, url: str, params: dict[str, Any] | None = None) -> str:
        """Execute a GET request expecting HTML or plain text."""
        try:
            async with self._session.get(
                url,
                params=params,
                headers={"User-Agent": "Mozilla/5.0 (HomeAssistant; Linux x86_64)"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                resp.raise_for_status()
                return await resp.text()
        except Exception as exc:
            raise IettApiError(f"GET text {url} failed: {exc}") from exc

    def _extract_soap_json(self, xml_text: str, result_tag: str) -> list[dict[str, Any]]:
        """Extract and JSON-parse payload embedded inside SOAP XML."""
        return _extract_soap_json_sync(xml_text, result_tag)

    # ------------------------------------------------------------------
    # NTCAPI OAuth2 and Service Calls
    # ------------------------------------------------------------------

    async def _ensure_token(self, failed_token: str | None = None) -> str:
        """Fetch and cache NTCAPI Bearer token, refreshing before expiry or on 401.

        If failed_token is provided and a newer token has already been acquired
        by a concurrent request while waiting for the lock, the newer token is
        returned immediately to prevent thundering-herd re-authentication.
        """
        now = time.monotonic()
        if failed_token is None and self._token and now < self._token_expiry - 60:
            return self._token

        async with self._token_lock:
            # Re-check under lock; if another task refreshed token since failed_token was seen, reuse it
            if (
                self._token
                and now < self._token_expiry - 60
                and (failed_token is None or self._token != failed_token)
            ):
                return self._token

            payload = {
                "client_id": NTC_CLIENT_ID,
                "client_secret": NTC_CLIENT_SECRET,
                "grant_type": "client_credentials",
                "scope": NTC_SCOPE,
            }
            try:
                async with self._session.post(
                    NTC_TOKEN_URL,
                    json=payload,
                    headers={"User-Agent": "okhttp/5.0.0-alpha.11"},
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
            except Exception as exc:
                raise IettApiError(f"NTCAPI auth failed: {exc}") from exc

            token = data.get("access_token") if isinstance(data, dict) else None
            if not token:
                keys = list(data.keys()) if isinstance(data, dict) else type(data).__name__
                raise IettApiError(f"NTCAPI auth missing access_token (keys={keys})")

            expires_in = data.get("expires_in", 3600)
            self._token = token
            self._token_expiry = time.monotonic() + expires_in
            return token

    async def _ntc_call(self, alias: str, data: dict[str, Any]) -> Any:
        """Execute POST call to NTCAPI /service with automatic token refresh."""
        token = await self._ensure_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "User-Agent": "okhttp/5.0.0-alpha.11",
        }
        payload = {"alias": alias, "data": data}
        try:
            async with self._session.post(
                NTC_SERVICE_URL,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status == 401:
                    # Token expired or invalidated upstream — refresh under lock and retry once
                    token = await self._ensure_token(failed_token=token)
                    headers["Authorization"] = f"Bearer {token}"
                    async with self._session.post(
                        NTC_SERVICE_URL,
                        json=payload,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=15),
                    ) as retry_resp:
                        retry_resp.raise_for_status()
                        return await retry_resp.json()
                resp.raise_for_status()
                return await resp.json()
        except Exception as exc:
            raise IettApiError(f"NTCAPI service '{alias}' failed: {exc}") from exc

    # ------------------------------------------------------------------
    # Root Status: TKM Traffic Index and SOAP Fleet Size
    # ------------------------------------------------------------------

    async def get_traffic_indices(self) -> tuple[int, int, int]:
        """Fetch Istanbul city-wide, European, and Anatolian traffic congestion index.

        Returns (TI, TI_Av, TI_An) as integer percentages (0-100).
        """
        try:
            data = await self._get_json(TKM_TRAFFIC_INDEX_URL)
            if not isinstance(data, dict):
                return (0, 0, 0)
            overall = int(data.get("TI", 0))
            europe = int(data.get("TI_Av", 0))
            anatolia = int(data.get("TI_An", 0))
            return (overall, europe, anatolia)
        except Exception as exc:
            _LOGGER.warning("Failed to fetch TKM traffic index: %s", exc)
            raise IettApiError(f"TKM traffic index failed: {exc}") from exc

    async def ensure_fleet_fresh(self, force: bool = False) -> int:
        """Ensure RAM fleet cache is up-to-date and return active bus count.

        Never writes full fleet to database. Only updates in-memory dictionary.
        """
        now_mono = time.monotonic()
        if (
            not force
            and self._fleet_updated_mono > 0
            and (now_mono - self._fleet_updated_mono) < FLEET_RAM_CACHE_TTL
        ):
            return len(self._fleet_by_kapino)

        async with self._fleet_lock:
            now_mono = time.monotonic()
            if (
                not force
                and self._fleet_updated_mono > 0
                and (now_mono - self._fleet_updated_mono) < FLEET_RAM_CACHE_TTL
            ):
                return len(self._fleet_by_kapino)

            try:
                xml = await self._soap_post(
                    f"{IETT_SOAP_BASE}/FiloDurum/SeferGerceklesme.asmx",
                    '<GetFiloAracKonum_json xmlns="http://tempuri.org/"/>',
                    '"http://tempuri.org/GetFiloAracKonum_json"',
                )
            except Exception as exc:
                if self._fleet_by_kapino:
                    _LOGGER.warning(
                        "Fleet refresh failed; using cached fleet (%d buses): %s",
                        len(self._fleet_by_kapino),
                        exc,
                    )
                    return len(self._fleet_by_kapino)
                raise IettApiError(f"Fleet fetch failed: {exc}") from exc

            new_dict = await asyncio.to_thread(_parse_fleet_records, xml)
            now = time.monotonic()
            self._fleet_by_kapino = new_dict
            self._fleet_updated_mono = now
            self._fleet_last_full_mono = now
            self._fleet_is_full_snapshot = True
            for kapi, bus in new_dict.items():
                if bus.plate:
                    self._cache_plate(kapi, bus.plate)
            return len(self._fleet_by_kapino)

    async def get_root_status(self) -> RootStatus:
        """Fetch 4 root parameters: 3 traffic percentages + active fleet count."""
        results = await asyncio.gather(
            self.get_traffic_indices(),
            self.ensure_fleet_fresh(),
            return_exceptions=True,
        )

        traffic_res, fleet_res = results[0], results[1]
        if isinstance(traffic_res, Exception) and isinstance(fleet_res, Exception):
            raise IettApiError(f"Root status failed: traffic={traffic_res}, fleet={fleet_res}")

        if not isinstance(traffic_res, Exception):
            overall, europe, anatolia = traffic_res
        else:
            overall = europe = anatolia = 0

        fleet_count = (
            fleet_res if not isinstance(fleet_res, Exception) else len(self._fleet_by_kapino)
        )

        return RootStatus(
            traffic_overall=overall,
            traffic_europe=europe,
            traffic_anatolia=anatolia,
            active_fleet_count=fleet_count,
        )

    # ------------------------------------------------------------------
    # Stop Methods (1a)
    # ------------------------------------------------------------------

    async def search_stops(self, query: str) -> list[StopMetadata]:
        """Search stops by code or name using NTCAPI."""
        q = str(query or "").strip().upper()
        if not q:
            return []

        search_arg = f"{q}%"
        try:
            res = await self._ntc_call(
                "mainGetBusStop_basic_search", {"HATYONETIM.DURAK.ADI": search_arg}
            )
            if not isinstance(res, list) or not res:
                res = await self._ntc_call(
                    "mainGetBusStop_basic_search", {"HATYONETIM.DURAK.DURAK_KODU": search_arg}
                )
        except Exception as exc:
            _LOGGER.warning("NTCAPI search_stops failed: %s", exc)
            res = []

        if not isinstance(res, list):
            res = []

        results: list[StopMetadata] = []
        for r in res:
            dcode = str(r.get("DURAK_DURAK_KODU") or "").strip()
            name = str(r.get("DURAK_ADI") or "").strip()
            direction = str(r.get("DURAK_YON_BILGISI") or r.get("SYON") or "").strip() or None
            if dcode:
                results.append(StopMetadata(dcode=dcode, name=name, direction=direction))

        # Enrich top 15 results with full stop metadata (direction & district) in parallel
        top_slice = results[:15]
        if top_slice:
            meta_tasks = [self.get_stop_metadata(s.dcode) for s in top_slice]
            enriched = await asyncio.gather(*meta_tasks, return_exceptions=True)
            for idx, item in enumerate(enriched):
                if isinstance(item, StopMetadata):
                    results[idx] = StopMetadata(
                        dcode=top_slice[idx].dcode,
                        name=top_slice[idx].name or item.name,
                        latitude=item.latitude,
                        longitude=item.longitude,
                        direction=item.direction or top_slice[idx].direction,
                        district=item.district,
                        stop_type=item.stop_type,
                        smart_stop=item.smart_stop,
                    )
        return results

    async def get_stop_metadata(self, dcode: str) -> StopMetadata:
        """Fetch static stop information (name, coordinates, direction, district, type)."""
        clean_dcode = str(dcode).strip()
        cached = self._stop_metadata_cache.get(clean_dcode)
        if cached and (time.monotonic() - cached[0]) < 86400:  # 24 hour cache
            return cached[1]

        safe_dcode = xml_escape(clean_dcode)

        async def fetch_ntc() -> dict[str, Any] | None:
            try:
                res = await self._ntc_call(
                    "mainGetBusStop", {"HATYONETIM.DURAK.DURAK_KODU": clean_dcode}
                )
                if isinstance(res, list) and res:
                    return res[0]
            except Exception:  # noqa: BLE001
                pass
            return None

        async def fetch_soap() -> dict[str, Any] | None:
            try:
                xml = await self._soap_post(
                    f"{IETT_SOAP_BASE}/UlasimAnaVeri/HatDurakGuzergah.asmx",
                    f'<GetDurak_json xmlns="http://tempuri.org/"><DurakKodu>{safe_dcode}</DurakKodu></GetDurak_json>',
                    '"http://tempuri.org/GetDurak_json"',
                )
                recs = await asyncio.to_thread(_extract_soap_json_sync, xml, "GetDurak_jsonResult")
                return recs[0] if recs else None
            except Exception:  # noqa: BLE001
                return None

        async def fetch_html_detail() -> dict[str, Any]:
            try:
                html = await self._get_text(
                    f"{IETT_REST_BASE}/StationDetail", params={"dkod": clean_dcode}
                )
                return await asyncio.to_thread(_parse_station_detail_html, html)
            except Exception:  # noqa: BLE001
                return {"district": None, "stop_type": None, "smart_stop": None}

        ntc_res, soap_res, html_res = await asyncio.gather(
            fetch_ntc(), fetch_soap(), fetch_html_detail()
        )

        name = f"Durak {clean_dcode}"
        lat: float | None = None
        lon: float | None = None
        direction: str | None = None
        district: str | None = html_res.get("district")
        stop_type: str | None = html_res.get("stop_type")
        smart_stop: bool | None = html_res.get("smart_stop")

        if ntc_res:
            name = ntc_res.get("DURAK_ADI") or name
            direction = ntc_res.get("DURAK_YON_BILGISI") or direction
            geoloc = ntc_res.get("DURAK_GEOLOC") or {}
            try:
                lat = float(geoloc.get("y")) if geoloc.get("y") else None
                lon = float(geoloc.get("x")) if geoloc.get("x") else None
            except (ValueError, TypeError):
                pass

        if soap_res:
            name = soap_res.get("DurakAdi") or soap_res.get("SDURAKADI") or name
            direction = soap_res.get("SYON") or direction
            if lat is None or lon is None:
                coord_str = str(soap_res.get("KOORDINAT", ""))
                pt_match = re.match(r"POINT \(([\d.]+) ([\d.]+)\)", coord_str)
                if pt_match:
                    lon = float(pt_match.group(1))
                    lat = float(pt_match.group(2))
                else:
                    try:
                        lon = float(
                            str(soap_res.get("KoordinatX") or soap_res.get("Boylam", "")).replace(
                                ",", "."
                            )
                        )
                        lat = float(
                            str(soap_res.get("KoordinatY") or soap_res.get("Enlem", "")).replace(
                                ",", "."
                            )
                        )
                    except (ValueError, TypeError):
                        pass

        meta = StopMetadata(
            dcode=clean_dcode,
            name=name,
            latitude=lat if lat != 0.0 else None,
            longitude=lon if lon != 0.0 else None,
            direction=direction,
            district=district,
            stop_type=stop_type,
            smart_stop=smart_stop,
        )

        # Cap cache size to avoid leaks
        if len(self._stop_metadata_cache) >= 200:
            self._stop_metadata_cache.pop(next(iter(self._stop_metadata_cache)))
        self._stop_metadata_cache[clean_dcode] = (time.monotonic(), meta)
        return meta

    async def get_routes_at_stop(self, dcode: str) -> list[str]:
        """Fetch list of route codes passing through a stop."""
        clean_dcode = str(dcode).strip()
        cached = self._routes_at_stop_cache.get(clean_dcode)
        if cached and (time.monotonic() - cached[0]) < 86400:
            return cached[1]

        try:
            html = await self._get_text(
                f"{IETT_REST_BASE}/tr/RouteStation/GetRouteByStation",
                params={"dcode": clean_dcode, "langid": "1"},
            )
            routes = await asyncio.to_thread(_parse_routes_at_stop_html, html)
        except Exception as exc:
            _LOGGER.warning("Failed to get routes at stop %s: %s", clean_dcode, exc)
            routes = []

        if len(self._routes_at_stop_cache) >= 200:
            self._routes_at_stop_cache.pop(next(iter(self._routes_at_stop_cache)))
        self._routes_at_stop_cache[clean_dcode] = (time.monotonic(), routes)
        return routes

    async def get_stop_arrivals(self, dcode: str) -> list[Arrival]:
        """Fetch live bus arrivals at stop *dcode*, enriched with fleet plate/telemetry."""
        clean_dcode = str(dcode).strip()
        arrivals: list[Arrival] = []

        # 1. Try NTCAPI ybs
        try:
            payload = {
                "data": {
                    "password": NTC_YBS_PASS,
                    "username": NTC_YBS_USER,
                },
                "method": "POST",
                "path": ["real-time-information", "stop-arrivals", clean_dcode],
            }
            raw = await self._ntc_call("ybs", payload)
            if isinstance(raw, list):
                now_mono = time.monotonic()
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    route_code = str(item.get("hatkodu") or "").strip().upper()
                    if not route_code:
                        continue
                    destination = clean_destination(
                        item.get("hattip") or item.get("hatadi") or "",
                        route_code,
                    )
                    try:
                        dakika = int(item.get("dakika")) if item.get("dakika") is not None else None
                    except (ValueError, TypeError):
                        dakika = None

                    saat = str(item.get("saat") or "")
                    lat, lon = parse_son_konum(item.get("son_konum"))
                    try:
                        hiz = int(item.get("son_hiz")) if item.get("son_hiz") is not None else None
                    except (ValueError, TypeError):
                        hiz = None

                    amenities = Amenities(
                        usb=_parse_amenity(item.get("usb")),
                        wifi=_parse_amenity(item.get("wifi")),
                        ac=_parse_amenity(item.get("klima")),
                        accessible=_parse_amenity(item.get("engelli")),
                        bicycle=_parse_amenity(item.get("bisiklet")),
                    )

                    route_variant_raw = str(item.get("guzergah") or "").strip().upper()
                    route_variant = route_variant_raw or None
                    depar_code = extract_depar_code(route_variant)

                    is_true_depar: bool | None
                    cached_rs = self._route_stops_cache.get(route_code)
                    if (
                        cached_rs is not None
                        and (now_mono - cached_rs.cached_mono) < ROUTE_STOPS_CACHE_TTL
                        and route_variant
                        and route_variant in cached_rs.true_depar_by_variant
                    ):
                        is_true_depar = cached_rs.true_depar_by_variant[route_variant]
                    elif depar_code is None:
                        is_true_depar = False
                    else:
                        is_true_depar = None

                    pred_raw = next(
                        (
                            item[k]
                            for k in (
                                "tahmintipi",
                                "tahmin_tipi",
                                "predictionType",
                                "prediction_type",
                                "type",
                            )
                            if item.get(k) is not None
                        ),
                        None,
                    )
                    prediction_type = _parse_prediction_type(pred_raw)

                    try:
                        stop_order = (
                            int(item.get("stopOrder"))
                            if item.get("stopOrder") is not None
                            else None
                        )
                    except (ValueError, TypeError):
                        stop_order = None

                    arrivals.append(
                        Arrival(
                            route_code=route_code,
                            destination=destination,
                            eta_minutes=dakika,
                            eta_raw=saat,
                            kapino=normalize_kapino(item.get("kapino")),
                            lat=lat,
                            lon=lon,
                            speed_kmh=hiz,
                            last_seen_ts=item.get("son_konum_saati") or None,
                            amenities=amenities,
                            route_variant=route_variant,
                            depar_code=depar_code,
                            is_true_depar=is_true_depar,
                            prediction_type=prediction_type,
                            stop_order=stop_order,
                            data_source="ntcapi_ybs",
                        )
                    )
        except Exception as exc:
            _LOGGER.debug(
                "NTCAPI stop-arrivals failed for %s (%s); falling back to HTML", clean_dcode, exc
            )

        # 1b. Bounded route-stops warm (max 2 cold routes with unclassified non-canonical depars)
        ranked_for_depar = sorted(
            arrivals,
            key=lambda a: (
                a.eta_minutes is None,
                a.eta_minutes if a.eta_minutes is not None else 9999,
            ),
        )
        cold_depar_routes: list[str] = []
        for arr in ranked_for_depar:
            if len(cold_depar_routes) >= 2:
                break
            if (
                arr.data_source == "ntcapi_ybs"
                and arr.depar_code is not None
                and arr.is_true_depar is None
                and arr.route_code
                and arr.route_code not in cold_depar_routes
            ):
                cold_depar_routes.append(arr.route_code)

        if cold_depar_routes:
            await asyncio.gather(
                *(self.get_route_stops(rc) for rc in cold_depar_routes),
                return_exceptions=True,
            )
            now_after_warm = time.monotonic()
            for arr in arrivals:
                if arr.is_true_depar is None and arr.route_variant:
                    warmed_rs = self._route_stops_cache.get(arr.route_code)
                    if (
                        warmed_rs is not None
                        and (now_after_warm - warmed_rs.cached_mono) < ROUTE_STOPS_CACHE_TTL
                        and arr.route_variant in warmed_rs.true_depar_by_variant
                    ):
                        arr.is_true_depar = warmed_rs.true_depar_by_variant[arr.route_variant]

        # 2. Fallback to HTML if NTCAPI returned nothing
        if not arrivals:
            try:
                html = await self._get_text(
                    f"{IETT_REST_BASE}/tr/RouteStation/GetStationInfo",
                    params={"dcode": clean_dcode, "langid": "1"},
                )
                arrivals = await asyncio.to_thread(_parse_stop_arrivals_html, html)
            except Exception as exc:
                _LOGGER.warning("HTML fallback failed for %s: %s", clean_dcode, exc)

        # 3. Enrich with in-memory RAM fleet data and bounded plate cache
        try:
            await self.ensure_fleet_fresh()
        except Exception:  # noqa: BLE001
            pass

        for arr in arrivals:
            if arr.kapino and arr.kapino in self._fleet_by_kapino:
                bus = self._fleet_by_kapino[arr.kapino]
                if not arr.plate:
                    arr.plate = bus.plate
                if arr.lat is None and bus.latitude is not None:
                    arr.lat = bus.latitude
                    arr.lon = bus.longitude
                if arr.speed_kmh is None and bus.speed is not None:
                    arr.speed_kmh = bus.speed
            if arr.kapino and not arr.plate:
                hit, cached_plate = self._get_cached_plate(arr.kapino)
                if hit and cached_plate:
                    arr.plate = cached_plate

        # 4. Bounded missing-plate lookup for up to 2 top arrivals (by eta_minutes)
        ranked_arrivals = sorted(
            arrivals,
            key=lambda a: (
                a.eta_minutes is None,
                a.eta_minutes if a.eta_minutes is not None else 9999,
            ),
        )
        lookup_kapinos: list[str] = []
        seen_lookup: set[str] = set()
        for arr in ranked_arrivals:
            if len(lookup_kapinos) >= 2:
                break
            if not arr.kapino or arr.plate is not None or arr.kapino in seen_lookup:
                continue
            hit, _ = self._get_cached_plate(arr.kapino)
            if not hit:
                seen_lookup.add(arr.kapino)
                lookup_kapinos.append(arr.kapino)

        if lookup_kapinos:
            lookup_results = await asyncio.gather(
                *(self._fetch_ntc_bus_location(k) for k in lookup_kapinos),
                return_exceptions=True,
            )
            fetched_by_kapi: dict[str, dict[str, Any]] = {}
            for kapi, res in zip(lookup_kapinos, lookup_results, strict=True):
                if isinstance(res, dict):
                    fetched_by_kapi[kapi] = res
                    if res.get("plate"):
                        self._cache_plate(kapi, res["plate"])
                    else:
                        self._cache_plate(kapi, None)
                else:
                    self._cache_plate(kapi, None)

            for arr in arrivals:
                if arr.kapino and arr.kapino in fetched_by_kapi:
                    info = fetched_by_kapi[arr.kapino]
                    if not arr.plate and info.get("plate"):
                        arr.plate = info["plate"]
                    if arr.lat is None and info.get("latitude") is not None:
                        arr.lat = info["latitude"]
                        arr.lon = info["longitude"]
                    if arr.speed_kmh is None and info.get("speed") is not None:
                        arr.speed_kmh = info["speed"]

        # 5. Harvest live YBS positions with coordinates into RAM fleet cache
        harvest_candidates = [
            BusPosition(
                kapino=arr.kapino,
                plate=arr.plate,
                latitude=arr.lat,
                longitude=arr.lon,
                speed=arr.speed_kmh,
                last_seen=arr.last_seen_ts or "",
                route_code=arr.route_code,
                route_variant=arr.route_variant,
                is_true_depar=arr.is_true_depar,
            )
            for arr in arrivals
            if arr.data_source == "ntcapi_ybs"
            and arr.kapino
            and arr.lat is not None
            and arr.lon is not None
        ]
        if harvest_candidates:
            self._harvest_live_positions(harvest_candidates)

        return arrivals

    # ------------------------------------------------------------------
    # Route Methods (1b)
    # ------------------------------------------------------------------

    async def search_routes(self, query: str) -> list[RouteSearchResult]:
        """Search routes by code or name using NTCAPI."""
        q = str(query or "").strip().upper()
        if not q:
            return []

        search_arg = f"{q}%"
        try:
            res = await self._ntc_call(
                "mainGetLine_basic_search", {"HATYONETIM.HAT.HAT_KODU": search_arg}
            )
            if not isinstance(res, list) or not res:
                res = await self._ntc_call(
                    "mainGetLine_basic_search", {"HATYONETIM.HAT.HAT_ADI": search_arg}
                )
        except Exception as exc:
            _LOGGER.warning("NTCAPI search_routes failed: %s", exc)
            res = []

        if not isinstance(res, list):
            res = []

        results: list[RouteSearchResult] = []
        for r in res:
            hk = str(r.get("HAT_HAT_KODU") or "").strip().upper()
            nm = str(r.get("HAT_HAT_ADI") or "").strip()
            if hk:
                results.append(RouteSearchResult(hat_kodu=hk, name=nm))
        return results

    async def get_route_stops(self, hat_kodu: str) -> _CachedRouteStops | None:
        """Fetch and cache bounded RAM route stop topology and true-depar flags."""
        hk = hat_kodu.upper().strip()
        if not hk:
            return None

        now_mono = time.monotonic()
        cached = self._route_stops_cache.get(hk)
        if cached is not None and (now_mono - cached.cached_mono) < ROUTE_STOPS_CACHE_TTL:
            self._route_stops_cache.move_to_end(hk)
            return cached

        res_119, res_120 = await asyncio.gather(
            self._ntc_call(
                "mainGetRoute",
                {"HATYONETIM.GUZERGAH.YON": "119", "HATYONETIM.HAT.HAT_KODU": hk},
            ),
            self._ntc_call(
                "mainGetRoute",
                {"HATYONETIM.GUZERGAH.YON": "120", "HATYONETIM.HAT.HAT_KODU": hk},
            ),
            return_exceptions=True,
        )
        rows_g = res_119 if isinstance(res_119, list) else []
        rows_d = res_120 if isinstance(res_120, list) else []
        if not rows_g and not rows_d:
            return None

        hat_id: int | None = None
        by_durak_id: dict[int, tuple[str, str]] = {}
        rows_by_variant: dict[str, list[tuple[int, str, str]]] = {}

        def _ingest_direction_rows(
            direction_rows: list[Any], *, skip_variants: set[str] | None = None
        ) -> None:
            nonlocal hat_id
            for item in direction_rows:
                if not isinstance(item, dict):
                    continue
                if hat_id is None and item.get("HAT_ID") is not None:
                    try:
                        hat_id = int(item["HAT_ID"])
                    except (ValueError, TypeError):
                        pass

                variant_code = str(item.get("GUZERGAH_GUZERGAH_KODU") or "").strip().upper()
                if skip_variants is not None and variant_code and variant_code in skip_variants:
                    continue

                stop_code = str(
                    item.get("DURAK_DURAK_KODU") or item.get("DURAK_KODU") or ""
                ).strip()
                stop_name = str(item.get("DURAK_ADI") or "").strip()

                raw_durak_id = (
                    item.get("DURAK_ID")
                    if item.get("DURAK_ID") is not None
                    else item.get("DURAK_DURAK_ID")
                )
                if raw_durak_id is not None and stop_code:
                    try:
                        by_durak_id[int(raw_durak_id)] = (stop_code, stop_name)
                    except (ValueError, TypeError):
                        pass

                if variant_code:
                    try:
                        raw_sira = int(item.get("GUZERGAH_SEGMENT_SIRA"))
                    except (ValueError, TypeError):
                        raw_sira = 999999
                    rows_by_variant.setdefault(variant_code, []).append(
                        (raw_sira, stop_code, stop_name)
                    )

        _ingest_direction_rows(rows_g)
        seen_from_119 = set(rows_by_variant.keys())
        _ingest_direction_rows(rows_d, skip_variants=seen_from_119)

        if hat_id is not None:
            if len(self._hat_id_cache) >= 200 and hk not in self._hat_id_cache:
                self._hat_id_cache.pop(next(iter(self._hat_id_cache)))
            self._hat_id_cache[hk] = hat_id

        by_variant_seq: dict[tuple[str, int], tuple[str, str]] = {}
        by_dir_canonical_seq: dict[tuple[str, int], tuple[str, str]] = {}
        variant_stop_tuples: dict[str, tuple[str, ...]] = {}
        canonical_by_dir: dict[str, tuple[str, ...]] = {}

        for variant_code, rows in rows_by_variant.items():
            # Timsort is stable: preserves upstream order on duplicate leading GUZERGAH_SEGMENT_SIRA=1
            rows.sort(key=lambda r: r[0])
            stop_codes_seq: list[str] = []
            parts = variant_code.split("_")
            dir_letter = parts[1] if len(parts) > 1 and parts[1] in ("G", "D") else None
            is_canonical = variant_code.endswith(("_D0", "_G0"))

            for seq, (_raw_sira, sc, sn) in enumerate(rows, start=1):
                if sc or sn:
                    by_variant_seq[(variant_code, seq)] = (sc, sn)
                    if is_canonical and dir_letter:
                        if (dir_letter, seq) not in by_dir_canonical_seq or variant_code.endswith(
                            "_D0"
                        ):
                            by_dir_canonical_seq[(dir_letter, seq)] = (sc, sn)
                if sc:
                    stop_codes_seq.append(sc)

            stop_tuple = tuple(stop_codes_seq)
            variant_stop_tuples[variant_code] = stop_tuple
            if is_canonical and dir_letter and stop_tuple:
                if dir_letter not in canonical_by_dir or variant_code.endswith("_D0"):
                    canonical_by_dir[dir_letter] = stop_tuple

        true_depar_by_variant: dict[str, bool] = {}
        for variant_code, stop_tuple in variant_stop_tuples.items():
            if variant_code.endswith(("_D0", "_G0")):
                true_depar_by_variant[variant_code] = False
            else:
                parts = variant_code.split("_")
                dir_letter = parts[1] if len(parts) > 1 and parts[1] in ("G", "D") else None
                canon_tuple = canonical_by_dir.get(dir_letter) if dir_letter else None
                if stop_tuple and canon_tuple and stop_tuple == canon_tuple:
                    true_depar_by_variant[variant_code] = False
                else:
                    true_depar_by_variant[variant_code] = True

        cached_stops = _CachedRouteStops(
            cached_mono=time.monotonic(),
            hat_id=hat_id,
            by_durak_id=by_durak_id,
            by_variant_seq=by_variant_seq,
            by_dir_canonical_seq=by_dir_canonical_seq,
            true_depar_by_variant=true_depar_by_variant,
        )
        self._route_stops_cache[hk] = cached_stops
        self._route_stops_cache.move_to_end(hk)
        while len(self._route_stops_cache) > MAX_ROUTE_STOPS_CACHE:
            self._route_stops_cache.popitem(last=False)
        return cached_stops

    async def _get_hat_id(self, hat_kodu: str) -> int | None:
        """Resolve numeric internal HAT_ID for a route code, reusing get_route_stops."""
        hk = hat_kodu.upper().strip()
        if hk in self._hat_id_cache:
            return self._hat_id_cache[hk]

        route_stops = await self.get_route_stops(hk)
        if route_stops is not None and route_stops.hat_id is not None:
            return route_stops.hat_id

        if len(self._hat_id_cache) >= 200:
            self._hat_id_cache.pop(next(iter(self._hat_id_cache)))
        self._hat_id_cache[hk] = None
        return None

    async def get_route_buses(self, hat_kodu: str) -> list[BusPosition]:
        """Fetch active buses operating on route *hat_kodu*."""
        hk = hat_kodu.upper().strip()
        safe_hat = xml_escape(hk)

        def _safe_coord(val: Any) -> float | None:
            if val is None:
                return None
            try:
                f = float(val)
                return f if f != 0.0 else None
            except (ValueError, TypeError):
                return None

        async def fetch_soap() -> list[BusPosition]:
            try:
                xml = await self._soap_post(
                    f"{IETT_SOAP_BASE}/FiloDurum/SeferGerceklesme.asmx",
                    f'<GetHatOtoKonum_json xmlns="http://tempuri.org/"><HatKodu>{safe_hat}</HatKodu></GetHatOtoKonum_json>',
                    '"http://tempuri.org/GetHatOtoKonum_json"',
                )
                recs = await asyncio.to_thread(
                    _extract_soap_json_sync, xml, "GetHatOtoKonum_jsonResult"
                )
                buses: list[BusPosition] = []
                for r in recs:
                    kapi = normalize_kapino(r.get("kapino"))
                    if not kapi:
                        continue
                    guzergah = str(r.get("guzergahkodu") or "").strip().upper()
                    parts = guzergah.split("_") if guzergah else []
                    dir_letter = parts[1] if len(parts) > 1 and parts[1] in ("G", "D") else None
                    buses.append(
                        BusPosition(
                            kapino=kapi,
                            latitude=_safe_coord(r.get("enlem")),
                            longitude=_safe_coord(r.get("boylam")),
                            last_seen=str(r.get("son_konum_zamani", "")),
                            route_code=hk,
                            route_name=r.get("hatad"),
                            direction=r.get("yon"),
                            direction_letter=dir_letter,
                            nearest_stop=r.get("yakinDurakKodu"),
                            route_variant=guzergah or None,
                        )
                    )
                return buses
            except Exception:  # noqa: BLE001
                return []

        async def fetch_ntc() -> tuple[list[BusPosition], _CachedRouteStops | None]:
            route_stops = await self.get_route_stops(hk)
            hat_id = (
                route_stops.hat_id
                if route_stops is not None and route_stops.hat_id is not None
                else self._hat_id_cache.get(hk)
            )
            if not hat_id:
                return ([], route_stops)
            try:
                payload = {
                    "method": "POST",
                    "path": ["real-time-information", "point-passing", str(hat_id)],
                    "data": {"password": NTC_YBS_PASS, "username": NTC_YBS_USER},
                }
                raw = await self._ntc_call("ybs", payload)
                if not isinstance(raw, list):
                    return ([], route_stops)
                buses: list[BusPosition] = []
                for r in raw:
                    if not isinstance(r, dict):
                        continue
                    kapi = normalize_kapino(r.get("K_ARAC_KAPINUMARASI"))
                    if not kapi:
                        continue
                    guzergah = str(r.get("K_GUZERGAH_GUZERGAHKODU") or "").strip().upper()
                    parts = guzergah.split("_") if guzergah else []
                    dir_letter = parts[1] if len(parts) > 1 and parts[1] in ("G", "D") else None
                    if not dir_letter:
                        raw_yon = str(r.get("YON") or r.get("K_GUZERGAH_YON") or "").strip().upper()
                        if raw_yon in ("G", "D"):
                            dir_letter = raw_yon
                    try:
                        seq = (
                            int(r.get("H_GOREV_DURAK_GECIS_SIRANO"))
                            if r.get("H_GOREV_DURAK_GECIS_SIRANO") is not None
                            else None
                        )
                    except (ValueError, TypeError):
                        seq = None

                    try:
                        durak_id = (
                            int(r.get("H_GOREV_DURAK_GECIS_DURAKID"))
                            if r.get("H_GOREV_DURAK_GECIS_DURAKID") is not None
                            else None
                        )
                    except (ValueError, TypeError):
                        durak_id = None

                    passed_at, passed_age_s = parse_ybs_timestamp_pair(
                        r.get("SISTEMSAATI"),
                        r.get("H_GOREV_D_G_GECISZAMANI"),
                    )

                    is_true_depar: bool | None
                    if guzergah:
                        if (
                            route_stops is not None
                            and guzergah in route_stops.true_depar_by_variant
                        ):
                            is_true_depar = route_stops.true_depar_by_variant[guzergah]
                        elif extract_depar_code(guzergah) is None:
                            is_true_depar = False
                        else:
                            is_true_depar = None
                    else:
                        is_true_depar = None

                    last_stop_code: str | None = None
                    last_stop_name: str | None = None
                    if route_stops is not None:
                        if durak_id is not None and durak_id in route_stops.by_durak_id:
                            last_stop_code, last_stop_name = route_stops.by_durak_id[durak_id]
                        elif seq is not None:
                            if guzergah:
                                match = route_stops.by_variant_seq.get((guzergah, seq))
                                if (
                                    match is None
                                    and guzergah.endswith(("_D0", "_G0"))
                                    and dir_letter
                                ):
                                    match = route_stops.by_dir_canonical_seq.get((dir_letter, seq))
                            elif dir_letter:
                                match = route_stops.by_dir_canonical_seq.get((dir_letter, seq))
                            else:
                                match = None
                            if match is not None:
                                last_stop_code, last_stop_name = match

                    buses.append(
                        BusPosition(
                            kapino=kapi,
                            latitude=_safe_coord(r.get("ENLEM")),
                            longitude=_safe_coord(r.get("BOYLAM")),
                            last_seen=str(r.get("SISTEMSAATI", "")),
                            route_code=hk,
                            direction_letter=dir_letter,
                            stop_sequence=seq,
                            route_variant=guzergah or None,
                            is_true_depar=is_true_depar,
                            last_stop_code=last_stop_code or None,
                            last_stop_name=last_stop_name or None,
                            last_stop_passed_at=passed_at,
                            last_stop_passed_age_s=passed_age_s,
                        )
                    )
                return (buses, route_stops)
            except Exception:  # noqa: BLE001
                return ([], route_stops)

        soap_buses, (ntc_buses, route_stops) = await asyncio.gather(fetch_soap(), fetch_ntc())

        # Classify is_true_depar for SOAP buses when route_variant is present
        for b in soap_buses:
            if b.route_variant and b.is_true_depar is None:
                if route_stops is not None and b.route_variant in route_stops.true_depar_by_variant:
                    b.is_true_depar = route_stops.true_depar_by_variant[b.route_variant]
                elif extract_depar_code(b.route_variant) is None:
                    b.is_true_depar = False

        merged: dict[str, BusPosition] = {}
        for b in ntc_buses:
            merged[b.kapino] = b
        for b in soap_buses:
            if b.kapino in merged:
                ex = merged[b.kapino]
                merged[b.kapino] = BusPosition(
                    kapino=b.kapino,
                    plate=ex.plate or b.plate,
                    latitude=ex.latitude or b.latitude,
                    longitude=ex.longitude or b.longitude,
                    speed=ex.speed if ex.speed is not None else b.speed,
                    operator=ex.operator or b.operator,
                    last_seen=ex.last_seen or b.last_seen,
                    route_code=hk,
                    route_name=b.route_name or ex.route_name,
                    direction=b.direction or ex.direction,
                    direction_letter=b.direction_letter or ex.direction_letter,
                    nearest_stop=b.nearest_stop or ex.nearest_stop,
                    stop_sequence=ex.stop_sequence
                    if ex.stop_sequence is not None
                    else b.stop_sequence,
                    route_variant=ex.route_variant or b.route_variant,
                    is_true_depar=ex.is_true_depar
                    if ex.is_true_depar is not None
                    else b.is_true_depar,
                    last_stop_code=ex.last_stop_code or b.last_stop_code,
                    last_stop_name=ex.last_stop_name or b.last_stop_name,
                    last_stop_passed_at=ex.last_stop_passed_at or b.last_stop_passed_at,
                    last_stop_passed_age_s=ex.last_stop_passed_age_s
                    if ex.last_stop_passed_age_s is not None
                    else b.last_stop_passed_age_s,
                )
            else:
                merged[b.kapino] = b

        # Enrich with RAM fleet plate & speed (and bounded plate cache)
        try:
            await self.ensure_fleet_fresh()
        except Exception:  # noqa: BLE001
            pass

        for bus in merged.values():
            if bus.kapino in self._fleet_by_kapino:
                fl = self._fleet_by_kapino[bus.kapino]
                if not bus.plate:
                    bus.plate = fl.plate
                if bus.speed is None:
                    bus.speed = fl.speed
                if not bus.operator:
                    bus.operator = fl.operator
            if not bus.plate:
                hit, cached_plate = self._get_cached_plate(bus.kapino)
                if hit and cached_plate:
                    bus.plate = cached_plate

        result_buses = list(merged.values())
        if result_buses:
            self._harvest_live_positions(result_buses)
        return result_buses

    async def get_route_schedule(self, hat_kodu: str) -> list[ScheduledDeparture]:
        """Fetch timetable departures for route *hat_kodu* (cached 1 hour)."""
        hk = hat_kodu.upper().strip()
        now_mono = time.monotonic()
        cached = self._schedule_cache.get(hk)
        if cached and (now_mono - cached[0]) < SCHEDULE_RAM_CACHE_TTL:
            return cached[1]

        safe_hat = xml_escape(hk)
        try:
            xml = await self._soap_post(
                f"{IETT_SOAP_BASE}/UlasimAnaVeri/PlanlananSeferSaati.asmx",
                f'<GetPlanlananSeferSaati_json xmlns="http://tempuri.org/"><HatKodu>{safe_hat}</HatKodu></GetPlanlananSeferSaati_json>',
                '"http://tempuri.org/GetPlanlananSeferSaati_json"',
            )
            records = await asyncio.to_thread(
                _extract_soap_json_sync, xml, "GetPlanlananSeferSaati_jsonResult"
            )
            deps: list[ScheduledDeparture] = []
            for r in records:
                deps.append(
                    ScheduledDeparture.from_dict(
                        {
                            "route_code": r.get("SHATKODU", hk),
                            "route_name": r.get("HATADI", ""),
                            "route_variant": r.get("SGUZERAH", ""),
                            "direction": r.get("SYON", ""),
                            "day_type": r.get("SGUNTIPI", ""),
                            "service_type": r.get("SSERVISTIPI", ""),
                            "departure_time": r.get("DT", ""),
                        }
                    )
                )
        except Exception as exc:
            _LOGGER.warning("Failed to fetch route schedule for %s: %s", hk, exc)
            deps = []

        if len(self._schedule_cache) >= 200:
            self._schedule_cache.pop(next(iter(self._schedule_cache)))
        self._schedule_cache[hk] = (now_mono, deps)
        return deps

    async def get_route_variants(self, hat_kodu: str) -> list[str]:
        """Return distinct variant codes (e.g. ['500T_G_D0', '500T_D_D0']) for route."""
        schedule = await self.get_route_schedule(hat_kodu)
        variants: set[str] = {s.route_variant for s in schedule if s.route_variant}
        return sorted(variants)

    async def get_announcements_with_status(
        self, hat_kodu: str | None = None
    ) -> tuple[list[Announcement], bool]:
        """Fetch active disruption announcements along with degraded flag (cached 10 minutes)."""
        now_mono = time.monotonic()
        if (
            self._announcements_cache is None
            or (now_mono - self._announcements_cache[0]) >= ANNOUNCEMENT_RAM_CACHE_TTL
        ):
            try:
                xml = await self._soap_post(
                    f"{IETT_SOAP_BASE}/UlasimDinamikVeri/Duyurular.asmx",
                    '<GetDuyurular_json xmlns="http://tempuri.org/"/>',
                    '"http://tempuri.org/GetDuyurular_json"',
                )
                records = await asyncio.to_thread(
                    _extract_soap_json_sync, xml, "GetDuyurular_jsonResult"
                )
                all_ann: list[Announcement] = []
                for r in records:
                    all_ann.append(
                        Announcement.from_dict(
                            {
                                "route_code": str(r.get("HATKODU", "")).strip().upper(),
                                "route_name": str(r.get("HAT", "")).strip(),
                                "type": str(r.get("TIP", "")).strip(),
                                "updated_at": str(r.get("GUNCELLEME_SAATI", "")).strip(),
                                "message": str(r.get("MESAJ", "")).strip(),
                            }
                        )
                    )
                self._announcements_cache = (now_mono, all_ann)
                self._announcements_degraded = False
            except Exception as exc:
                _LOGGER.warning("Failed to fetch announcements: %s", exc)
                self._announcements_degraded = True
                if self._announcements_cache is not None:
                    # Preserve previous cached announcements with a 60s retry timestamp
                    retry_ts = now_mono - ANNOUNCEMENT_RAM_CACHE_TTL + 60
                    self._announcements_cache = (retry_ts, self._announcements_cache[1])

        ann_list = self._announcements_cache[1] if self._announcements_cache is not None else []
        if hat_kodu:
            target = hat_kodu.strip().upper()
            return ([a for a in ann_list if a.route_code == target], self._announcements_degraded)
        return (ann_list, self._announcements_degraded)

    async def get_announcements(self, hat_kodu: str | None = None) -> list[Announcement]:
        """Fetch active disruption announcements (cached 10 minutes)."""
        anns, _ = await self.get_announcements_with_status(hat_kodu)
        return anns

    # ------------------------------------------------------------------
    # Single Vehicle Tracking (1c)
    # ------------------------------------------------------------------

    async def _fetch_ntc_bus_location(self, kapi: str) -> dict[str, Any] | None:
        """Query NTCAPI mainGetBusLocation_basic with deduplicated hyphen-toggle retry."""
        for variant in dict.fromkeys([kapi, kapi.replace("-", "")]):
            try:
                payload = {"AKYOLBILYENI.K_ARAC.KAPINUMARASI": variant}
                res = await self._ntc_call("mainGetBusLocation_basic", payload)
                if isinstance(res, list) and res:
                    item = res[0]
                    if not isinstance(item, dict):
                        continue
                    try:
                        lat = float(item.get("H_OTOBUSKONUM_ENLEM") or 0.0)
                        lon = float(item.get("H_OTOBUSKONUM_BOYLAM") or 0.0)
                    except (ValueError, TypeError):
                        lat, lon = 0.0, 0.0
                    try:
                        speed = (
                            int(item.get("H_OTOBUSKONUM_HIZ"))
                            if item.get("H_OTOBUSKONUM_HIZ") is not None
                            else None
                        )
                    except (ValueError, TypeError):
                        speed = None

                    plate = normalize_plate(item.get("K_ARAC_PLAKA"))
                    if plate:
                        self._cache_plate(kapi, plate)

                    return {
                        "plate": plate,
                        "latitude": lat if lat != 0.0 else None,
                        "longitude": lon if lon != 0.0 else None,
                        "speed": speed,
                        "last_seen": str(item.get("H_OTOBUSKONUM_KAYITZAMANI") or ""),
                    }
            except Exception:  # noqa: BLE001
                pass
        return None

    async def get_vehicle_status(self, kapino: str) -> BusPosition | None:
        """Fetch single vehicle position & metadata by Kapı No.

        Queries RAM fleet cache and NTCAPI mainGetBusLocation_basic in parallel.
        Returns None if bus is not found or currently offline.
        """
        kapi = normalize_kapino(kapino) or str(kapino).strip().upper()
        if not kapi:
            return None

        async def ensure_fleet_safe() -> None:
            try:
                await self.ensure_fleet_fresh()
            except Exception:  # noqa: BLE001
                pass

        _, ntc_data = await asyncio.gather(ensure_fleet_safe(), self._fetch_ntc_bus_location(kapi))
        bus_fleet = self._fleet_by_kapino.get(kapi)

        if not bus_fleet and not ntc_data:
            return None

        plate = (ntc_data and ntc_data.get("plate")) or (bus_fleet and bus_fleet.plate)
        if not plate:
            hit, cached_plate = self._get_cached_plate(kapi)
            if hit and cached_plate:
                plate = cached_plate
        lat = (ntc_data and ntc_data.get("latitude")) or (bus_fleet and bus_fleet.latitude)
        lon = (ntc_data and ntc_data.get("longitude")) or (bus_fleet and bus_fleet.longitude)
        speed = (
            (ntc_data and ntc_data.get("speed"))
            if (ntc_data and ntc_data.get("speed") is not None)
            else (bus_fleet and bus_fleet.speed)
        )
        last_seen = (
            (ntc_data and ntc_data.get("last_seen")) or (bus_fleet and bus_fleet.last_seen) or ""
        )
        route_code = bus_fleet.route_code if bus_fleet else None
        operator = bus_fleet.operator if bus_fleet else None

        return BusPosition(
            kapino=kapi,
            plate=plate,
            latitude=lat,
            longitude=lon,
            speed=speed,
            operator=operator,
            last_seen=last_seen,
            route_code=route_code,
        )

    async def refresh_fleet(self) -> bool:
        """Force refresh fleet in RAM (called by iett.refresh_fleet service)."""
        await self.ensure_fleet_fresh(force=True)
        return True


# Backwards compatibility aliases for existing tests
IettMiddleError = IettApiError
IettMiddleClient = IettClient
