"""Comprehensive v0.5.3 parity, resilience, and coverage tests for iett-hacs."""

from __future__ import annotations

import asyncio
import builtins
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aioresponses import aioresponses
from homeassistant import data_entry_flow
from homeassistant.core import CoreState
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.iett import (
    _async_register_frontend,
    _async_register_lovelace_resource,
    async_migrate_entry,
    async_setup,
    async_unload_entry,
)
from custom_components.iett.binary_sensor import IettRouteAlertBinarySensor
from custom_components.iett.binary_sensor import async_setup_entry as binary_sensor_setup_entry
from custom_components.iett.client import (
    MAX_PLATE_CACHE,
    MAX_ROUTE_STOPS_CACHE,
    SOAP_THROTTLE_BACKOFF_SECONDS,
    IettApiError,
    IettClient,
    _extract_soap_json_sync,
    _parse_fleet_records,
    _parse_prediction_type,
    _parse_routes_at_stop_html,
    _parse_station_detail_html,
    _parse_stop_arrivals_html,
)
from custom_components.iett.config_flow import IettConfigFlow, IettOptionsFlowHandler
from custom_components.iett.const import (
    ALL_STOP_ATTRIBUTE_OPTIONS,
    ANNOUNCEMENT_RAM_CACHE_TTL,
    ATTR_OPT_COORDS,
    ATTR_OPT_DIST_CUSTOM,
    ATTR_OPT_DIST_STOP,
    ATTR_OPT_ETA,
    ATTR_OPT_ETA_MMSS,
    ATTR_OPT_HATNO,
    ATTR_OPT_PLAKA,
    ATTR_OPT_SPEED,
    CONF_DEPAR_MODE,
    CONF_DIRECTION_FILTER,
    CONF_FEED_TYPE,
    CONF_INCLUDE_ACTIVE_BUSES,
    CONF_INCLUDE_ANNOUNCEMENTS,
    CONF_INCLUDE_SCHEDULE,
    CONF_KAPINO,
    CONF_ROUTE_CODE,
    CONF_SELECTED_DEPARS,
    CONF_STOP_ATTRIBUTES,
    CONF_STOP_CODE,
    CONF_STOP_NAME,
    CONF_VEHICLE_LIMIT_MODE,
    DEPAR_MODE_BASE_ONLY,
    DEPAR_MODE_SELECTED,
    DIR_FILTER_D,
    DIR_FILTER_G,
    DOMAIN,
    FEED_ROOT,
    FEED_ROUTE,
    FEED_STOP,
    FEED_VEHICLE,
    FLEET_RAM_CACHE_TTL,
    IETT_REST_BASE,
    IETT_SOAP_BASE,
    LIMIT_MODE_ALL,
    NTC_SERVICE_URL,
    NTC_TOKEN_URL,
    TKM_TRAFFIC_INDEX_URL,
    _get_frontend_version,
)
from custom_components.iett.coordinator import IettEntryCoordinator
from custom_components.iett.device_tracker import (
    IettStopSlotTrackerEntity,
    IettVehicleTracker,
)
from custom_components.iett.device_tracker import async_setup_entry as tracker_setup_entry
from custom_components.iett.diagnostics import (
    TO_REDACT,
    _redact_data,
    async_get_config_entry_diagnostics,
)
from custom_components.iett.models import (
    Amenities,
    Arrival,
    BusPosition,
    RootStatus,
    RouteSearchResult,
    ScheduledDeparture,
    StopMetadata,
    _parse_amenity,
)
from custom_components.iett.normalizers import (
    ISTANBUL_TZ,
    clean_destination,
    extract_depar_code,
    format_announcement_attributes,
    format_arrival_time,
    normalize_kapino,
    parse_son_konum,
    parse_ybs_timestamp_pair,
)
from custom_components.iett.sensor import (
    IettRootFleetSizeSensor,
    IettRootTrafficSensor,
    IettRouteActiveBusesSensor,
    IettRouteDepartureSensor,
    IettStopGeneralSensor,
    IettStopSlotAttrSensor,
    IettStopVehicleObjectSensor,
    IettVehicleCoordsSensor,
    IettVehiclePlateSensor,
    IettVehicleRouteSensor,
    IettVehicleSpeedSensor,
)
from custom_components.iett.sensor import async_setup_entry as sensor_setup_entry
from custom_components.iett.websocket_api import (
    ws_get_route_board,
    ws_get_stop_board,
    ws_get_vehicle_card,
    ws_search,
)
from tests.conftest import (
    HTML_ROUTE_STATION,
    HTML_STATION_DETAIL,
    NTC_AUTH_JSON,
    SOAP_ANNOUNCEMENTS_XML,
    SOAP_FLEET_XML,
    SOAP_ROUTE_FLEET_XML,
    SOAP_SCHEDULE_XML,
    SOAP_STOP_DETAIL_XML,
)

TKM_RE = re.compile(rf"{re.escape(TKM_TRAFFIC_INDEX_URL)}.*", re.IGNORECASE)
SOAP_FLEET_RE = re.compile(
    rf"{re.escape(IETT_SOAP_BASE)}/FiloDurum/SeferGerceklesme\.asmx.*", re.IGNORECASE
)
SOAP_SCHEDULE_RE = re.compile(
    rf"{re.escape(IETT_SOAP_BASE)}/UlasimAnaVeri/PlanlananSeferSaati\.asmx.*", re.IGNORECASE
)
SOAP_ANNS_RE = re.compile(
    rf"{re.escape(IETT_SOAP_BASE)}/UlasimDinamikVeri/Duyurular\.asmx.*", re.IGNORECASE
)
SOAP_STOP_RE = re.compile(
    rf"{re.escape(IETT_SOAP_BASE)}/UlasimAnaVeri/HatDurakGuzergah\.asmx.*", re.IGNORECASE
)
NTC_TOKEN_RE = re.compile(rf"{re.escape(NTC_TOKEN_URL)}.*", re.IGNORECASE)
NTC_SERVICE_RE = re.compile(rf"{re.escape(NTC_SERVICE_URL)}.*", re.IGNORECASE)
REST_STATION_DETAIL_RE = re.compile(rf"{re.escape(IETT_REST_BASE)}/StationDetail.*", re.IGNORECASE)
REST_STATION_INFO_RE = re.compile(
    rf"{re.escape(IETT_REST_BASE)}/tr/RouteStation/GetStationInfo.*", re.IGNORECASE
)
REST_ROUTE_STATION_RE = re.compile(
    rf"{re.escape(IETT_REST_BASE)}/tr/RouteStation/GetRouteByStation.*", re.IGNORECASE
)

HTML_STATION_ARRIVALS = """
<div class="line-item">
  <div class="content content-header"><span>Hat</span></div>
  <div class="content">
    <span>15TY</span>
    <p>15TY TOKİ - ÜSKÜDAR <b>6 dk</b></p>
    <small>C-1753</small>
  </div>
  <div class="content">
    <span>500T</span>
    <p>TUZLA</p>
  </div>
</div>
"""


async def _call_ws(handler: Any, hass: Any, conn: Any, msg: Any) -> None:
    fn = getattr(handler, "__wrapped__", handler)
    await fn(hass, conn, msg)


@pytest.fixture()
async def client(session: aiohttp.ClientSession) -> IettClient:
    return IettClient(session)


# =====================================================================
# 1. Normalizers v0.5.3 Helpers & Edge Cases
# =====================================================================


class TestNormalizersV053:
    def test_extract_depar_code(self) -> None:
        assert extract_depar_code(None) is None
        assert extract_depar_code("") is None
        assert extract_depar_code("   ") is None
        assert extract_depar_code("500T_G_D0") is None
        assert extract_depar_code("500T_d_g0") is None
        assert extract_depar_code("500T") is None
        assert extract_depar_code("15TY_D_") is None
        assert extract_depar_code("15TY_D_D2886") == "D2886"
        assert extract_depar_code("500t_g_d12") == "D12"

    def test_clean_destination(self) -> None:
        assert clean_destination(None) == ""
        assert clean_destination("   ") == ""
        assert clean_destination("15TY   TOKİ -  ÜSKÜDAR", "15TY") == "TOKİ - ÜSKÜDAR"
        assert clean_destination("15TY-ÜSKÜDAR", "15TY") == "ÜSKÜDAR"
        assert clean_destination("15ty - ÜSKÜDAR", "15TY") == "ÜSKÜDAR"
        assert clean_destination("14M KAVACIK", "14") == "14M KAVACIK"
        assert clean_destination("500T -", "500T") == "500T -"
        assert clean_destination("500T", "500T") == "500T"
        assert clean_destination("  KAVACIK  ", None) == "KAVACIK"

    def test_parse_ybs_timestamp_pair(self) -> None:
        assert parse_ybs_timestamp_pair("2026-04-12T14:32:10+0000", "2026-04-12T14:30:05+0000") == (
            "14:30:05",
            125,
        )
        assert parse_ybs_timestamp_pair("2026-04-12T14:30:00Z", "2026-04-12T14:31:00Z") == (
            "14:31:00",
            0,
        )
        # Skew beyond -120s or > 86400s -> age None
        assert parse_ybs_timestamp_pair("2026-04-12 14:30:00", "2026-04-12 14:35:00") == (
            "14:35:00",
            None,
        )
        assert parse_ybs_timestamp_pair("2026-04-14 14:30:00", "2026-04-12 14:30:00") == (
            "14:30:00",
            None,
        )
        # Dotted Turkish date format
        assert parse_ybs_timestamp_pair("12.04.2026 14:32:00", "12.04.2026 14:30:00") == (
            "14:30:00",
            120,
        )
        # Missing system_ts or invalid pass_ts
        assert parse_ybs_timestamp_pair(None, "2026-04-12T14:30:05+0000") == ("14:30:05", None)
        assert parse_ybs_timestamp_pair("2026-04-12T14:30:05+0000", None) == (None, None)
        assert parse_ybs_timestamp_pair("2026-04-12T14:30:05+0000", "") == (None, None)
        assert parse_ybs_timestamp_pair("bad", "bad") == (None, None)
        assert parse_ybs_timestamp_pair("Z", "Z") == (None, None)
        # HH:MM:SS-only forms
        assert parse_ybs_timestamp_pair("2026-04-12 14:31:00", "14:30:00") == ("14:30:00", 60)
        assert parse_ybs_timestamp_pair("14:31:00", "14:30:00") == ("14:30:00", 60)
        assert parse_ybs_timestamp_pair(None, "14:30:00") == ("14:30:00", None)

    def test_normalizer_edge_cases(self) -> None:
        assert normalize_kapino("99999") == "99999"
        assert parse_son_konum("29.0020") == (None, None)
        assert parse_son_konum("   ") == (None, None)
        assert parse_son_konum("abc,def") == (None, None)
        assert format_arrival_time("bad") is None  # type: ignore[arg-type]
        naive_now = datetime(2026, 4, 12, 10, 0, 0)
        assert format_arrival_time(15, now=naive_now) == "10:15"
        assert format_arrival_time(5) is not None
        attrs = format_announcement_attributes(
            {"announcements": [], "announcements_degraded": True}
        )
        assert attrs["announcements_degraded"] is True


