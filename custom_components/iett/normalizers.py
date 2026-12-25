"""Formatters, sanitizers, and mathematical utilities for the İETT integration."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

ISTANBUL_TZ = timezone(timedelta(hours=3))

# Strict Kapı No: 1-2 letters + dash + 3-5 digits (e.g. C-1753, A-001, M-1042)
_STRICT_KAPINO_RE = re.compile(r"^([A-Z]{1,2})-(\d{3,5})$")

# Flexible Kapı No pattern for raw API inputs (e.g. C1753, c 1753, A-001)
_FLEXIBLE_KAPINO_RE = re.compile(r"^([A-Z]{1,2})[\s-]*(\d+)$")

# Turkish vehicle plate pattern: 2 digits + 1-3 letters + 2-5 digits
_TR_PLATE_RE = re.compile(r"^(\d{2})([A-Z]{1,3})(\d{2,5})$")


def validate_strict_kapino(raw: Any) -> str | None:
    """Validate strict Kapı No format (X-NNNN / XX-NNNN).

    Returns uppercase formatted string if valid, otherwise None.
    Rejects plates, missing dashes, or invalid letter/digit combinations.
    """
    if raw is None:
        return None
    s = str(raw).strip().upper()
    if not s:
        return None
    match = _STRICT_KAPINO_RE.match(s)
    if match:
        return f"{match.group(1)}-{match.group(2)}"
    return None


def normalize_kapino(raw: Any) -> str | None:
    """Normalize raw Kapı No string into canonical X-ZZZZ format.

    Handles un-dashed or lowercase strings (e.g. 'c1753' -> 'C-1753').
    Returns clean string or None if input is empty/invalid.
    """
    if raw is None:
        return None
    s = str(raw).strip().upper()
    if not s:
        return None

    match = _FLEXIBLE_KAPINO_RE.match(s)
    if match:
        return f"{match.group(1)}-{match.group(2)}"
    return s


def normalize_plate(raw: Any) -> str | None:
    """Normalize Turkish license plate to canonical spaced format.

    Example: '34ho3448' -> '34 HO 3448', '34-tn-2229' -> '34 TN 2229'.
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None

    # Handle Turkish dotted/dotless i before uppercase conversion
    clean = s.replace("i", "I").replace("ı", "I").replace("İ", "I").replace("I\u0307", "I").upper()
    alphanumeric = re.sub(r"[^A-Z0-9]", "", clean)

    match = _TR_PLATE_RE.match(alphanumeric)
    if match:
        return f"{match.group(1)} {match.group(2)} {match.group(3)}"

    # Sanitized fallback for custom or test plates
    collapsed = re.sub(r"\s+", " ", clean).strip()
    return collapsed or None


def parse_son_konum(value: Any) -> tuple[float | None, float | None]:
    """Parse NTCAPI 'lon,lat' or 'lon;lat' string into (lat, lon).

    Note: Upstream NTCAPI emits longitude first, latitude second.
    Returns (lat, lon) or (None, None) if missing or zero coordinates.
    """
    if not value:
        return None, None
    try:
        text = str(value).strip()
        if not text:
            return None, None
        parts = re.split(r"[;,]", text)
        if len(parts) < 2:
            return None, None
        lon = float(parts[0].strip())
        lat = float(parts[1].strip())
        if lat == 0.0 and lon == 0.0:
            return None, None
        return lat, lon
    except (IndexError, ValueError):
        return None, None


def haversine_meters(
    lat1: float | None,
    lon1: float | None,
    lat2: float | None,
    lon2: float | None,
) -> int | None:
    """Calculate great-circle distance between two GPS coordinates in meters.

    Returns None if any coordinate is missing, invalid, or (0.0, 0.0).
    """
    if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
        return None

    try:
        f_lat1, f_lon1 = float(lat1), float(lon1)
        f_lat2, f_lon2 = float(lat2), float(lon2)
    except (ValueError, TypeError):
        return None

    if (f_lat1 == 0.0 and f_lon1 == 0.0) or (f_lat2 == 0.0 and f_lon2 == 0.0):
        return None

    r = 6_371_000.0  # Earth radius in meters
    phi1 = math.radians(f_lat1)
    phi2 = math.radians(f_lat2)
    dphi = math.radians(f_lat2 - f_lat1)
    dlambda = math.radians(f_lon2 - f_lon1)

    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return round(r * c)


