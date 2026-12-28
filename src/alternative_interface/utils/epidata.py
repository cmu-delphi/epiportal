"""Fetching indicator time series from Epidata for the express view."""

import requests
from django.conf import settings
from delphi_utils import get_structured_logger

from indicatorsets.utils import get_epiweek
from indicatorsets.utils.epidata import epidata_auth
from indicatorsets.utils.locations import _split_location, to_fluview_region

logger = get_structured_logger("alternative_interface.utils")


def get_covidcast_data(indicator, start_date, end_date, geo, api_key):
    location = _split_location(geo)
    if location is None:
        return []
    geo_type, geo_value = location
    time_values = f"{start_date}--{end_date}"
    if indicator["time_type"].lower() == "week":
        start_day, end_day = get_epiweek(start_date, end_date)
        time_values = f"{start_day}-{end_day}"
    params = {
        "time_type": indicator["time_type"].lower(),
        "time_values": time_values,
        "data_source": indicator["data_source"],
        "signal": indicator["name"],
        "geo_type": geo_type,
        "geo_values": geo_value.lower(),
    }
    try:
        response = requests.get(
            f"{settings.EPIDATA_URL}covidcast",
            params=params,
            auth=epidata_auth(api_key),
            timeout=(5, 30),
        )
        response.raise_for_status()
        response_data = response.json()
        if len(response_data["epidata"]):
            return response_data["epidata"]
    except requests.RequestException:
        logger.exception(
            "Error getting covidcast data",
            extra={"signal": indicator["name"], "geo": geo},
        )
    return []


def get_fluview_data(indicator, geo, start_date, end_date, api_key):
    region = to_fluview_region(geo)
    if region is None:
        # A place fluview has no region for (e.g. a county): nothing to ask.
        return []
    time_values = f"{start_date}--{end_date}"
    if indicator["time_type"].lower() == "week":
        start_day, end_day = get_epiweek(start_date, end_date)
        time_values = f"{start_day}-{end_day}"
    params = {
        "regions": region,
        "epiweeks": time_values,
    }
    try:
        response = requests.get(
            f"{settings.EPIDATA_URL}{indicator['data_source']}",
            params=params,
            auth=epidata_auth(api_key),
            timeout=(5, 30),
        )
        response.raise_for_status()
    except requests.RequestException:
        logger.exception(
            "Error getting fluview data",
            extra={"signal": indicator["name"], "geo": geo},
        )
        return []
    data = response.json()
    if len(data["epidata"]):
        return [
            {
                "time_value": el["epiweek"],
                "value": el[indicator["name"]],
                "signal": indicator["name"],
                "time_type": indicator["time_type"].lower(),
            }
            for el in data["epidata"]
        ]
    return []