# =====================================================================
# 2. Models v0.5.3 Round-Trips & Resilience
# =====================================================================


class TestModelsV053:
    def test_root_status_and_parse_amenity(self) -> None:
        rs = RootStatus.from_dict(
            {
                "traffic_overall": "50",
                "traffic_europe": 55,
                "traffic_anatolia": 45,
                "active_fleet_count": 3200,
            }
        )
        assert rs.to_dict() == {
            "traffic_overall": 50,
            "traffic_europe": 55,
            "traffic_anatolia": 45,
            "active_fleet_count": 3200,
        }
        assert _parse_amenity(True) is True
        assert _parse_amenity(False) is False
        assert _parse_amenity("hayır") is False
        assert _parse_amenity("2") is True
        assert _parse_amenity("weird") is None
        assert _parse_amenity(None) is None

    def test_amenities_bicycle_and_empty(self) -> None:
        assert Amenities.from_dict(None).to_dict() == {
            "usb": None,
            "wifi": None,
            "ac": None,
            "accessible": None,
            "bicycle": None,
        }
        am = Amenities.from_dict({"klima": 1, "engelli": 0, "bisiklet": "1", "usb": 1, "wifi": 0})
        assert am.ac is True
        assert am.accessible is False
        assert am.bicycle is True
        assert am.to_dict()["bicycle"] is True
        am2 = Amenities.from_dict({"bicycle": False, "bisiklet": True})
        assert am2.bicycle is False

    def test_arrival_v053_fields_and_invalid_values(self) -> None:
        arr = Arrival.from_dict(
            {
                "route_code": "15TY",
                "destination": "15TY TOKİ - ÜSKÜDAR",
                "eta_minutes": "bad",
                "speed_kmh": "bad",
                "lat": "bad",
                "lon": "bad",
                "stop_order": "bad",
                "route_variant": "15TY_D_D2886",
                "is_true_depar": True,
                "prediction_type": "live",
                "data_source": "ntcapi_ybs",
                "amenities": {"bisiklet": 1},
            }
        )
        assert arr.destination == "TOKİ - ÜSKÜDAR"
        assert arr.eta_minutes is None
        assert arr.speed_kmh is None
        assert arr.lat is None
        assert arr.lon is None
        assert arr.stop_order is None
        assert arr.route_variant == "15TY_D_D2886"
        assert arr.depar_code == "D2886"
        assert arr.is_true_depar is True
        assert arr.prediction_type == "live"
        assert arr.data_source == "ntcapi_ybs"
        assert arr.amenities.bicycle is True
        d = arr.to_dict()
        assert d["depar_code"] == "D2886"
        assert d["amenities"]["bicycle"] is True

    def test_bus_position_v053_and_other_models(self) -> None:
        bp = BusPosition.from_dict(
            {
                "kapino": "c1753",
                "latitude": "bad",
                "longitude": "bad",
                "speed": "bad",
                "stop_sequence": "bad",
                "last_stop_passed_age_s": "bad",
                "route_variant": "15TY_D_D2886",
                "is_true_depar": True,
                "last_stop_code": "260211",
                "last_stop_name": "ÜSKÜDAR",
                "last_stop_passed_at": "14:29:10",
            }
        )
        assert bp.kapino == "C-1753"
        assert bp.latitude is None
        assert bp.longitude is None
        assert bp.speed is None
        assert bp.stop_sequence is None
        assert bp.last_stop_passed_age_s is None
        assert bp.route_variant == "15TY_D_D2886"
        assert bp.is_true_depar is True
        assert bp.last_stop_code == "260211"
        assert bp.to_dict()["last_stop_name"] == "ÜSKÜDAR"

        sm = StopMetadata.from_dict(
            {
                "dcode": "301341",
                "name": "TEST",
                "latitude": "bad",
                "longitude": "bad",
                "smart_stop": 1,
            }
        )
        assert sm.latitude is None
        assert sm.longitude is None
        assert sm.smart_stop is True
        assert sm.to_dict()["dcode"] == "301341"

        rsr = RouteSearchResult.from_dict({"hat_kodu": "500T", "name": "TUZLA"})
        assert rsr.to_dict() == {"hat_kodu": "500T", "name": "TUZLA"}

        sd = ScheduledDeparture.from_dict({"route_code": "500T", "day_type": "İ"})
        assert sd.day_type == "H"


# =====================================================================
# 3. Client: Off-Event-Loop, SOAP Backoff, Harvest, Plate & Route-Stops
# =====================================================================