_HHMM_RE = re.compile(r"\b([01]\d|2[0-3]):([0-5]\d)\b")
_TZ_SUFFIX_RE = re.compile(r"(?:[Zz]|[+-]\d{2}:?\d{2})$")
_HMS_ONLY_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d):([0-5]\d)$")


def extract_depar_code(route_variant: str | None) -> str | None:
    """Extract depar code from route variant, returning None for canonical _D0/_G0."""
    if not route_variant:
        return None
    variant = str(route_variant).strip()
    if not variant:
        return None
    upper = variant.upper()
    if upper.endswith(("_D0", "_G0")):
        return None
    if "_" not in upper:
        return None
    tail = upper.rsplit("_", 1)[-1].strip()
    return tail or None


def clean_destination(raw: str | None, route_code: str | None = None) -> str:
    """Collapse whitespace and strip redundant leading route_code prefix from destination."""
    if raw is None:
        return ""
    text = re.sub(r"\s+", " ", str(raw)).strip()
    if not text:
        return ""
    if route_code:
        rc = str(route_code).strip()
        if rc:
            match = re.match(
                rf"^{re.escape(rc)}(?:\s*-\s*|\s+)(.*)$",
                text,
                flags=re.IGNORECASE,
            )
            if match:
                stripped = match.group(1).strip()
                if stripped:
                    return stripped
    return text


