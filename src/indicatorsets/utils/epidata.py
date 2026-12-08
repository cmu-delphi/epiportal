"""Thin helpers for probing the Epidata API."""

import requests
from django.conf import settings
from delphi_utils import get_structured_logger

from indicatorsets.utils.caching import safe_cache_get, safe_cache_set
from indicatorsets.utils.constants import (
    COVIDCAST_ENDPOINTS,
    INVALID_API_KEY_MESSAGE,
    MIGRATED_DATASOURCES,
    V5_AGE_GROUP_SOURCES,
    V5_GEO_SIGNAL_RENAMES,
    V5_ONLY_DATASOURCES,
    V5_ONLY_GEO_TYPES,
    V5_SIGNAL_RENAMES,
)
from indicatorsets.utils.exceptions import InvalidApiKeyError
from indicatorsets.utils.helpers import get_epiweek, is_filled_fill_method

logger = get_structured_logger("indicatorsets.utils")


def epidata_auth(api_key=None):
    """Basic-auth credentials for a v4 request: the user's key, else the server's.

    v4 reads the key from an auth header as readily as from ``api_key``, and a
    header keeps it out of the URL -- and so out of any ``HTTPError`` message,
    log line or Sentry event about the request.
    """
    key = api_key or settings.EPIDATA_API_KEY
    return ("epidata", key) if key else None


def get_epidata_rows(url, params, auth=None):
    """Return the rows an Epidata endpoint has for ``params``, or ``[]`` on error.

    Handles both response shapes: v4's ``{"epidata": [...]}`` envelope and
    v5's bare list.
    """
    check_params = {**params, "format": "json"}
    try:
        response = requests.get(url, params=check_params, auth=auth, timeout=(5, 30))
        if response.status_code == 401:
            raise InvalidApiKeyError(INVALID_API_KEY_MESSAGE)
        response.raise_for_status()
    except requests.RequestException:
        logger.exception("Error checking data availability", extra={"url": url})
        return []
    data = response.json()
    if isinstance(data, dict) and "epidata" in data:
        return data["epidata"] or []
    if isinstance(data, list):
        return data
    return []


def has_epidata_results(url, params, auth=None):
    """Check whether an Epidata endpoint has any results for the given params."""
    return bool(get_epidata_rows(url, params, auth=auth))


V5_METADATA_CACHE_KEY = "epidata_v5_metadata"
# Deliberately shorter than settings.CACHE_TIME: this TTL is how long users keep
# getting v4 URLs after a signal is migrated to v5.
V5_METADATA_CACHE_TIME = 60 * 60


def get_v5_metadata():
    """Return all v5 source metadata keyed by source name, or ``{}`` if unreachable.

    The unfiltered response covers every source in a few kilobytes, so it is
    fetched whole and cached once rather than per source. Failures are not
    cached, so a transient outage does not pin exports to v4 for the full TTL.
    """
    metadata = safe_cache_get(V5_METADATA_CACHE_KEY)
    if metadata is not None:
        return metadata
    try:
        response = requests.get(f"{settings.EPIDATA_V5_URL}metadata/", timeout=(5, 30))
        response.raise_for_status()
        metadata = response.json()
        if not isinstance(metadata, dict):
            raise ValueError("Unexpected Epidata v5 metadata payload")
    except (requests.RequestException, ValueError):
        logger.exception("Error getting Epidata v5 metadata")
        return {}
    safe_cache_set(V5_METADATA_CACHE_KEY, metadata, V5_METADATA_CACHE_TIME)
    return metadata


def get_v5_source(indicator):
    """Return the v5 source name to query ``indicator`` from, or ``None`` for v4.

    ``MIGRATED_DATASOURCES`` is the rollout allowlist and the v4 -> v5 source
    name mapping; the v5 metadata confirms the signal actually exists there.
    Anything unknown falls back to v4. Returning the name rather than a boolean
    keeps callers from reaching for the v4 name when they build v5 requests.
    A v5-only source has nothing on v4 to fall back to, so it is routed to v5
    without consulting the metadata. A signal v5 names differently (see
    ``V5_SIGNAL_RENAMES``) is looked up under its v5 name.
    """
    v5_only_source = V5_ONLY_DATASOURCES.get(indicator["data_source"])
    if v5_only_source:
        return v5_only_source
    v5_source = MIGRATED_DATASOURCES.get(indicator["data_source"])
    if not v5_source:
        return None
    signals = get_v5_metadata().get(v5_source, {}).get("signals", [])
    v5_signal, _age_group = v5_signal_for(v5_source, indicator["indicator"])
    return v5_source if v5_signal in signals else None


def v5_signal_for(v5_source, indicator_name, geo_type=None):
    """The ``(v5 signal, age_group or None)`` naming a v4 signal on v5, at
    ``geo_type`` if given (see ``V5_GEO_SIGNAL_RENAMES``)."""
    at_geo = V5_GEO_SIGNAL_RENAMES.get((v5_source, geo_type), {})
    if indicator_name in at_geo:
        return at_geo[indicator_name]
    return V5_SIGNAL_RENAMES.get(v5_source, {}).get(indicator_name, (indicator_name, None))