class TestClientV053:
    def test_sync_parsers_and_edge_cases(self, client: IettClient) -> None:
        assert _parse_fleet_records("<bad xml") == {}
        assert _parse_fleet_records("<root/>") == {}
        assert (
            _parse_fleet_records(
                '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
                '<soap:Body><GetFiloAracKonum_jsonResult xmlns="http://tempuri.org/">notjson'
                "</GetFiloAracKonum_jsonResult></soap:Body></soap:Envelope>"
            )
            == {}
        )
        assert (
            _parse_fleet_records(
                '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
                '<soap:Body><GetFiloAracKonum_jsonResult xmlns="http://tempuri.org/">{}'
                "</GetFiloAracKonum_jsonResult></soap:Body></soap:Envelope>"
            )
            == {}
        )
        parsed_fleet = _parse_fleet_records(
            '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
            '<soap:Body><GetFiloAracKonum_jsonResult xmlns="http://tempuri.org/">'
            '[{"KapiNo": "", "Enlem": "41"}, {"KapiNo": "C-100", "Enlem": "bad", "Boylam": "bad"}]'
            "</GetFiloAracKonum_jsonResult></soap:Body></soap:Envelope>"
        )
        assert "C-100" in parsed_fleet
        assert parsed_fleet["C-100"].latitude is None

        # Thin sync delegate
        assert client._extract_soap_json("<bad", "Tag") == []
        assert client._extract_soap_json("<root/>", "Tag") == []
        assert (
            _extract_soap_json_sync(
                '<root><Tag xmlns="http://tempuri.org/">badjson</Tag></root>', "Tag"
            )
            == []
        )
        assert (
            _extract_soap_json_sync(
                '<root><Tag xmlns="http://tempuri.org/">{"a": 1}</Tag></root>', "Tag"
            )
            == []
        )
        assert _extract_soap_json_sync(SOAP_ROUTE_FLEET_XML, "GetHatOtoKonum_jsonResult")

        # HTML parsers
        assert _parse_station_detail_html(HTML_STATION_DETAIL)["district"] == "Beşiktaş"
        assert (
            _parse_station_detail_html(
                "<div id='info'><div class='station-item'><b>Other</b><p>X</p></div></div>"
            )["district"]
            is None
        )
        assert _parse_routes_at_stop_html(HTML_ROUTE_STATION) == ["14M", "29C", "500T"]
        html_arrs = _parse_stop_arrivals_html(HTML_STATION_ARRIVALS)
        assert len(html_arrs) == 1
        assert html_arrs[0].route_code == "15TY"
        assert html_arrs[0].destination == "TOKİ - ÜSKÜDAR"
        assert html_arrs[0].eta_minutes == 6
        assert html_arrs[0].kapino == "C-1753"
        assert html_arrs[0].data_source == "iett_html"

        assert _parse_prediction_type(1) == "live"
        assert _parse_prediction_type("0") == "scheduled"
        assert _parse_prediction_type(True) is None
        assert _parse_prediction_type("other") is None

    async def test_off_event_loop_to_thread_calls(self, client: IettClient) -> None:
        called_funcs: list[str] = []
        orig_to_thread = asyncio.to_thread

        async def track_to_thread(func: Any, *args: Any, **kwargs: Any) -> Any:
            called_funcs.append(func.__name__)
            return await orig_to_thread(func, *args, **kwargs)

        with patch("asyncio.to_thread", side_effect=track_to_thread):
            with aioresponses() as m:
                m.post(NTC_TOKEN_RE, payload=NTC_AUTH_JSON)
                m.post(NTC_SERVICE_RE, payload=[])
                m.post(SOAP_STOP_RE, body=SOAP_STOP_DETAIL_XML)
                m.get(REST_STATION_DETAIL_RE, body=HTML_STATION_DETAIL)
                await client.get_stop_metadata("301341")

                m.get(REST_ROUTE_STATION_RE, body=HTML_ROUTE_STATION)
                await client.get_routes_at_stop("301341")

                m.post(NTC_SERVICE_RE, payload=[])
                m.get(REST_STATION_INFO_RE, body=HTML_STATION_ARRIVALS)
                m.post(SOAP_FLEET_RE, body=SOAP_FLEET_XML)
                await client.get_stop_arrivals("301341")

                m.post(SOAP_SCHEDULE_RE, body=SOAP_SCHEDULE_XML)
                await client.get_route_schedule("500T")

                m.post(SOAP_ANNS_RE, body=SOAP_ANNOUNCEMENTS_XML)
                await client.get_announcements_with_status("500T")

        assert "_parse_station_detail_html" in called_funcs
        assert "_parse_routes_at_stop_html" in called_funcs
        assert "_parse_stop_arrivals_html" in called_funcs
        assert "_extract_soap_json_sync" in called_funcs

    async def test_soap_ca_layer7_backoff_on_429_and_500_policy_falsified(
        self, client: IettClient
    ) -> None:
        # 429 triggers 120s backoff
        with aioresponses() as m:
            m.post(SOAP_FLEET_RE, status=429, body="Too Many Requests")
            with pytest.raises(IettApiError, match="SOAP rate limited"):
                await client._soap_post(
                    f"{IETT_SOAP_BASE}/FiloDurum/SeferGerceklesme.asmx",
                    "<Test/>",
                    '"action"',
                )

        assert client.get_fleet_meta()["soap_backoff_remaining_s"] > 0

        # Subsequent call blocked before hitting HTTP
        with pytest.raises(IettApiError, match="SOAP gateway in rate-limit backoff"):
            await client._soap_post(
                f"{IETT_SOAP_BASE}/FiloDurum/SeferGerceklesme.asmx",
                "<Test/>",
                '"action"',
            )

        # Reset and test 500 Policy Falsified
        client._soap_backoff_until_mono = 0.0
        with aioresponses() as m:
            m.post(SOAP_ANNS_RE, status=500, body="<fault>Policy Falsified</fault>")
            with pytest.raises(IettApiError, match="SOAP rate limited"):
                await client._soap_post(
                    f"{IETT_SOAP_BASE}/UlasimDinamikVeri/Duyurular.asmx",
                    "<Test/>",
                    '"action"',
                )
        assert (
            client._soap_backoff_until_mono > time.monotonic() + SOAP_THROTTLE_BACKOFF_SECONDS - 5
        )

        # Reset and test 500 Rate limit exceeded
        client._soap_backoff_until_mono = 0.0
        with aioresponses() as m:
            m.post(SOAP_ANNS_RE, status=500, body="Rate limit exceeded")
            with pytest.raises(IettApiError, match="SOAP rate limited"):
                await client._soap_post(
                    f"{IETT_SOAP_BASE}/UlasimDinamikVeri/Duyurular.asmx",
                    "<Test/>",
                    '"action"',
                )
        assert client._soap_backoff_until_mono > time.monotonic()

        # Ordinary 500 does NOT trigger backoff
        client._soap_backoff_until_mono = 0.0
        with aioresponses() as m:
            m.post(SOAP_ANNS_RE, status=500, body="Internal Server Error")
            with pytest.raises(IettApiError):
                await client._soap_post(
                    f"{IETT_SOAP_BASE}/UlasimDinamikVeri/Duyurular.asmx",
                    "<Test/>",
                    '"action"',
                )
        assert client._soap_backoff_until_mono == 0.0

    async def test_fleet_meta_harvest_and_bounded_plate_cache(self, client: IettClient) -> None:
        meta0 = client.get_fleet_meta()
        assert meta0["bus_count"] == 0
        assert meta0["is_full_snapshot"] is False
        assert meta0["age_seconds"] is None
        assert meta0["stale"] is True

        # Partial harvest without prior full snapshot
        client._harvest_live_positions(
            [
                BusPosition(kapino="", latitude=41.04, longitude=29.00),  # skipped
                BusPosition(kapino="C-999", latitude=10.0, longitude=10.0),  # out of Istanbul
                BusPosition(
                    kapino="C-1753",
                    plate="34 HO 1234",
                    latitude=41.045,
                    longitude=29.002,
                    speed=30,
                    operator="İETT",
                    route_code="500T",
                ),
            ]
        )
        assert "C-1753" in client._fleet_by_kapino
        assert "C-999" not in client._fleet_by_kapino
        meta1 = client.get_fleet_meta()
        assert meta1["bus_count"] == 1
        assert meta1["is_full_snapshot"] is False
        assert meta1["plate_cache_size"] == 1
        assert meta1["stale"] is False

        # Second harvest with None fields preserves existing plate/operator/route_code/speed
        client._harvest_live_positions(
            [
                BusPosition(
                    kapino="C-1753",
                    plate=None,
                    latitude=41.046,
                    longitude=29.003,
                    speed=None,
                    operator=None,
                    route_code=None,
                )
            ]
        )
        merged = client._fleet_by_kapino["C-1753"]
        assert merged.plate == "34 HO 1234"
        assert merged.operator == "İETT"
        assert merged.route_code == "500T"
        assert merged.speed == 30
        assert merged.latitude == 41.046

        # Full SOAP refresh sets is_full_snapshot=True
        with aioresponses() as m:
            m.post(SOAP_FLEET_RE, body=SOAP_FLEET_XML)
            await client.ensure_fleet_fresh(force=True)
        assert client._fleet_is_full_snapshot is True
        assert client.get_fleet_meta()["is_full_snapshot"] is True

        # Aging full snapshot past 5 * TTL flips is_full_snapshot=False on harvest
        client._fleet_last_full_mono = time.monotonic() - (FLEET_RAM_CACHE_TTL * 5 + 10)
        client._harvest_live_positions(
            [BusPosition(kapino="C-1753", latitude=41.05, longitude=29.01)]
        )
        assert client._fleet_is_full_snapshot is False

        # Plate cache negative TTL expiry & LRU cap
        client._cache_plate("", "34 XX 1111")  # no-op
        client._cache_plate("B-100", None)
        assert client._get_cached_plate("B-100") == (True, None)
        client._plate_by_kapino["B-100"] = (None, time.monotonic() - 1.0)
        assert client._get_cached_plate("B-100") == (False, None)

        with patch("custom_components.iett.client.MAX_PLATE_CACHE", 2):
            client._plate_by_kapino.clear()
            client._cache_plate("A-001", "34 AA 1001")
            client._cache_plate("A-002", "34 AA 1002")
            client._cache_plate("A-003", "34 AA 1003")
            assert len(client._plate_by_kapino) == 2
            assert "A-001" not in client._plate_by_kapino
        assert MAX_PLATE_CACHE == 5000

    async def test_stop_arrivals_bounded_plate_lookup_and_v053_fields(
        self, client: IettClient
    ) -> None:
        # Pre-populate route stops cache for 15TY (true depar vs fake depar)
        with aioresponses() as m:
            m.post(NTC_TOKEN_RE, payload=NTC_AUTH_JSON)
            m.post(
                NTC_SERVICE_RE,
                payload=[
                    # Duplicate leading GUZERGAH_SEGMENT_SIRA=1
                    {
                        "HAT_ID": 777,
                        "GUZERGAH_GUZERGAH_KODU": "15TY_D_D0",
                        "GUZERGAH_SEGMENT_SIRA": 1,
                        "DURAK_ID": 1001,
                        "DURAK_DURAK_KODU": "260211",
                        "DURAK_ADI": "DURAK 1",
                    },
                    {
                        "HAT_ID": 777,
                        "GUZERGAH_GUZERGAH_KODU": "15TY_D_D0",
                        "GUZERGAH_SEGMENT_SIRA": 1,
                        "DURAK_ID": 1002,
                        "DURAK_DURAK_KODU": "260212",
                        "DURAK_ADI": "DURAK 2",
                    },
                    # Fake depar with identical stop sequence as _D0 -> is_true_depar=False
                    {
                        "HAT_ID": 777,
                        "GUZERGAH_GUZERGAH_KODU": "15TY_D_D999",
                        "GUZERGAH_SEGMENT_SIRA": 1,
                        "DURAK_ID": 1001,
                        "DURAK_DURAK_KODU": "260211",
                        "DURAK_ADI": "DURAK 1",
                    },
                    {
                        "HAT_ID": 777,
                        "GUZERGAH_GUZERGAH_KODU": "15TY_D_D999",
                        "GUZERGAH_SEGMENT_SIRA": 2,
                        "DURAK_ID": 1002,
                        "DURAK_DURAK_KODU": "260212",
                        "DURAK_ADI": "DURAK 2",
                    },
                    # True depar with divergent stop sequence -> is_true_depar=True
                    {
                        "HAT_ID": 777,
                        "GUZERGAH_GUZERGAH_KODU": "15TY_D_D2886",
                        "GUZERGAH_SEGMENT_SIRA": 1,
                        "DURAK_ID": 1003,
                        "DURAK_DURAK_KODU": "260299",
                        "DURAK_ADI": "DEPAR STOP",
                    },
                ],
            )
            rs = await client.get_route_stops("15TY")

        assert rs is not None
        assert rs.hat_id == 777
        assert rs.by_variant_seq[("15TY_D_D0", 1)] == ("260211", "DURAK 1")
        assert rs.by_variant_seq[("15TY_D_D0", 2)] == ("260212", "DURAK 2")
        assert rs.true_depar_by_variant["15TY_D_D0"] is False
        assert rs.true_depar_by_variant["15TY_D_D999"] is False
        assert rs.true_depar_by_variant["15TY_D_D2886"] is True
        # _get_hat_id reuses cache with 0 network calls!
        assert await client._get_hat_id("15TY") == 777

        # Now fetch stop arrivals with 3 buses missing plates -> only top 2 by ETA queried!
        ybs_payload = [
            {
                "hatkodu": "15TY",
                "hatadi": "15TY TOKİ - ÜSKÜDAR",
                "guzergah": "15TY_D_D2886",
                "dakika": 3,
                "saat": "14:33",
                "kapino": "B-101",
                "bisiklet": 1,
                "type": 1,
                "stopOrder": 5,
            },
            {
                "hatkodu": "15TY",
                "hatadi": "15TY TOKİ - ÜSKÜDAR",
                "guzergah": "15TY_D_D999",
                "dakika": 7,
                "saat": "14:37",
                "kapino": "B-102",
                "bisiklet": 0,
                "predictionType": 0,
                "stopOrder": "bad",
            },
            {
                "hatkodu": "500T",
                "hatadi": "500T TUZLA",
                "guzergah": "500T_G_D12",
                "dakika": 15,
                "saat": "14:45",
                "kapino": "B-103",
                "son_konum": "29.0020,41.0450",
            },
        ]

        ntc_calls: list[dict[str, Any]] = []

        async def mock_ntc_call(alias: str, data: dict[str, Any]) -> Any:
            ntc_calls.append({"alias": alias, "data": data})
            if alias == "ybs":
                return ybs_payload
            if alias == "mainGetBusLocation_basic":
                k = data.get("AKYOLBILYENI.K_ARAC.KAPINUMARASI")
                if k == "B-101":
                    return [
                        {
                            "K_ARAC_PLAKA": "34AB101",
                            "H_OTOBUSKONUM_ENLEM": 41.05,
                            "H_OTOBUSKONUM_BOYLAM": 29.05,
                            "H_OTOBUSKONUM_HIZ": 28,
                            "H_OTOBUSKONUM_KAYITZAMANI": "14:30:00",
                        }
                    ]
                return []
            return []

        with (
            patch.object(client, "_ntc_call", side_effect=mock_ntc_call),
            patch.object(client, "ensure_fleet_fresh", AsyncMock(side_effect=IettApiError("down"))),
        ):
            arrs = await client.get_stop_arrivals("260211")

        assert len(arrs) == 3
        # B-101 enriched from missing-plate lookup
        assert arrs[0].plate == "34 AB 101"
        assert arrs[0].lat == 41.05
        assert arrs[0].speed_kmh == 28
        assert arrs[0].amenities.bicycle is True
        assert arrs[0].depar_code == "D2886"
        assert arrs[0].is_true_depar is True
        assert arrs[0].prediction_type == "live"
        assert arrs[0].stop_order == 5
        assert arrs[0].data_source == "ntcapi_ybs"
        # B-102 was negative-cached (None), fake depar -> False, scheduled
        assert arrs[1].plate is None
        assert arrs[1].is_true_depar is False
        assert arrs[1].prediction_type == "scheduled"
        assert client._get_cached_plate("B-102") == (True, None)
        # B-103 was 3rd (beyond cap of 2) so never queried; uncached depar -> is_true_depar=None
        assert arrs[2].plate is None
        assert arrs[2].is_true_depar is None
        # B-101 & B-103 were harvested into RAM fleet!
        assert "B-101" in client._fleet_by_kapino
        assert "B-103" in client._fleet_by_kapino
        queried_kapinos = [
            c["data"]["AKYOLBILYENI.K_ARAC.KAPINUMARASI"]
            for c in ntc_calls
            if c["alias"] == "mainGetBusLocation_basic"
        ]
        assert "B-103" not in queried_kapinos

    async def test_fetch_ntc_bus_location_deduplicates_unhyphenated(
        self, client: IettClient
    ) -> None:
        calls: list[str] = []

        async def mock_ntc(alias: str, data: dict[str, Any]) -> Any:
            calls.append(data["AKYOLBILYENI.K_ARAC.KAPINUMARASI"])
            return []

        with patch.object(client, "_ntc_call", side_effect=mock_ntc):
            res = await client._fetch_ntc_bus_location("12345")
        assert res is None
        assert calls == ["12345"]  # queried ONCE, not twice!

    async def test_get_route_buses_stop_resolution_and_depar_guard(
        self, client: IettClient
    ) -> None:
        route_rows = [
            {
                "HAT_ID": 500,
                "GUZERGAH_GUZERGAH_KODU": "500T_G_D0",
                "GUZERGAH_SEGMENT_SIRA": 1,
                "DURAK_ID": 10,
                "DURAK_DURAK_KODU": "301001",
                "DURAK_ADI": "CANON STOP 1",
            },
            {
                "HAT_ID": 500,
                "GUZERGAH_GUZERGAH_KODU": "500T_G_D0",
                "GUZERGAH_SEGMENT_SIRA": 2,
                "DURAK_ID": 20,
                "DURAK_DURAK_KODU": "301002",
                "DURAK_ADI": "CANON STOP 2",
            },
            {
                "HAT_ID": 500,
                "GUZERGAH_GUZERGAH_KODU": "500T_G_D12",
                "GUZERGAH_SEGMENT_SIRA": 1,
                "DURAK_ID": 30,
                "DURAK_DURAK_KODU": "301099",
                "DURAK_ADI": "DEPAR STOP 1",
            },
        ]
        point_passing = [
            # Bus 1: resolved via primary DURAK_ID + merged with SOAP
            {
                "K_ARAC_KAPINUMARASI": "C-1753",
                "ENLEM": 41.045,
                "BOYLAM": 29.002,
                "K_GUZERGAH_GUZERGAHKODU": "500T_G_D0",
                "H_GOREV_DURAK_GECIS_DURAKID": 10,
                "H_GOREV_DURAK_GECIS_SIRANO": 1,
                "SISTEMSAATI": "2026-04-12T14:31:00+0000",
                "H_GOREV_D_G_GECISZAMANI": "2026-04-12T14:30:00+0000",
            },
            # Bus 2: non-canonical depar seq=2 NOT in by_variant_seq -> MUST NOT fallback to canonical!
            {
                "K_ARAC_KAPINUMARASI": "C-2000",
                "ENLEM": 41.050,
                "BOYLAM": 29.010,
                "K_GUZERGAH_GUZERGAHKODU": "500T_G_D12",
                "H_GOREV_DURAK_GECIS_SIRANO": 2,
                "SISTEMSAATI": "2026-04-12T14:31:00+0000",
                "H_GOREV_D_G_GECISZAMANI": "2026-04-12T14:30:30+0000",
            },
            # Bus 3: non-canonical depar seq=1 IS in by_variant_seq
            {
                "K_ARAC_KAPINUMARASI": "C-2001",
                "ENLEM": 41.051,
                "BOYLAM": 29.011,
                "K_GUZERGAH_GUZERGAHKODU": "500T_G_D12",
                "H_GOREV_DURAK_GECIS_SIRANO": 1,
            },
            # Bus 4: empty guzergah + YON="G" -> falls back to canonical dir seq=2!
            {
                "K_ARAC_KAPINUMARASI": "C-2002",
                "ENLEM": 41.052,
                "BOYLAM": 29.012,
                "K_GUZERGAH_GUZERGAHKODU": "",
                "YON": "G",
                "H_GOREV_DURAK_GECIS_SIRANO": 2,
            },
        ]

        async def mock_ntc(alias: str, data: dict[str, Any]) -> Any:
            if alias == "mainGetRoute":
                return route_rows
            if alias == "ybs":
                return point_passing
            return []

        client._cache_plate("C-2000", "34 ZZ 2000")

        with (
            patch.object(client, "_ntc_call", side_effect=mock_ntc),
            aioresponses() as m,
        ):
            m.post(SOAP_FLEET_RE, body=SOAP_ROUTE_FLEET_XML)
            m.post(SOAP_FLEET_RE, body=SOAP_FLEET_XML)
            buses = await client.get_route_buses("500T")

        by_k = {b.kapino: b for b in buses}
        assert by_k["C-1753"].last_stop_code == "301001"
        assert by_k["C-1753"].last_stop_name == "CANON STOP 1"
        assert by_k["C-1753"].last_stop_passed_at == "14:30:00"
        assert by_k["C-1753"].last_stop_passed_age_s == 60
        assert by_k["C-1753"].is_true_depar is False
        assert by_k["C-1753"].route_name == "TUZLA - CEVİZLİBAĞ"

        # Non-canonical depar MUST NOT resolve to CANON STOP 2!
        assert by_k["C-2000"].is_true_depar is True
        assert by_k["C-2000"].last_stop_code is None
        assert by_k["C-2000"].last_stop_name is None
        assert by_k["C-2000"].plate == "34 ZZ 2000"  # from plate cache!

        assert by_k["C-2001"].last_stop_code == "301099"
        assert by_k["C-2001"].last_stop_name == "DEPAR STOP 1"
        assert by_k["C-2002"].last_stop_code == "301002"
        assert by_k["C-2002"].last_stop_name == "CANON STOP 2"

    async def test_route_stops_cache_eviction_and_errors(self, client: IettClient) -> None:
        assert await client.get_route_stops("") is None
        with patch.object(client, "_ntc_call", AsyncMock(side_effect=IettApiError("err"))):
            assert await client.get_route_stops("ERR1") is None

        with patch("custom_components.iett.client.MAX_ROUTE_STOPS_CACHE", 2):
            for idx in range(3):
                with patch.object(
                    client,
                    "_ntc_call",
                    AsyncMock(
                        return_value=[
                            {
                                "HAT_ID": 100 + idx,
                                "GUZERGAH_GUZERGAHKODU": f"R{idx}_G_D0",
                                "GUZERGAH_SEGMENT_SIRA": 1,
                                "DURAK_ID": idx,
                                "DURAK_DURAK_KODU": f"10000{idx}",
                                "DURAK_ADI": f"STOP {idx}",
                            }
                        ]
                    ),
                ):
                    await client.get_route_stops(f"R{idx}")
            assert len(client._route_stops_cache) == 2
            assert "R0" not in client._route_stops_cache
            # Cache hit path
            hit = await client.get_route_stops("R2")
            assert hit is not None and hit.hat_id == 102
        assert MAX_ROUTE_STOPS_CACHE == 100

    async def test_announcements_degraded_preserves_cache_and_recovers(
        self, client: IettClient
    ) -> None:
        # 1. Initial failure -> empty + degraded=True, does NOT cache empty []
        with aioresponses() as m:
            m.post(SOAP_ANNS_RE, status=500, body="Server error")
            anns, degraded = await client.get_announcements_with_status("500T")
        assert anns == []
        assert degraded is True
        assert client._announcements_cache is None

        # 2. Succeeds -> caches announcements + degraded=False
        with aioresponses() as m:
            m.post(SOAP_ANNS_RE, body=SOAP_ANNOUNCEMENTS_XML)
            anns, degraded = await client.get_announcements_with_status("500T")
        assert len(anns) == 1
        assert degraded is False

        # 3. Expire TTL, then fail -> preserves previous announcements with 60s retry window
        client._announcements_cache = (
            time.monotonic() - ANNOUNCEMENT_RAM_CACHE_TTL - 10,
            client._announcements_cache[1],
        )
        with aioresponses() as m:
            m.post(SOAP_ANNS_RE, status=500, body="Temporary error")
            anns_stale, degraded_stale = await client.get_announcements_with_status("500T")
        assert len(anns_stale) == 1
        assert degraded_stale is True
        # Immediate second call uses preserved cache without hitting SOAP
        anns_all, degraded_all = await client.get_announcements_with_status()
        assert len(anns_all) == 1
        assert degraded_all is True

    async def test_client_additional_branches(self, client: IettClient) -> None:
        # Traffic non-dict
        with aioresponses() as m:
            m.get(TKM_RE, payload=["unexpected"])
            assert await client.get_traffic_indices() == (0, 0, 0)

        # Ensure fleet fallback to cached fleet on SOAP error
        client._fleet_by_kapino = {"C-1753": BusPosition(kapino="C-1753")}
        client._fleet_updated_mono = 0.0
        with aioresponses() as m:
            m.post(SOAP_FLEET_RE, status=500)
            assert await client.ensure_fleet_fresh() == 1

        # Root status partial & total failure
        with (
            patch.object(client, "get_traffic_indices", AsyncMock(side_effect=IettApiError("t"))),
            patch.object(client, "ensure_fleet_fresh", AsyncMock(side_effect=IettApiError("f"))),
        ):
            with pytest.raises(IettApiError):
                await client.get_root_status()

        with (
            patch.object(client, "get_traffic_indices", AsyncMock(side_effect=IettApiError("t"))),
            patch.object(client, "ensure_fleet_fresh", AsyncMock(return_value=10)),
        ):
            rs = await client.get_root_status()
            assert rs.traffic_overall == 0
            assert rs.active_fleet_count == 10

        # NTC auth missing access_token & HTTP failure
        with aioresponses() as m:
            m.post(NTC_TOKEN_RE, payload={"no_token": True})
            with pytest.raises(IettApiError, match="missing access_token"):
                await client._ensure_token()

        with aioresponses() as m:
            m.post(NTC_TOKEN_RE, status=500)
            with pytest.raises(IettApiError, match="NTCAPI auth failed"):
                await client._ensure_token()

        # get_stop_metadata NTC coordinates & SOAP KoordinatX/Y fallback & caching
        client._stop_metadata_cache.clear()
        with aioresponses() as m:
            m.post(NTC_TOKEN_RE, payload=NTC_AUTH_JSON)
            m.post(
                NTC_SERVICE_RE,
                payload=[
                    {
                        "DURAK_ADI": "NTC STOP",
                        "DURAK_YON_BILGISI": "KADIKÖY",
                        "DURAK_GEOLOC": {"x": "29.02", "y": "40.99"},
                    }
                ],
            )
            m.post(SOAP_STOP_RE, status=500)
            m.get(REST_STATION_DETAIL_RE, status=500)
            meta = await client.get_stop_metadata("999001")
        assert meta.name == "NTC STOP"
        assert meta.latitude == 40.99
        # Second call hits cache
        assert (await client.get_stop_metadata("999001")).name == "NTC STOP"

        # SOAP KoordinatX/Y comma decimal fallback
        with aioresponses() as m:
            m.post(NTC_SERVICE_RE, payload=[])
            m.post(
                SOAP_STOP_RE,
                body=(
                    '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
                    '<soap:Body><GetDurak_jsonResult xmlns="http://tempuri.org/">'
                    '[{"DurakAdi": "KXY", "KoordinatX": "29,1", "KoordinatY": "41,1"}]'
                    "</GetDurak_jsonResult></soap:Body></soap:Envelope>"
                ),
            )
            m.get(REST_STATION_DETAIL_RE, body="<div/>")
            meta2 = await client.get_stop_metadata("999002")
        assert meta2.latitude == 41.1
        assert meta2.longitude == 29.1

        # get_routes_at_stop cache hit & error
        with aioresponses() as m:
            m.get(REST_ROUTE_STATION_RE, status=500)
            assert await client.get_routes_at_stop("999003") == []
        assert await client.get_routes_at_stop("999003") == []  # cached

        # get_route_schedule cache hit, get_route_variants, and error
        with aioresponses() as m:
            m.post(SOAP_SCHEDULE_RE, body=SOAP_SCHEDULE_XML)
            variants = await client.get_route_variants("500T")
        assert variants == ["500T_D_D0", "500T_G_D0", "500T_G_D12"]
        with aioresponses() as m:
            m.post(SOAP_SCHEDULE_RE, status=500)
            assert await client.get_route_schedule("ERR_SCHED") == []

        # get_vehicle_status empty kapino & plate cache fallback
        assert await client.get_vehicle_status("") is None
        client._fleet_by_kapino["Z-900"] = BusPosition(
            kapino="Z-900", latitude=41.0, longitude=29.0
        )
        client._fleet_updated_mono = time.monotonic()
        client._cache_plate("Z-900", "34 ZZ 900")
        with patch.object(client, "_fetch_ntc_bus_location", AsyncMock(return_value=None)):
            veh = await client.get_vehicle_status("Z-900")
        assert veh is not None
        assert veh.plate == "34 ZZ 900"