def _parse_ybs_local_dt(raw: Any) -> datetime | None:
    """Parse a YBS timestamp into a naive local datetime, stripping fake UTC suffixes."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    cleaned = _TZ_SUFFIX_RE.sub("", s).strip()
    if not cleaned:
        return None
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt.replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%d.%m.%Y %H:%M:%S"):
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


def parse_ybs_timestamp_pair(system_ts: Any, pass_ts: Any) -> tuple[str | None, int | None]:
    """Parse YBS (SISTEMSAATI, H_GOREV_D_G_GECISZAMANI) in the same local clock space.

    Returns ``(hh_mm_ss, age_seconds)`` where ``age_seconds`` is clamped to ``>= 0``
    when ``-120 <= (sys_dt - pass_dt).total_seconds() <= 86400``, else ``None``.
    """
    pass_dt = _parse_ybs_local_dt(pass_ts)
    sys_dt = _parse_ybs_local_dt(system_ts)

    if pass_dt is None:
        if pass_ts is None:
            return (None, None)
        pass_match = _HMS_ONLY_RE.match(str(pass_ts).strip())
        if not pass_match:
            return (None, None)
        hh_mm_ss = f"{pass_match.group(1)}:{pass_match.group(2)}:{pass_match.group(3)}"
        if sys_dt is not None:
            pass_dt = sys_dt.replace(
                hour=int(pass_match.group(1)),
                minute=int(pass_match.group(2)),
                second=int(pass_match.group(3)),
                microsecond=0,
            )
        elif system_ts is not None:
            sys_match = _HMS_ONLY_RE.match(str(system_ts).strip())
            if sys_match:
                base = datetime(2000, 1, 1)
                sys_dt = base.replace(
                    hour=int(sys_match.group(1)),
                    minute=int(sys_match.group(2)),
                    second=int(sys_match.group(3)),
                )
                pass_dt = base.replace(
                    hour=int(pass_match.group(1)),
                    minute=int(pass_match.group(2)),
                    second=int(pass_match.group(3)),
                )
        if pass_dt is None or sys_dt is None:
            return (hh_mm_ss, None)
    else:
        hh_mm_ss = pass_dt.strftime("%H:%M:%S")
        if sys_dt is None:
            return (hh_mm_ss, None)

    raw_diff = (sys_dt - pass_dt).total_seconds()
    if -120 <= raw_diff <= 86400:
        return (hh_mm_ss, max(0, int(raw_diff)))
    return (hh_mm_ss, None)


def format_arrival_time(
    eta_minutes: int | None,
    eta_raw: str | None = None,
    now: datetime | None = None,
) -> str | None:
    """Format estimated arrival as absolute 24-hour clock time (HH:MM) in Istanbul time.

    Extracts HH:MM directly from upstream ``eta_raw`` (``saat``) if present,
    otherwise calculates ``now + eta_minutes`` in ``ISTANBUL_TZ`` (UTC+3).
    """
    if eta_raw:
        match = _HHMM_RE.search(str(eta_raw))
        if match:
            return f"{match.group(1)}:{match.group(2)}"

    if eta_minutes is None:
        return None

    try:
        mins = max(0, int(eta_minutes))
    except (ValueError, TypeError):
        return None

    if now is None:
        base_now = datetime.now(ISTANBUL_TZ)
    elif now.tzinfo is None:
        base_now = now.replace(tzinfo=ISTANBUL_TZ)
    else:
        base_now = now.astimezone(ISTANBUL_TZ)

    arrival_dt = base_now + timedelta(minutes=mins)
    return arrival_dt.strftime("%H:%M")


def format_eta_mmss(
    eta_minutes: int | None,
    last_seen_ts: str | None = None,
    now: datetime | None = None,
    eta_raw: str | None = None,
) -> str | None:
    """Return estimated arrival clock time (HH:MM) in Istanbul time.

    Note: Kept under the ``format_eta_mmss`` symbol for backward compatibility with
    existing config entries; İETT only provides minute-level ETA precision, so this
    returns the absolute arrival time ``HH:MM`` rather than a synthetic ``MM:SS``.
    """
    return format_arrival_time(eta_minutes, eta_raw=eta_raw, now=now)


def convert_speed(speed_kmh: float | None, unit: str = "kmh") -> int | float | None:
    """Convert speed from km/h to requested unit (kmh -> int, mph -> float rounded to 1 decimal)."""
    if speed_kmh is None:
        return None
    try:
        val = float(speed_kmh)
    except (ValueError, TypeError):
        return None

    if unit == "mph":
        return round(val * 0.621371, 1)
    return round(val)


def format_announcement_item(ann: dict[str, Any]) -> str:
    """Format single announcement dictionary into '[Type] Message', '[Type]', or 'Message'."""
    raw_type = ann.get("type")
    raw_msg = ann.get("message")
    a_type = str(raw_type).strip() if raw_type is not None else ""
    a_msg = str(raw_msg).strip() if raw_msg is not None else ""
    if a_type and a_msg:
        return f"[{a_type}] {a_msg}"
    if a_type:
        return f"[{a_type}]"
    return a_msg


def format_announcement_attributes(
    coord_data: dict[str, Any] | None,
    empty_detail_msg: str = "Aktif duyuru bulunmuyor",
    is_active_sensor: bool = False,
) -> dict[str, Any]:
    """Build standardized announcement extra state attributes with null-safety and decoupled count."""
    if not coord_data:
        return {}

    anns: list[dict[str, Any]] = coord_data.get("announcements", [])
    count = int(coord_data.get("announcement_count", len(anns)))

    if anns:
        first = anns[0]
        raw_type = first.get("type")
        raw_msg = first.get("message")
        raw_time = first.get("updated_at")

        first_type = (
            str(raw_type).strip() if raw_type is not None and str(raw_type).strip() else None
        )
        first_msg = str(raw_msg).strip() if raw_msg is not None and str(raw_msg).strip() else None
        first_time = (
            str(raw_time).strip() if raw_time is not None and str(raw_time).strip() else None
        )

        detail = format_announcement_item(first) or empty_detail_msg
        summary_items = [format_announcement_item(a) for a in anns if format_announcement_item(a)]
        duyuru_ozeti = " | ".join(summary_items) if summary_items else empty_detail_msg
    else:
        detail = empty_detail_msg
        first_type = None
        first_msg = None
        first_time = None
        summary_items = []
        duyuru_ozeti = empty_detail_msg

    base_attrs: dict[str, Any] = {
        "duyuru_sayisi": count,
        "announcement_count": count,
        "duyuru_tipi": first_type,
        "announcement_type": first_type,
        "guncelleme_saati": first_time,
        "updated_at": first_time,
        "duyuru_ozeti": duyuru_ozeti,
        "duyurular": summary_items,
        "announcements": anns,
        "announcements_degraded": bool(coord_data.get("announcements_degraded", False)),
    }

    if is_active_sensor:
        base_attrs["tam_mesaj"] = first_msg
        base_attrs["full_message"] = first_msg
    else:
        base_attrs["sorun"] = detail
        base_attrs["problem"] = detail
        base_attrs["son_duyuru"] = first_msg
        base_attrs["latest_announcement"] = first_msg

    return base_attrs