def v5_request_params(v5_source, indicator_names, geo_type=None):
    """The ``signal`` (and, where needed, ``extra_keys``) parameters asking
    ``v5_source`` for the v4 signals ``indicator_names`` at ``geo_type``.

    Signals are v5's names, each once, in the order first asked for. For a
    source in ``V5_AGE_GROUP_SOURCES``, ``extra_keys`` keeps only the age groups
    asked for -- a v4 signal with no age is the "all" group -- since v5 would
    otherwise return every age group of a signal under the one signal name.
    Asking for an age group and an all-ages signal together also returns the
    all-ages series of the age group's signal; those rows never answer for
    the age group, since ``v5_row_key`` tells the two apart.
    """
    pairs = [v5_signal_for(v5_source, name, geo_type) for name in indicator_names]
    params = {"signal": ",".join(dict.fromkeys(signal for signal, _age in pairs))}
    if v5_source in V5_AGE_GROUP_SOURCES:
        age_groups = dict.fromkeys(age or "all" for _signal, age in pairs)
        params["extra_keys"] = ",".join(f"age_group:{age}" for age in age_groups)
    return params


def _v5_series_key(v5_source, signal, age_group):
    # The all-ages group is no age group. Only sources in V5_AGE_GROUP_SOURCES
    # tell series apart by age: an age_group on another source's rows (pophive)
    # is a filter the caller chose, not part of the series.
    if v5_source not in V5_AGE_GROUP_SOURCES or age_group in (None, "", "all"):
        age_group = None
    return signal, age_group


def v5_indicator_key(v5_source, indicator_name, geo_type=None):
    """The v5 series a v4 signal names at ``geo_type``, comparable with
    ``v5_row_key``.

    Requested names are only ever mapped forward, never read back from rows,
    so a name that is already v5's (``pct_positive``) matches its rows too.
    """
    return _v5_series_key(v5_source, *v5_signal_for(v5_source, indicator_name, geo_type))


def v5_row_key(v5_source, row):
    """The v5 series a /viz/ ``row`` of ``v5_source`` belongs to."""
    return _v5_series_key(v5_source, row.get("signal"), row.get("age_group"))


def is_covidcast_indicator(indicator):
    """Whether ``indicator`` takes the covidcast code paths (v4 covidcast or a
    covidcast-shaped v5-only source)."""
    return indicator.get("_endpoint") in COVIDCAST_ENDPOINTS


def is_v5_only(indicator):
    """Whether ``indicator`` exists only on v5, so must never fall back to v4."""
    return indicator.get("data_source") in V5_ONLY_DATASOURCES


def can_fall_back_to_v4(indicator, geo_type, fill_method):
    """Whether geos v5 has no values for may be served from v4 instead.

    Not for a v5-only source or a geo_type only v5 has (census regions and divisions),
    which v4 cannot answer; nor for a filled ``fill_method``, since v4 cannot
    fill and would serve the unfilled series instead of the one picked.
    """
    return not (
        is_v5_only(indicator)
        or geo_type in V5_ONLY_GEO_TYPES
        or is_filled_fill_method(fill_method)
    )


def split_v4_v5_indicators(indicators):
    """Partition ``indicators`` by whether their source has migrated to v5.

    Returns ``(v5_indicators, v4_indicators, v5_source)``, where ``v5_source``
    is the v5 name taken from the first v5 indicator, or ``None`` if nothing
    has migrated.

    ``v5_source`` is only meaningful when every indicator passed in shares one
    ``data_source``. That holds for callers that group by ``data_source``
    before calling this (covidcast), but not for callers that group by
    ``_endpoint``, since one endpoint can serve several data sources that map
    to different v5 sources. Those callers must use
    ``group_v5_indicators_by_source`` instead of this single ``v5_source``.
    """
    v5_indicators = [indicator for indicator in indicators if get_v5_source(indicator)]
    v4_indicators = [
        indicator for indicator in indicators if indicator not in v5_indicators
    ]
    v5_source = get_v5_source(v5_indicators[0]) if v5_indicators else None
    return v5_indicators, v4_indicators, v5_source


def group_v5_indicators_by_source(indicators):
    """Bucket migrated indicators into ``{v5 source name: [indicators]}``.

    One endpoint can serve several data sources, and those can map to
    different v5 sources. Asking one v5 source for another's signals returns
    the wrong data rather than an error, so every v5 request has to be built
    per v5 source rather than per endpoint.
    """
    grouped = {}
    for indicator in indicators:
        v5_source = get_v5_source(indicator)
        if v5_source:
            grouped.setdefault(v5_source, []).append(indicator)
    return grouped


def get_time_values(indicator, start_date, end_date, get_from_v5):
    if get_from_v5:
        dates = None
        time_values = f"{start_date}:{end_date}"
    else:
        if indicator["time_type"].lower() == "week":
            dates = get_epiweek(start_date, end_date)
            time_values = f"{dates[0]}-{dates[1]}"
        else:
            dates = [start_date, end_date]
            time_values = f"{start_date}--{end_date}"
    return time_values, dates