# =====================================================================
# 4. Coordinator, Config Flow, Diagnostics, Platforms & WS Coverage
# =====================================================================


class TestCoordinatorAndConfigFlowV053:
    async def test_coordinator_route_sorting_dedup_g0_and_degraded(self) -> None:
        hass = MagicMock()
        client = MagicMock()
        client.get_route_buses = AsyncMock(return_value=[])
        client.get_route_schedule = AsyncMock(
            return_value=[
                # Earlier today -> wraps to next day
                ScheduledDeparture(
                    route_code="15TY",
                    route_variant="15TY_G_G0",
                    direction="G",
                    day_type="H",
                    departure_time="08:00",
                ),
                # Duplicate timestamp across depar & canonical -> dedup keeps canonical
                ScheduledDeparture(
                    route_code="15TY",
                    route_variant="15TY_G_D12",
                    direction="G",
                    day_type="H",
                    departure_time="14:15",
                ),
                ScheduledDeparture(
                    route_code="15TY",
                    route_variant="15TY_G_G0",
                    direction="G",
                    day_type="H",
                    departure_time="14:15",
                ),
                ScheduledDeparture(
                    route_code="15TY",
                    route_variant="15TY_D_D0",
                    direction="D",
                    day_type="H",
                    departure_time="14:15",
                ),
                ScheduledDeparture(
                    route_code="15TY",
                    route_variant="15TY_G_D0",
                    direction="G",
                    day_type="H",
                    departure_time="bad:time",
                ),
            ]
        )
        client.get_announcements_with_status = AsyncMock(return_value=([], True))

        entry = MagicMock()
        entry.entry_id = "route_sort"
        entry.data = {
            CONF_FEED_TYPE: FEED_ROUTE,
            CONF_ROUTE_CODE: "15TY",
            CONF_INCLUDE_ACTIVE_BUSES: True,
            CONF_INCLUDE_SCHEDULE: True,
            CONF_INCLUDE_ANNOUNCEMENTS: True,
            CONF_DEPAR_MODE: DEPAR_MODE_BASE_ONLY,
        }
        coord = IettEntryCoordinator(hass, entry, client)

        fixed_now = datetime(2026, 4, 13, 14, 0, tzinfo=ISTANBUL_TZ)  # Monday -> H
        with patch("custom_components.iett.coordinator.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_now
            data = await coord._async_update_data()

        assert data["announcements_degraded"] is True
        assert data["next_dep_g_min"] == 15
        assert data["next_dep_g_time"] == "14:15"
        assert data["next_dep_d_min"] == 15
        # _G0 kept under DEPAR_MODE_BASE_ONLY, duplicate ("G", "14:15") deduplicated, 14:15 before wrapped 08:00
        times_dirs = [(d["direction"], d["departure_time"]) for d in data["upcoming_departures"]]
        assert times_dirs[:3] == [("D", "14:15"), ("G", "14:15"), ("G", "08:00")]

        # DEPAR_MODE_SELECTED with non-matching selection falls back to full schedule
        entry.data[CONF_DEPAR_MODE] = DEPAR_MODE_SELECTED
        entry.data[CONF_SELECTED_DEPARS] = ["NON_EXISTENT"]
        with patch("custom_components.iett.coordinator.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_now
            data2 = await coord._async_update_data()
        assert len(data2["upcoming_departures"]) >= 3

        # Route with all toggles False
        entry.data = {
            CONF_FEED_TYPE: FEED_ROUTE,
            CONF_ROUTE_CODE: "15TY",
            CONF_INCLUDE_ACTIVE_BUSES: False,
            CONF_INCLUDE_SCHEDULE: False,
            CONF_INCLUDE_ANNOUNCEMENTS: False,
        }
        data_min = await coord._async_update_data()
        assert data_min["next_dep_g_min"] is None

    async def test_coordinator_root_stop_bicycle_and_errors(self) -> None:
        hass = MagicMock()
        client = MagicMock()
        client.get_root_status = AsyncMock(return_value=RootStatus(10, 12, 8, 999))
        entry_root = MagicMock()
        entry_root.entry_id = "r1"
        entry_root.data = {CONF_FEED_TYPE: FEED_ROOT}
        coord_root = IettEntryCoordinator(hass, entry_root, client)
        assert (await coord_root._async_update_data())["active_fleet_count"] == 999

        # Unknown feed_type & IettApiError
        entry_bad = MagicMock()
        entry_bad.entry_id = "bad"
        entry_bad.data = {CONF_FEED_TYPE: "invalid_type"}
        with pytest.raises(UpdateFailed):
            await IettEntryCoordinator(hass, entry_bad, client)._async_update_data()

        client.get_root_status = AsyncMock(side_effect=IettApiError("boom"))
        with pytest.raises(UpdateFailed):
            await coord_root._async_update_data()

        # Stop bicycle amenity + additive telemetry fields
        client.get_stop_arrivals = AsyncMock(
            return_value=[
                Arrival(
                    route_code="15TY",
                    destination="ÜSKÜDAR",
                    eta_minutes=4,
                    kapino="C-1753",
                    amenities=Amenities(bicycle=True),
                    route_variant="15TY_D_D2886",
                    depar_code="D2886",
                    is_true_depar=True,
                    prediction_type="scheduled",
                    stop_order=7,
                    data_source="ntcapi_ybs",
                )
            ]
        )
        entry_stop = MagicMock()
        entry_stop.entry_id = "s1"
        entry_stop.data = {CONF_FEED_TYPE: FEED_STOP, CONF_STOP_CODE: "260211"}
        stop_data = await IettEntryCoordinator(hass, entry_stop, client)._async_update_data()
        v = stop_data["vehicles"][0]
        assert v["amenities_summary"] == "Bisiklet"
        assert v["route_variant"] == "15TY_D_D2886"
        assert v["depar_code"] == "D2886"
        assert v["is_true_depar"] is True
        assert v["prediction_type"] == "scheduled"
        assert v["stop_order"] == 7
        assert v["data_source"] == "ntcapi_ybs"

    async def test_config_flow_stop_codes_and_error_branches(self, hass: MagicMock) -> None:
        client = MagicMock()
        client.get_stop_metadata = AsyncMock(
            return_value=StopMetadata(
                dcode="260211", name="ÜSKÜDAR", direction="KADIKÖY", district="Üsküdar"
            )
        )
        client.get_routes_at_stop = AsyncMock(return_value=["15TY"])
        client.search_stops = AsyncMock(
            return_value=[
                StopMetadata(
                    dcode="260211", name="ÜSKÜDAR", direction="KADIKÖY", district="Üsküdar"
                )
            ]
        )
        client.search_routes = AsyncMock(return_value=[])
        client.get_route_variants = AsyncMock(return_value=[])

        flow = IettConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._client = client

        # Direct code with leading '#'
        res_hash = await flow.async_step_stop({"stop_query": "#260211"})
        assert res_hash["step_id"] == "stop_config"
        assert flow._selected_stop_code == "260211"

        # 5-digit and 7-digit codes
        res_5 = await flow.async_step_stop({"stop_query": "12345"})
        assert res_5["step_id"] == "stop_config"
        res_7 = await flow.async_step_stop({"stop_query": "1234567"})
        assert res_7["step_id"] == "stop_config"

        # Hash-only query -> invalid_stop_query
        res_bad = await flow.async_step_stop({"stop_query": "###"})
        assert res_bad["errors"]["base"] == "invalid_stop_query"

        # Single search match jumps straight to stop_config
        res_single = await flow.async_step_stop({"stop_query": "Üsküdar"})
        assert res_single["step_id"] == "stop_config"

        # Multiple search results with direction+district formatting
        client.search_stops = AsyncMock(
            return_value=[
                StopMetadata(dcode="1", name="A", direction="G", district="D1"),
                StopMetadata(dcode="2", name="B"),
            ]
        )
        res_multi = await flow.async_step_stop({"stop_query": "Multi"})
        assert res_multi["step_id"] == "stop_select"

        # Error branches
        client.get_stop_metadata = AsyncMock(side_effect=RuntimeError("net"))
        res_err = await flow.async_step_stop({"stop_query": "260211"})
        assert res_err["errors"]["base"] == "stop_fetch_failed"

        client.search_stops = AsyncMock(side_effect=RuntimeError("search err"))
        res_serr = await flow.async_step_stop({"stop_query": "Üsküdar"})
        assert res_serr["errors"]["base"] == "search_failed"

        # Route flow branches: empty, single non-exact, empty-search direct fallback, exception
        res_r_empty = await flow.async_step_route({"route_query": ""})
        assert res_r_empty["errors"]["base"] == "invalid_route_query"

        client.search_routes = AsyncMock(
            return_value=[RouteSearchResult(hat_kodu="15TY", name="TOKİ")]
        )
        res_r_one = await flow.async_step_route({"route_query": "TOKİ"})
        assert res_r_one["step_id"] == "route_config"

        client.search_routes = AsyncMock(return_value=[])
        res_r_direct = await flow.async_step_route({"route_query": "99X"})
        assert res_r_direct["step_id"] == "route_config"

        client.search_routes = AsyncMock(side_effect=RuntimeError("route err"))
        res_r_err = await flow.async_step_route({"route_query": "500T"})
        assert res_r_err["errors"]["base"] == "route_search_failed"

        # _get_client fallback via async_get_clientsession & async_get_options_flow
        flow2 = IettConfigFlow()
        flow2.hass = hass
        with patch(
            "custom_components.iett.config_flow.async_get_clientsession", return_value=MagicMock()
        ):
            c = flow2._get_client()
            assert isinstance(c, IettClient)

        root_entry = MagicMock()
        root_entry.data = {CONF_FEED_TYPE: FEED_ROOT}
        opt = IettConfigFlow.async_get_options_flow(root_entry)
        assert isinstance(opt, IettOptionsFlowHandler)
        opt.hass = hass
        res_opt = await opt.async_step_init()
        assert res_opt["type"] == data_entry_flow.FlowResultType.FORM

    async def test_diagnostics_with_real_client_and_fallback_redactor(
        self, hass: MagicMock, client: IettClient
    ) -> None:
        entry = MagicMock()
        entry.entry_id = "diag_real"
        entry.version = 2
        entry.domain = DOMAIN
        entry.title = "Test"
        entry.data = {CONF_FEED_TYPE: FEED_ROOT, "stop_lat": 41.0}
        entry.options = {}

        hass.data[DOMAIN] = {"client": client, "diag_real": None}
        res = await async_get_config_entry_diagnostics(hass, entry)
        assert res["coordinator_data"] is None
        assert res["engine_status"]["bus_count"] == 0
        assert res["engine_status"]["is_full_snapshot"] is False
        assert res["engine_status"]["stale"] is True
        assert res["engine_status"]["plate_cache_size"] == 0
        assert res["engine_status"]["route_stops_cached_routes"] == 0

        # Fallback _redact_data when homeassistant.components.diagnostics raises ImportError
        orig_import = builtins.__import__

        def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "homeassistant.components.diagnostics":
                raise ImportError("missing")
            return orig_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=fake_import):
            redacted = _redact_data(
                {"latitude": 41.0, "nested": [{"lon": 29.0, "safe": "ok"}]}, TO_REDACT
            )
        assert redacted == {
            "latitude": "**REDACTED**",
            "nested": [{"lon": "**REDACTED**", "safe": "ok"}],
        }

    async def test_sensor_tracker_binary_sensor_and_ws_coverage(self, hass: MagicMock) -> None:
        dev = DeviceInfo(identifiers={(DOMAIN, "cov")})
        none_coord = MagicMock(data=None)

        # Binary sensor empty & non-route setup
        entry_bs = MagicMock(entry_id="bs1", data={CONF_FEED_TYPE: FEED_ROOT})
        hass.data[DOMAIN] = {"bs1": none_coord}
        bs_list: list[Any] = []
        await binary_sensor_setup_entry(hass, entry_bs, bs_list.extend)
        assert bs_list == []
        entry_bs_off = MagicMock(
            entry_id="bs2", data={CONF_FEED_TYPE: FEED_ROUTE, CONF_INCLUDE_ANNOUNCEMENTS: False}
        )
        hass.data[DOMAIN]["bs2"] = none_coord
        await binary_sensor_setup_entry(hass, entry_bs_off, bs_list.extend)
        assert bs_list == []
        bs = IettRouteAlertBinarySensor(none_coord, entry_bs, dev)
        assert bs.is_on is False

        # Root sensors with None data & strict recorder guardrail
        assert (
            IettRootTrafficSensor(none_coord, "traffic_overall", "u1", "T", dev).native_value
            is None
        )
        fleet_s = IettRootFleetSizeSensor(none_coord, "u2", "F", dev)
        assert fleet_s.native_value is None
        assert fleet_s.extra_state_attributes == {}

        # Stop sensors with all attributes, empty vehicles, eta<=0, eta None
        entry_stop_all = MagicMock(
            entry_id="st_all",
            data={
                CONF_FEED_TYPE: FEED_STOP,
                CONF_STOP_CODE: "260211",
                CONF_STOP_NAME: "ÜSKÜDAR",
                CONF_VEHICLE_LIMIT_MODE: LIMIT_MODE_ALL,
                CONF_STOP_ATTRIBUTES: ALL_STOP_ATTRIBUTE_OPTIONS,
            },
        )
        veh_full = {
            ATTR_OPT_HATNO: "15TY",
            ATTR_OPT_PLAKA: "34 AB 101",
            ATTR_OPT_ETA: 0,
            ATTR_OPT_ETA_MMSS: "14:30",
            ATTR_OPT_COORDS: "41.0, 29.0",
            "latitude": 41.0,
            "longitude": 29.0,
            ATTR_OPT_DIST_STOP: 100,
            ATTR_OPT_DIST_CUSTOM: 200,
            ATTR_OPT_SPEED: 30,
            "speed_unit": "km/h",
            "amenities": {"bicycle": True},
            "amenities_summary": "Bisiklet",
            "route_variant": "15TY_D_D2886",
            "depar_code": "D2886",
            "is_true_depar": True,
            "prediction_type": "live",
            "stop_order": 3,
            "data_source": "ntcapi_ybs",
        }
        gen_none = IettStopGeneralSensor(none_coord, entry_stop_all, dev)
        assert gen_none.native_value == 0
        gen_full = IettStopGeneralSensor(
            MagicMock(data={"arriving_count": 1, "vehicles": [veh_full]}), entry_stop_all, dev
        )
        gen_veh = gen_full.extra_state_attributes["vehicles"][0]
        assert gen_veh["depar_code"] == "D2886"
        assert gen_veh["amenities_summary"] == "Bisiklet"
        assert gen_veh[ATTR_OPT_DIST_CUSTOM] == 200

        obj_none = IettStopVehicleObjectSensor(none_coord, entry_stop_all, dev, slot=1)
        assert obj_none.native_value == "Yok"
        assert obj_none.extra_state_attributes == {}
        obj_empty = IettStopVehicleObjectSensor(
            MagicMock(data={"vehicles": []}), entry_stop_all, dev, slot=1
        )
        assert obj_empty.native_value == "Yok"
        obj_eta0 = IettStopVehicleObjectSensor(
            MagicMock(data={"vehicles": [veh_full]}), entry_stop_all, dev, slot=1
        )
        assert obj_eta0.native_value == "15TY (Yaklaşıyor)"
        assert obj_eta0.extra_state_attributes["is_true_depar"] is True
        obj_eta_none = IettStopVehicleObjectSensor(
            MagicMock(data={"vehicles": [{"hatno": "15TY"}]}), entry_stop_all, dev, slot=1
        )
        assert obj_eta_none.native_value == "15TY"

        slot_attr_none = IettStopSlotAttrSensor(none_coord, entry_stop_all, dev, 1, "hatno", "H")
        assert slot_attr_none.native_value is None
        slot_attr_oob = IettStopSlotAttrSensor(
            MagicMock(data={"vehicles": []}), entry_stop_all, dev, 2, "hatno", "H"
        )
        assert slot_attr_oob.native_value is None

        # Route & Vehicle sensors with None data
        entry_r = MagicMock(
            entry_id="r_none", data={CONF_FEED_TYPE: FEED_ROUTE, CONF_ROUTE_CODE: "15TY"}
        )
        rb = IettRouteActiveBusesSensor(none_coord, entry_r, dev)
        assert rb.native_value == 0 and rb.extra_state_attributes == {}
        rb_ok = IettRouteActiveBusesSensor(
            MagicMock(
                data={"active_buses_count": 1, "gidis_count": 1, "donus_count": 0, "buses": []}
            ),
            entry_r,
            dev,
        )
        assert rb_ok.extra_state_attributes["gidis_count"] == 1
        rd = IettRouteDepartureSensor(none_coord, entry_r, dev, "G", "Dep")
        assert rd.native_value is None and rd.extra_state_attributes == {}

        entry_v = MagicMock(
            entry_id="v_none", data={CONF_FEED_TYPE: FEED_VEHICLE, CONF_KAPINO: "C-1"}
        )
        assert IettVehiclePlateSensor(none_coord, entry_v, dev).native_value is None
        vc_none = IettVehicleCoordsSensor(none_coord, entry_v, dev)
        assert vc_none.extra_state_attributes == {}
        vc_online_no_coords = IettVehicleCoordsSensor(
            MagicMock(data={"online": True, "latitude": None, "longitude": None}), entry_v, dev
        )
        assert vc_online_no_coords.native_value == "Bilinmiyor"
        assert "online" in vc_online_no_coords.extra_state_attributes
        vs_none = IettVehicleSpeedSensor(none_coord, entry_v, dev)
        assert vs_none.native_value is None and vs_none.native_unit_of_measurement == "km/h"
        vs_mph = IettVehicleSpeedSensor(
            MagicMock(data={"speed": 10, "speed_unit": "mph"}), entry_v, dev
        )
        assert vs_mph.native_unit_of_measurement == "mph"
        vr_none = IettVehicleRouteSensor(none_coord, entry_v, dev)
        assert vr_none.native_value == "Bilinmiyor" and vr_none.extra_state_attributes == {}
        vr_off = IettVehicleRouteSensor(MagicMock(data={"online": False}), entry_v, dev)
        assert vr_off.native_value == "Seferde Değil"
        assert "online" in vr_off.extra_state_attributes

        # sensor async_setup_entry branches: stop with minimal attrs, route with G/D filters & toggles off
        hass.data[DOMAIN] = {
            "root_sensors_created": True,
            "root_coordinator": none_coord,
            "st_min": none_coord,
            "rt_g": none_coord,
            "rt_d": none_coord,
            "rt_none": none_coord,
        }
        e_st_min = MagicMock(
            entry_id="st_min",
            data={CONF_FEED_TYPE: FEED_STOP, CONF_STOP_CODE: "1", CONF_STOP_ATTRIBUTES: []},
        )
        e_rt_g = MagicMock(
            entry_id="rt_g",
            data={
                CONF_FEED_TYPE: FEED_ROUTE,
                CONF_ROUTE_CODE: "15TY",
                CONF_DIRECTION_FILTER: DIR_FILTER_G,
            },
        )
        e_rt_d = MagicMock(
            entry_id="rt_d",
            data={
                CONF_FEED_TYPE: FEED_ROUTE,
                CONF_ROUTE_CODE: "15TY",
                CONF_DIRECTION_FILTER: DIR_FILTER_D,
            },
        )
        e_rt_none = MagicMock(
            entry_id="rt_none",
            data={
                CONF_FEED_TYPE: FEED_ROUTE,
                CONF_ROUTE_CODE: "15TY",
                CONF_INCLUDE_ACTIVE_BUSES: False,
                CONF_INCLUDE_ANNOUNCEMENTS: False,
                CONF_INCLUDE_SCHEDULE: False,
            },
        )
        out: list[Any] = []
        for e in (e_st_min, e_rt_g, e_rt_d, e_rt_none):
            await sensor_setup_entry(hass, e, out.extend)
        assert len(out) >= 4

        # Device tracker coverage (None data, all stop attrs, setup_entry non-matching)
        vt_none = IettVehicleTracker(none_coord, entry_v, dev, "C-1")
        assert (
            vt_none.latitude is None
            and vt_none.longitude is None
            and vt_none.extra_state_attributes == {}
        )
        st_none = IettStopSlotTrackerEntity(none_coord, entry_stop_all, dev, slot=1)
        assert (
            st_none.latitude is None
            and st_none.longitude is None
            and st_none.extra_state_attributes == {}
        )
        st_oob = IettStopSlotTrackerEntity(
            MagicMock(data={"vehicles": []}), entry_stop_all, dev, slot=2
        )
        assert st_oob.extra_state_attributes == {}
        st_full = IettStopSlotTrackerEntity(
            MagicMock(data={"vehicles": [veh_full]}), entry_stop_all, dev, slot=1
        )
        st_attrs = st_full.extra_state_attributes
        assert st_attrs["depar_code"] == "D2886"
        assert st_attrs[ATTR_OPT_COORDS] == "41.0, 29.0"
        assert st_attrs[ATTR_OPT_DIST_CUSTOM] == 200
        assert st_attrs["amenities_summary"] == "Bisiklet"

        dt_out: list[Any] = []
        hass.data[DOMAIN]["dt_skip"] = none_coord
        await tracker_setup_entry(
            hass,
            MagicMock(entry_id="dt_skip", data={CONF_FEED_TYPE: FEED_ROOT}),
            dt_out.extend,
        )
        await tracker_setup_entry(
            hass,
            MagicMock(
                entry_id="dt_skip",
                data={CONF_FEED_TYPE: FEED_STOP, CONF_STOP_ATTRIBUTES: [ATTR_OPT_HATNO]},
            ),
            dt_out.extend,
        )
        assert dt_out == []

        # WebSocket not_loaded & api_error paths + additive v0.5.3 fields
        conn = MagicMock()
        hass.data[DOMAIN] = {}
        await _call_ws(ws_get_stop_board, hass, conn, {"id": 1, "stop_code": "260211"})
        await _call_ws(ws_get_route_board, hass, conn, {"id": 2, "route_code": "15TY"})
        await _call_ws(ws_get_vehicle_card, hass, conn, {"id": 3, "kapino": "C-1"})
        await _call_ws(ws_search, hass, conn, {"id": 4, "query": "500T", "search_type": "route"})
        assert conn.send_error.call_count == 4

        err_client = MagicMock()
        err_client.get_route_buses = AsyncMock(side_effect=IettApiError("e1"))
        err_client.get_vehicle_status = AsyncMock(side_effect=IettApiError("e2"))
        err_client.search_stops = AsyncMock(side_effect=IettApiError("e3"))
        hass.data[DOMAIN] = {"client": err_client}
        conn.send_error.reset_mock()
        await _call_ws(ws_get_route_board, hass, conn, {"id": 5, "route_code": "15TY"})
        await _call_ws(ws_get_vehicle_card, hass, conn, {"id": 6, "kapino": "C-1"})
        await _call_ws(ws_search, hass, conn, {"id": 7, "query": "test", "search_type": "stop"})
        assert conn.send_error.call_count == 3

        # Route board degraded flag + stop board additive fields
        ok_client = MagicMock()
        ok_client.get_stop_metadata = AsyncMock(
            return_value=StopMetadata(dcode="260211", name="ÜSKÜDAR")
        )
        ok_client.get_stop_arrivals = AsyncMock(
            return_value=[
                Arrival(
                    route_code="15TY",
                    route_variant="15TY_D_D2886",
                    depar_code="D2886",
                    is_true_depar=True,
                    prediction_type="live",
                    stop_order=4,
                    data_source="ntcapi_ybs",
                )
            ]
        )
        ok_client.get_route_buses = AsyncMock(return_value=[])
        ok_client.get_route_schedule = AsyncMock(return_value=[])
        ok_client.get_announcements_with_status = AsyncMock(return_value=([], True))
        hass.data[DOMAIN] = {"client": ok_client}
        conn.send_result.reset_mock()
        await _call_ws(ws_get_stop_board, hass, conn, {"id": 8, "stop_code": "260211"})
        stop_ws_res = conn.send_result.call_args[0][1]
        assert stop_ws_res["arrivals"][0]["depar_code"] == "D2886"
        assert stop_ws_res["arrivals"][0]["is_true_depar"] is True
        await _call_ws(ws_get_route_board, hass, conn, {"id": 9, "route_code": "15TY"})
        route_ws_res = conn.send_result.call_args[0][1]
        assert route_ws_res["announcements_degraded"] is True

    async def test_init_lifecycle_and_frontend_branches(self, hass: MagicMock) -> None:
        # Unloaded resources trigger async_load, object-style lovelace data, error handling
        mock_res = MagicMock()
        mock_res.loaded = False
        mock_res.async_load = AsyncMock()
        mock_res.async_items = AsyncMock(return_value=[])
        mock_res.async_create_item = AsyncMock()
        hass.data["lovelace"] = MagicMock(resources=mock_res)
        assert (
            await _async_register_lovelace_resource(hass, "/iett_static/iett-card.js?v=1") is True
        )
        mock_res.async_load.assert_awaited_once()

        # Exception inside lovelace registration returns False
        bad_res = MagicMock()
        bad_res.loaded = True
        bad_res.async_items = MagicMock(side_effect=RuntimeError("fail"))
        hass.data["lovelace"] = {"resources": bad_res}
        assert (
            await _async_register_lovelace_resource(hass, "/iett_static/iett-card.js?v=1") is False
        )

        # Frontend registration with legacy register_static_path & HA not running -> attaches listener
        hass.data.clear()
        hass.is_running = False
        hass.state = CoreState.starting
        hass.http = MagicMock(spec=["register_static_path"])
        hass.http.register_static_path = MagicMock(side_effect=RuntimeError("already"))
        listeners: list[Any] = []
        hass.bus = MagicMock()
        hass.bus.async_listen_once = MagicMock(side_effect=lambda _ev, cb: listeners.append(cb))

        with patch(
            "custom_components.iett._async_register_lovelace_resource",
            AsyncMock(side_effect=[False, True]),
        ):
            await _async_register_frontend(hass)
            assert len(listeners) == 1
            await listeners[0](None)
            assert hass.data[DOMAIN]["lovelace_resource_registered"] is True

        # Frontend registration when already running triggers background retry task
        hass.data.clear()
        hass.is_running = True
        hass.http = MagicMock()
        hass.http.async_register_static_paths = AsyncMock(side_effect=RuntimeError("exists"))
        scheduled_tasks: list[asyncio.Task[Any]] = []
        hass.async_create_task = MagicMock(
            side_effect=lambda coro: scheduled_tasks.append(asyncio.create_task(coro))
        )
        with (
            patch(
                "custom_components.iett._async_register_lovelace_resource",
                AsyncMock(side_effect=[False, True]),
            ),
            patch("custom_components.iett.asyncio.sleep", AsyncMock()),
        ):
            await _async_register_frontend(hass)
            await asyncio.gather(*scheduled_tasks)
        assert hass.data[DOMAIN]["lovelace_resource_registered"] is True

        # async_setup service call when client is absent
        hass.data[DOMAIN] = {}
        reg_services: dict[str, Any] = {}
        hass.services.async_register = lambda _d, name, fn: reg_services.setdefault(name, fn)
        with patch("custom_components.iett._async_register_frontend", AsyncMock()):
            await async_setup(hass, {})
        await reg_services["refresh_fleet"](MagicMock())

        # Unload releases root_sensors_owner
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        hass.data[DOMAIN] = {
            "e1": MagicMock(),
            "root_sensors_owner": "e1",
            "root_sensors_created": True,
        }
        e1 = MagicMock(entry_id="e1", version=2)
        assert await async_unload_entry(hass, e1) is True
        assert "root_sensors_owner" not in hass.data[DOMAIN]
        assert await async_migrate_entry(hass, e1) is True

        # _get_frontend_version fallback when files unreadable
        with (
            patch.object(Path, "read_text", side_effect=OSError("no")),
            patch.object(Path, "read_bytes", side_effect=OSError("no")),
        ):
            assert _get_frontend_version() == "2.1.2"

    def test_frontend_card_js_v053_invariants(self) -> None:
        js_path = (
            Path(__file__).parent.parent
            / "custom_components"
            / "iett"
            / "frontend"
            / "iett-card.js"
        )
        content = js_path.read_text(encoding="utf-8")
        assert 'aria-label="Bisiklet Aparatı"' in content
        assert "arr.depar_code && arr.is_true_depar !== false" in content
        assert ">DEPAR</span>" in content
        assert 'arr.prediction_type === "scheduled"' in content
        assert "<span>Planlı</span>" in content
        assert "Duyuru servisine şu an ulaşılamıyor" in content
        assert "if (this.isConnected)" in content
        assert "escapeHtml(" in content
        # Verify manifest version is valid semver
        manifest = json.loads((js_path.parent.parent / "manifest.json").read_text(encoding="utf-8"))
        version_parts = str(manifest["version"]).split(".")
        assert len(version_parts) >= 3 and all(p.isdigit() for p in version_parts)

    async def test_tahmintipi_both_directions_119_120_and_cold_stop_depar_warm(
        self, client: IettClient
    ) -> None:
        queried_yons: list[tuple[str, str]] = []

        async def mock_ntc(alias: str, data: dict[str, Any]) -> Any:
            if alias == "ybs":
                return [
                    {
                        "hatkodu": "15KB",
                        "hatadi": "KOZYATAĞI - BEYKOZ",
                        "guzergah": "15KB_G_D6642",
                        "dakika": 4,
                        "saat": "15:04",
                        "kapino": "M-4745",
                        "tahmintipi": 0,
                    },
                    {
                        "hatkodu": "15TY",
                        "hatadi": "TOKATKÖY - ÜMRANİYE",
                        "guzergah": "15TY_D_D2886",
                        "dakika": 6,
                        "saat": "15:06",
                        "kapino": "C-1047",
                        "tahmintipi": 1,
                    },
                ]
            if alias == "mainGetRoute":
                hk = str(data.get("HATYONETIM.HAT.HAT_KODU"))
                yon = str(data.get("HATYONETIM.GUZERGAH.YON"))
                queried_yons.append((hk, yon))
                if hk == "15KB" and yon == "119":
                    return [
                        {
                            "HAT_ID": 151,
                            "GUZERGAH_GUZERGAH_KODU": "15KB_G_D0",
                            "GUZERGAH_SEGMENT_SIRA": 1,
                            "DURAK_ID": 501,
                            "DURAK_DURAK_KODU": "260211",
                            "DURAK_ADI": "KAVACIK",
                        },
                        {
                            "HAT_ID": 151,
                            "GUZERGAH_GUZERGAH_KODU": "15KB_G_D6642",
                            "GUZERGAH_SEGMENT_SIRA": 1,
                            "DURAK_ID": 501,
                            "DURAK_DURAK_KODU": "260211",
                            "DURAK_ADI": "KAVACIK",
                        },
                    ]
                if hk == "15TY" and yon == "120":
                    return [
                        {
                            "HAT_ID": 152,
                            "GUZERGAH_GUZERGAH_KODU": "15TY_D_D0",
                            "GUZERGAH_SEGMENT_SIRA": 1,
                            "DURAK_ID": 601,
                            "DURAK_DURAK_KODU": "260211",
                            "DURAK_ADI": "KAVACIK",
                        },
                        {
                            "HAT_ID": 152,
                            "GUZERGAH_GUZERGAH_KODU": "15TY_D_D0",
                            "GUZERGAH_SEGMENT_SIRA": 2,
                            "DURAK_ID": 602,
                            "DURAK_DURAK_KODU": "260212",
                            "DURAK_ADI": "ÇAVUŞBAŞI",
                        },
                        {
                            "HAT_ID": 152,
                            "GUZERGAH_GUZERGAH_KODU": "15TY_D_D2886",
                            "GUZERGAH_SEGMENT_SIRA": 1,
                            "DURAK_ID": 601,
                            "DURAK_DURAK_KODU": "260211",
                            "DURAK_ADI": "KAVACIK",
                        },
                    ]
                return []
            return []

        assert client._route_stops_cache == {}
        with (
            patch.object(client, "_ntc_call", side_effect=mock_ntc),
            patch.object(client, "ensure_fleet_fresh", AsyncMock()),
        ):
            arrs = await client.get_stop_arrivals("260211")

        assert len(arrs) == 2
        # 1. Real YBS `tahmintipi` parsed into scheduled / live
        assert arrs[0].prediction_type == "scheduled"
        assert arrs[1].prediction_type == "live"
        # 2. Cold stop-arrivals warmed both routes across YON=119 (G) and YON=120 (D)
        assert ("15KB", "119") in queried_yons and ("15KB", "120") in queried_yons
        assert ("15TY", "119") in queried_yons and ("15TY", "120") in queried_yons
        # 3. 15KB_G_D6642 identical to 15KB_G_D0 -> False; 15TY_D_D2886 (inbound YON=120) divergent -> True
        assert arrs[0].is_true_depar is False
        assert arrs[1].is_true_depar is True
        assert client._route_stops_cache["15TY"].by_durak_id[602] == ("260212", "ÇAVUŞBAŞI")