# v4 keys ILINet's two New York City series on JFK airport; v5 keys them on
# the city. Verified as pure renames against the dev v5 API -- v4 jfk and v5
# nyc report identical values for the same week, likewise ny_minus_jfk and
# ny_minus_nyc.
FLUVIEW_V5_GEO_RENAMES = {
    "jfk": "nyc",
    "ny_minus_jfk": "ny_minus_nyc",
}


def map_fluview_geo_to_v5(geo_id):
    """Map one of fluview's ``regions`` ids to a v5 ``(geo_type, geo_value)`` pair.

    fluview's geo ids bake the geo type into the id itself ("nat" for the
    nation, "hhsN"/"cenN" for HHS regions and census divisions, bare two-letter
    codes for states) instead of carrying it alongside, the way covidcast_geos
    does.

    A handful of ids in the picker (``ord``, ``lax``, ``as``, ``mp``, ``gu``)
    have no data on either API, so they fall through to a ``state`` pair that
    returns nothing -- the same empty result they already give on v4, not a
    regression.
    """
    if geo_id == "nat":
        return "nation", "us"
    if geo_id.startswith("hhs"):
        return "hhs", geo_id[len("hhs") :]
    if geo_id.startswith("cen"):
        return "census_division", geo_id[len("cen") :]
    geo_value = geo_id.lower()
    return "state", FLUVIEW_V5_GEO_RENAMES.get(geo_value, geo_value)


# FluSurv-Net's aggregates and New York catchment areas, which v5 files under
# standard geo types rather than as states.
FLUSURV_V5_GEOS = {
    "network_all": ("nation", "us"),
    "network_eip": ("misc", "network_eip"),
    "network_ihsp": ("misc", "network_ihsp"),
    "ny_albany": ("msa", "10580"),  # Albany-Schenectady-Troy, NY
    "ny_rochester": ("msa", "40380"),  # Rochester, NY
}


def map_flusurv_geo_to_v5(geo_id):
    """Map one of flusurv's ``locations`` ids to a v5 ``(geo_type, geo_value)`` pair.

    v5 files the whole FluSurv-Net network under the nation, the EIP and IHSP
    networks under ``misc``, and the two New York catchment areas under their
    MSA codes (see ``FLUSURV_V5_GEOS``); the participating states stay
    ``state``. Ids are matched case-insensitively and states lowercased.
    """
    geo_value = geo_id.lower()
    return FLUSURV_V5_GEOS.get(geo_value, ("state", geo_value))


def group_geos_by_v5_type(geos, mapper):
    """Bucket a flat epiweek geo id list into ``{v5 geo_type: [v5 geo_values]}``.

    ``mapper`` is the endpoint's own id -> ``(geo_type, geo_value)`` function;
    every epiweek endpoint spells its geo ids differently, so the mapping
    cannot be shared. Callers reach this through
    :meth:`EpiweekSource.group_geos_by_v5_type` rather than naming a mapper.
    """
    grouped = {}
    for geo in geos:
        geo_type, geo_value = mapper(geo["id"])
        grouped.setdefault(geo_type, []).append(geo_value)
    return grouped

def v5_values_missing_a_signal(rows, signals, geo_values, v5_source=None, geo_type=None):
    """The ``geo_values`` that lack a real value for at least one of ``signals``.

    For a probe batching several signals of one v5 source: a geo goes to the
    v4 fallback when any requested signal has no value there, since the v4
    epiweek endpoints return every signal for a geo anyway. The same null
    test as ``split_geos_by_v5_values``. Request order is kept. ``signals``
    are v4 names, matched to rows through ``v5_source``'s renames at
    ``geo_type``.
    """
    with_values = {
        (str(row.get("geo_value")).lower(), v5_row_key(v5_source, row))
        for row in rows
        if row.get("value") not in (None, "")
    }
    keys = [v5_indicator_key(v5_source, signal, geo_type) for signal in signals]
    return [
        geo_value
        for geo_value in geo_values
        if any((str(geo_value).lower(), key) not in with_values for key in keys)
    ]


def split_geos_by_v5_values(rows, geo_values):
    """Split requested ``geo_values`` into ``(on_v5, fall_back_to_v4)``.

    The v5 metadata only says a source lists a signal; it can still return
    rows whose every value is null for some geos (v5 nssp for Allegheny County,
    say, where v4 has real values). A geo stays on v5 if at least one of its
    rows has a value; any other geo, null-only or absent from ``rows``, falls
    back to v4. An empty string counts as null, which is how CSV spells it.
    Request order is kept so the URLs built from each half read predictably.
    """
    with_values = {
        str(row.get("geo_value")).lower()
        for row in rows
        if row.get("value") not in (None, "")
    }
    on_v5 = [geo for geo in geo_values if geo.lower() in with_values]
    fall_back = [geo for geo in geo_values if geo.lower() not in with_values]
    return on_v5, fall_back
