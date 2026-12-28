from delphi_utils.logger import LoggerThread
import base64
import json
import sys
from textwrap import dedent

import requests
from delphi_utils import get_structured_logger
from django.conf import settings
from django.db.models import Case, IntegerField, Q, Value, When
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.views.generic import ListView

from base.models import GeographyUnit
from indicatorsets.filters import IndicatorSetFilter
from indicatorsets.forms import IndicatorSetFilterForm
from indicatorsets.models import ColumnDescription, FilterDescription, IndicatorSet
from indicatorsets.utils.caching import safe_cache_get, safe_cache_set
from indicatorsets.utils.constants import (
    COVIDCAST_ENDPOINTS,
    MIGRATED_DATASOURCES,
    V5_NATIVE_ENDPOINTS,
    V5_ONLY_DATASOURCES,
)
from indicatorsets.utils.epidata import (
    epidata_auth,
    get_v5_source,
    is_covidcast_indicator,
)
from indicatorsets.utils.geos import (
    InvalidDateWindowError,
    get_epiweek_geo_coverage,
    get_nwss_geo_coverage,
    get_nwss_sewersheds_with_values,
    get_pophive_geo_coverage,
    parse_date_window,
    v5_location_levels,
)
from indicatorsets.utils.locations import (
    FLUSURV_MSAS,
    FLUSURV_NETWORK_LEVEL,
    FLUSURV_STATES,
    FLUVIEW_LOCATION_LEVELS,
    POPHIVE_LOCATION_LEVELS,
    TAIWAN_COUNTY_LEVEL,
    TAIWAN_REGION_LEVEL,
    POPHIVE_STATES_WITHOUT_DATA,
    nwss_counties,
    use_main_locations,
    validate_form_payload,
)
from indicatorsets.utils.nwss import NWSS_SOURCES
from indicatorsets.utils.sources import EPIWEEK_SOURCES
from indicatorsets.utils import (
    InvalidApiKeyError,
    NO_DATA_MESSAGE,
    generate_covidcast_dataset_epivis,
    generate_covidcast_indicators_export_url,
    generate_epiweek_dataset_epivis,
    generate_epiweek_export_url,
    generate_fluview_dataset_epivis,
    generate_query_code_covidcast,
    generate_query_code_epiweek,
    get_grouped_original_data_provider_choices,
    group_by_property,
    parse_original_data_provider_ids,
    log_form_data,
    log_form_stats,
    normalize_fill_method,
    preview_covidcast_data,
    preview_epiweek_data,
    get_num_locations_from_meta,
    generate_pophive_dataset_epivis,
    generate_nwss_dataset_epivis,
    generate_pophive_export_url,
    generate_nwss_export_url,
    preview_pophive_data,
    preview_nwss_data,
    generate_query_code_pophive,
    generate_query_code_nwss,
    get_covidcast_geo_coverage,
)


logger = get_structured_logger("indicatorsets.views")
indicatorsets_logger = get_structured_logger("indicatorsets_logger")


def _parse_indicators_request(request):
    """Return ``(data, None)`` for a well-formed body, else ``(None, 400 response)``."""
    try:
        data = json.loads(request.body)
    except ValueError:
        return None, JsonResponse({"error": "Invalid JSON body"}, status=400)
    if not isinstance(data, dict):
        return None, JsonResponse({"error": "Expected a JSON object"}, status=400)
    indicators = data.get("indicators") or []
    if not isinstance(indicators, list) or not all(
        isinstance(indicator, dict)
        and isinstance(indicator.get("data_source"), str)
        and isinstance(indicator.get("indicator"), str)
        for indicator in indicators
    ):
        logger.warning(
            "Rejected malformed indicators",
            path=request.path,
            indicators=repr(indicators)[:1000],
        )
        return None, JsonResponse({"error": "Invalid indicators"}, status=400)
    return data, None


def _parse_form_payload(request):
    """Return ``(data, None)`` for a usable form body, else ``(None, 400 response)``."""
    try:
        data = json.loads(request.body)
    except ValueError:
        data = None
        error = "Invalid JSON body"
    else:
        error = validate_form_payload(data)
    if error is None:
        return data, None
    logger.warning(
        "Rejected malformed form payload",
        path=request.path,
        error=error,
        body=request.body[:2000].decode("utf-8", "replace"),
    )
    return None, JsonResponse({"error": error}, status=400)


HEADER_DESCRIPTION = "Discover, display and download real-time infectious disease indicators (time series) that track a variety of pathogens, diseases and syndromes in a variety of locations (primarily within the USA). Browse the list, or filter it first by locations and pathogens of interest, by surveillance categories, and more. Expand any row to expose and select from a set of related indicators, then hit 'Show Selected Indicators' at bottom to plot or export your selected indicators, or to generate code snippets to retrieve them from the Delphi Epidata API. Most indicators are served from the Delphi Epidata real-time repository, but some may be available only from third parties or may require prior approval."


def get_related_indicators(queryset, indicator_set_ids: list):
    related_indicators = []
    indicators_data = queryset.filter(indicator_set__id__in=indicator_set_ids).values(
        "id",
        "display_name",
        "name",
        "indicator_set__id",
        "indicator_set__name",
        "indicator_set__short_name",
        "indicator_set__epidata_endpoint",
        "indicator_set__kind",
        "source__name",
        "time_type",
        "description",
        "indicator_set__dua_required",
    )

    for item in indicators_data:
        # A v5-only source's endpoint is its own name; the metadata sheet may
        # leave its (v4) endpoint blank, as it does for VHA.
        endpoint = item["indicator_set__epidata_endpoint"] or (
            item["source__name"] if item["source__name"] in V5_ONLY_DATASOURCES else ""
        )
        related_indicators.append(
            {
                "id": item["id"],
                "display_name": item["display_name"] or item["name"],
                "name": item["name"] if item["name"] else "",
                "indicator_set": item["indicator_set__id"],
                "indicator_set_name": item["indicator_set__name"],
                "indicator_set_short_name": (
                    item["indicator_set__short_name"]
                    if item["indicator_set__short_name"]
                    else ""
                ),
                "endpoint": endpoint,
                "source": item["source__name"] if item["source__name"] else "",
                "time_type": item["time_type"] if item["time_type"] else "",
                "description": item["description"] if item["description"] else "",
                "restricted": item["indicator_set__dua_required"],
                "kind": item["indicator_set__kind"],
            }
        )
    return related_indicators


class IndicatorSetListView(ListView):
    model = IndicatorSet
    template_name = "indicatorsets/indicatorSets.html"
    context_object_name = "indicatorsets"

    def get_queryset(self):
        try:
            return IndicatorSet.objects.all().select_related(
                "original_data_provider",
            ).prefetch_related(
                "geographic_scope",
                "pathogens",
                "severity_pyramid_rungs",
                "geographic_levels",
            )
        except Exception as e:
            indicatorsets_logger.error(f"Error fetching indicator sets: {e}")
            return IndicatorSet.objects.none()

    def get_url_params(self):
        url_params_dict = {
            "pathogens": (
                [
                    int(el)
                    for el in self.request.GET.getlist("pathogens")
                    if el.strip().isdigit()
                ]
                or ""
            ),
            "geographic_scope": (
                [el for el in self.request.GET.getlist("geographic_scope")]
                if self.request.GET.get("geographic_scope")
                else ""
            ),
            "severity_pyramid_rungs": (
                [el for el in self.request.GET.getlist("severity_pyramid_rungs")]
                if self.request.GET.get("severity_pyramid_rungs")
                else ""
            ),
            "odp": parse_original_data_provider_ids(self.request.GET),
            "temporal_granularity": (
                [el for el in self.request.GET.getlist("temporal_granularity")]
                if self.request.GET.get("temporal_granularity")
                else ""
            ),
            "geographic_levels": (
                [el for el in self.request.GET.getlist("geographic_levels")]
                if self.request.GET.get("geographic_levels")
                else ""
            ),
            "temporal_scope_end": (
                self.request.GET.get("temporal_scope_end")
                if self.request.GET.get("temporal_scope_end")
                else ""
            ),
            "hosted_by_delphi": (
                str(
                    self.request.GET.get("hosted_by_delphi")
                    in ["True", "true", "on", "1"]
                ).lower()
                if self.request.GET.get("hosted_by_delphi")
                else "false"
            ),
            "location_search": (
                [el for el in self.request.GET.getlist("location_search")]
                if self.request.GET.get("location_search")
                else ""
            ),
        }
        url_params_str = ""
        for param_name, param_value in url_params_dict.items():
            if isinstance(param_value, list):
                if param_name == "odp" and param_value:
                    url_params_str = (
                        f"{url_params_str}&odp={','.join(str(v) for v in param_value)}"
                    )
                else:
                    for value in param_value:
                        url_params_str = f"{url_params_str}&{param_name}={value}"
            else:
                if param_value not in ["", None]:
                    url_params_str = f"{url_params_str}&{param_name}={param_value}"
        return url_params_dict, url_params_str

    def get_grouped_geographic_granularities(self):
        geo_units = GeographyUnit.objects.prefetch_related("geo_level").values(
            "geo_level__name", "id", "display_name", "geo_level__display_name", "geo_id"
        )
        geographic_granularities = [
            {
                "id": f"{geo_unit['geo_level__name']}:{geo_unit['geo_id']}",
                "geoType": geo_unit["geo_level__name"],
                "text": geo_unit["display_name"],
                "geoTypeDisplayName": geo_unit["geo_level__display_name"],
            }
            for geo_unit in geo_units
        ]
        geographic_granularities = group_by_property(
            geographic_granularities, "geoTypeDisplayName"
        )
        grouped_geographic_granularities = []
        for key, value in geographic_granularities.items():
            grouped_geographic_granularities.append(
                {
                    "text": key,
                    "children": value,
                }
            )
        return grouped_geographic_granularities

    def render_to_response(self, context, **response_kwargs):
        if self.request.GET.get("format") == "json":
            return self.render_to_json_response(context, **response_kwargs)
        return super().render_to_response(context, **response_kwargs)

    def render_to_json_response(self, context, **response_kwargs):
        data = []
        for indicator_set in context["indicator_sets"]:
            data.append(
                {
                    "DT_RowId": indicator_set.id,
                    "name": indicator_set.name,
                    "short_name": indicator_set.short_name,
                    "description": indicator_set.description,
                    "maintainer_name": indicator_set.maintainer_name,
                    "maintainer_email": indicator_set.maintainer_email,
                    "original_data_provider": indicator_set.original_data_provider.name if indicator_set.original_data_provider else "",
                    "epidata_endpoint": indicator_set.epidata_endpoint,
                    "language": indicator_set.language,
                    "origin_datasource": indicator_set.origin_datasource,
                    "pathogens": [
                        {
                            "name": p.name,
                            "display_name": p.display_name,
                        }
                        for p in indicator_set.pathogens.all()
                    ],
                    "data_type": indicator_set.data_type,
                    "geographic_scope": (
                        indicator_set.geographic_scope.name
                        if indicator_set.geographic_scope
                        else ""
                    ),
                    "geographic_levels": [
                        {
                            "name": g.name,
                            "display_name": g.display_name,
                            "short_name": g.short_name,
                        }
                        for g in indicator_set.geographic_levels.all()
                    ],
                    "preprocessing_description": indicator_set.preprocessing_description,
                    "temporal_scope_start": indicator_set.temporal_scope_start,
                    "temporal_scope_end": (
                        "Ongoing"
                        if indicator_set.ongoing
                        else indicator_set.temporal_scope_end
                    ),
                    "temporal_granularity": indicator_set.temporal_granularity,
                    "reporting_cadence": indicator_set.reporting_cadence,
                    "reporting_lag": indicator_set.reporting_lag,
                    "revision_cadence": indicator_set.revision_cadence,
                    "demographic_scope": indicator_set.demographic_scope,
                    "demographic_granularity": indicator_set.demographic_granularity,
                    "severity_pyramid_rungs": [
                        {
                            "name": s.name,
                            "display_name": s.display_name,
                        }
                        for s in indicator_set.severity_pyramid_rungs.all()
                    ],
                    "censoring": indicator_set.censoring,
                    "missingness": indicator_set.missingness,
                    "dua_required": "Yes" if indicator_set.dua_required else "No",
                    "license": indicator_set.license,
                    "dataset_location": indicator_set.dataset_location,
                    "documentation_link": indicator_set.documentation_link,
                    "external_source_link": indicator_set.external_source_link,
                    "kind": indicator_set.kind,
                    "is_top_priority": indicator_set.is_top_priority,
                    "delphi_hosted": "Yes" if indicator_set.delphi_hosted else "No",
                }
            )
        return JsonResponse(
            {
                "draw": 1,
                "recordsTotal": len(data),
                "recordsFiltered": len(data),
                "data": data,
            }
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = self.get_queryset()
        url_params_dict, _ = self.get_url_params()
        filter = IndicatorSetFilter(self.request.GET, queryset=queryset)
        context["url_params_dict"] = url_params_dict
        context["epivis_url"] = settings.EPIVIS_URL
        context["epidata_url"] = settings.EPIDATA_URL
        # Convert hosted_by_delphi string back to boolean for form initialization
        form_initial = url_params_dict.copy()
        if "hosted_by_delphi" in form_initial:
            form_initial["hosted_by_delphi"] = (
                form_initial["hosted_by_delphi"] == "true"
            )
        context["form"] = IndicatorSetFilterForm(initial=form_initial)
        context["filter"] = filter
        context["APP_VERSION"] = settings.APP_VERSION
        context["indicator_sets"] = (
            filter.qs.prefetch_related(
                "pathogens", "geographic_levels", "severity_pyramid_rungs"
            ).annotate(
                is_top_priority=Case(
                    When(
                        ongoing=True,
                        dua_required=False,
                        kind="delphi",
                        then=Value(1),
                    ),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
                beta_last=Case(
                    When(name__istartswith="beta", then=Value(sys.maxsize)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
                delphi_hosted=Case(
                    When(kind="delphi", then=Value(1)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
            )
        ).order_by("beta_last", "-is_top_priority", "-delphi_hosted", "name")
        context["filters_descriptions"] = (
            FilterDescription.get_all_descriptions_as_dict()
        )
        context["columns_descriptions"] = (
            ColumnDescription.get_all_descriptions_as_dict()
        )
        context["header_description"] = HEADER_DESCRIPTION
        geographic_granularities = safe_cache_get("geographic_granularities")
        if not geographic_granularities:
            geographic_granularities = self.get_grouped_geographic_granularities()
            safe_cache_set(
                "geographic_granularities", geographic_granularities, 60 * 60 * 24
            )
        context["geographic_granularities"] = geographic_granularities
        context["grouped_data_providers"] = get_grouped_original_data_provider_choices()
        # The fill_method picker only applies to sources served from Epidata
        # v5, so the page needs to know which those are. Rendered from the
        # same mapping the backend routes on, rather than copied into JS.
        context["v5_data_sources"] = json.dumps(
            sorted({*MIGRATED_DATASOURCES, *V5_ONLY_DATASOURCES})
        )
        context["v5_endpoints"] = json.dumps(list(V5_NATIVE_ENDPOINTS))
        # Endpoints whose locations come from the main Location(s) list the
        # same way covidcast's do.
        context["covidcast_endpoints"] = json.dumps(list(COVIDCAST_ENDPOINTS))
        return context


def get_nwss_plot_sewersheds(indicators, sewersheds, nwss_sources, fill_method):
    """Per selected NWSS source, the sewersheds each NWSS signal has values at.

    Plot sends EpiVis one series per (sewershed, source), and EpiVis warns for
    every empty one, so the empty ones are dropped first. EpiVis plots the
    whole series, so no dates. ``None`` when there is nothing to plot.
    """
    signals = [i["indicator"] for i in indicators if i.get("_endpoint") == "nwss"]
    if not signals or not sewersheds or not nwss_sources:
        return None
    return {
        source["id"]: get_nwss_sewersheds_with_values(
            source["id"], signals, sewersheds, fill_method
        )
        for source in nwss_sources
    }


@require_POST
def epivis(request):
    datasets = []
    data, error_response = _parse_form_payload(request)
    if error_response is not None:
        return error_response
    # Fluview's locations come from the main Location(s) dropdown.
    data = use_main_locations(data)
    indicators = data.get("indicators", [])
    covidcast_geos = data.get("covidCastGeographicValues", [])
    fluview_geos = data.get("fluviewLocations", [])
    pophive_geos = data.get("pophiveLocations", [])
    pophive_age_group = data.get("pophiveAgeGroup", [])
    # EpiVis needs one series per source, so no source selected means one
    # series per known source rather than one that mixes them.
    nwss_source = data.get("nwssSource") or [{"id": s} for s in NWSS_SOURCES]
    nwss_geographic_value = data.get("nwssGeographicValue", "")
    fill_method = normalize_fill_method(data.get("fillMethod"))
    log_form_stats(request, data, "epivis")
    log_form_data(request, data, "epivis")
    nwss_sewersheds_with_values = get_nwss_plot_sewersheds(
        indicators, nwss_geographic_value, nwss_source, fill_method
    )
    for indicator in indicators:
        if is_covidcast_indicator(indicator):
            datasets.extend(
                generate_covidcast_dataset_epivis(indicator, covidcast_geos)
            )
        elif indicator["_endpoint"] == "fluview":
            datasets.extend(
                generate_fluview_dataset_epivis(indicator, fluview_geos)
            )
        elif indicator["_endpoint"] in EPIWEEK_SOURCES:
            # fluview is matched by its own branch above; anything left in
            # the registry uses the generic epiweek payload.
            source = EPIWEEK_SOURCES[indicator["_endpoint"]]
            datasets.extend(
                generate_epiweek_dataset_epivis(
                    source, indicator, data.get(source.form_key, [])
                )
            )
        elif indicator["_endpoint"] == "pophive":
            datasets.extend(
                generate_pophive_dataset_epivis(
                    indicator, pophive_geos, pophive_age_group
                )
            )
        elif indicator["_endpoint"] == "nwss":
            datasets.extend(
                generate_nwss_dataset_epivis(
                    indicator,
                    "sewershed",
                    nwss_geographic_value,
                    nwss_source,
                    fill_method,
                    sewersheds_with_values=nwss_sewersheds_with_values,
                )
            )
    if datasets:
        datasets_json = json.dumps({"datasets": datasets})
        datasets_b64 = base64.b64encode(datasets_json.encode("ascii")).decode(
            "ascii"
        )
        return JsonResponse({"epivis_url": f"{settings.EPIVIS_URL}#{datasets_b64}"})
    else:
        return JsonResponse({"epivis_url": settings.EPIVIS_URL})


def _bad_dates_response(data):
    """A 400 response when the form's dates are malformed, else ``None``."""
    try:
        parse_date_window(data.get("start_date"), data.get("end_date"))
    except InvalidDateWindowError as e:
        return JsonResponse({"error": str(e)}, status=400)
    return None


@require_POST
def generate_export_data_url(request):
    data_export_block = "To download data, please click on the link or copy/paste command(s) into your terminal: <br>{}"
    data_export_commands = []
    data, error_response = _parse_form_payload(request)
    if error_response is not None:
        return error_response
    # Fluview's locations come from the main Location(s) dropdown.
    data = use_main_locations(data)
    start_date = data.get("start_date", "")
    end_date = data.get("end_date", "")
    indicators = data.get("indicators", [])
    covidcast_geos = data.get("covidCastGeographicValues", [])
    api_key = data.get("apiKey", None)

    pophive_geos = data.get("pophiveLocations", [])
    pophive_age_group = data.get("pophiveAgeGroup", [])
    nwss_geographic_value = data.get("nwssGeographicValue", "")
    nwss_source = data.get("nwssSource", [])
    fill_method = normalize_fill_method(data.get("fillMethod"))
    data_format = data.get("dataFormat", "json")

    log_form_stats(request, data, "export")
    log_form_data(request, data, "export")
    try:
        data_export_commands.extend(
            generate_covidcast_indicators_export_url(
                indicators,
                start_date,
                end_date,
                covidcast_geos,
                api_key,
                data_format,
                fill_method,
            )
        )
        for source in EPIWEEK_SOURCES.values():
            geos = data.get(source.form_key, [])
            if geos:
                data_export_commands.extend(
                    generate_epiweek_export_url(
                        source,
                        geos,
                        start_date,
                        end_date,
                        api_key,
                        data_format,
                        indicators,
                        fill_method,
                    )
                )
        if pophive_geos:
            data_export_commands.extend(
                generate_pophive_export_url(
                    indicators,
                    start_date,
                    end_date,
                    pophive_geos,
                    pophive_age_group,
                    api_key,
                    data_format,
                    fill_method,
                )
            )
        if nwss_geographic_value:
            data_export_commands.extend(
                generate_nwss_export_url(
                    indicators,
                    start_date,
                    end_date,
                    nwss_geographic_value,
                    nwss_source,
                    fill_method,
                    api_key,
                    data_format
                )
            )
    except InvalidApiKeyError as e:
        return JsonResponse(
            {"epidata": [], "result": -2, "message": str(e)},
            safe=False,
            status=401,
        )
    data_export_block = data_export_block.format("<br>".join(data_export_commands))
    response = {
        "data_export_block": data_export_block,
        "data_export_commands": data_export_commands,
    }
    return JsonResponse(response)


@require_POST
def preview_data(request):
    data, error_response = _parse_form_payload(request)
    if error_response is not None:
        return error_response
    # Fluview's locations come from the main Location(s) dropdown.
    data = use_main_locations(data)
    log_form_stats(request, data, "preview")
    log_form_data(request, data, "preview")
    start_date = data.get("start_date", "")
    end_date = data.get("end_date", "")
    indicators = data.get("indicators", [])
    covidcast_geos = data.get("covidCastGeographicValues", {})
    pophive_geos = data.get("pophiveLocations", [])
    pophive_age_group = data.get("pophiveAgeGroup", [])
    nwss_source = data.get("nwssSource", [])
    nwss_geographic_value = data.get("nwssGeographicValue", "")
    fill_method = normalize_fill_method(data.get("fillMethod"))
    api_key = data.get("apiKey", None)
    data_format = data.get("dataFormat", "json")

    preview_data = []
    try:
        preview_data.extend(
            preview_covidcast_data(
                indicators,
                start_date,
                end_date,
                covidcast_geos,
                api_key,
                data_format,
                fill_method,
            )
        )
        for source in EPIWEEK_SOURCES.values():
            geos = data.get(source.form_key, [])
            if geos:
                preview_data.extend(
                    preview_epiweek_data(
                        source,
                        geos,
                        start_date,
                        end_date,
                        api_key,
                        data_format,
                        indicators,
                        fill_method,
                    )
                )
        if pophive_geos and pophive_age_group:
            preview_data.extend(
                preview_pophive_data(
                    indicators,
                    start_date,
                    end_date,
                    pophive_geos,
                    pophive_age_group,
                    api_key,
                    data_format,
                    fill_method,
                )
            )
        if nwss_geographic_value:
            preview_data.extend(
                preview_nwss_data(
                    indicators,
                    start_date,
                    end_date,
                    nwss_geographic_value,
                    nwss_source,
                    fill_method,
                    api_key,
                    data_format
                )
            )
    except InvalidApiKeyError as e:
        return JsonResponse(
            {"epidata": [], "result": -2, "message": str(e)},
            safe=False,
            status=401,
        )
    if not preview_data:
        preview_data = [{"message": NO_DATA_MESSAGE}]
    return JsonResponse(preview_data, safe=False)


@require_POST
def create_query_code(request):
    data, error_response = _parse_form_payload(request)
    if error_response is not None:
        return error_response
    data, error_response = _parse_indicators_request(request)
    if error_response is not None:
        return error_response
    # Fluview's locations come from the main Location(s) dropdown.
    data = use_main_locations(data)
    log_form_stats(request, data, "code")
    log_form_data(request, data, "code")
    start_date = data.get("start_date", "")
    end_date = data.get("end_date", "")
    indicators = data.get("indicators", [])
    covidcast_geos = data.get("covidCastGeographicValues", {})
    pophive_geos = data.get("pophiveLocations", [])
    pophive_age_group = data.get("pophiveAgeGroup", [])
    nwss_source = data.get("nwssSource", [])
    nwss_geographic_value = data.get("nwssGeographicValue", "")
    fill_method = normalize_fill_method(data.get("fillMethod"))
    python_code_blocks = [
        dedent(
            """\
            <pre class="code-block">
            <code>from epidatpy import CovidcastEpidata, EpiDataContext, EpiRange

            # All calls using the `epidata` object will now be cached for 7 days
            epidata = EpiDataContext(use_cache=True, cache_max_age_days=7)
        """
        )
    ]
    r_code_blocks = [
        dedent(
            """\
            <pre class="code-block">
            <code>library(epidatr)
        """
        )
    ]
    all_indicators = indicators
    grouped_indicators = group_by_property(indicators, "data_source")
    for data_source, indicators in grouped_indicators.items():
        indicators_str = ",".join(
            [indicator["indicator"] for indicator in indicators]
        )
        if is_covidcast_indicator(indicators[0]):
            python_code_block, r_code_block = generate_query_code_covidcast(
                indicators,
                covidcast_geos,
                start_date,
                end_date,
                data_source,
                indicators_str,
                fill_method,
            )
            python_code_blocks.extend(python_code_block)
            r_code_blocks.extend(r_code_block)
    for source in EPIWEEK_SOURCES.values():
        geos = data.get(source.form_key, [])
        if geos:
            python_code_block, r_code_block = generate_query_code_epiweek(
                source, geos, start_date, end_date, all_indicators, fill_method
            )
            python_code_blocks.extend(python_code_block)
            r_code_blocks.extend(r_code_block)
    if pophive_geos and pophive_age_group:
        python_code_block, r_code_block = generate_query_code_pophive(
            all_indicators,
            start_date,
            end_date,
            pophive_geos,
            pophive_age_group,
            fill_method,
        )
        python_code_blocks.extend(python_code_block)
        r_code_blocks.extend(r_code_block)
    if nwss_geographic_value:
        python_code_block, r_code_block = generate_query_code_nwss(
            all_indicators,
            start_date,
            end_date,
            nwss_geographic_value,
            nwss_source,
            fill_method,
        )
        python_code_blocks.extend(python_code_block)
        r_code_blocks.extend(r_code_block)
    python_code_blocks.append("</code></pre>")
    r_code_blocks.append("</code></pre>")
    return JsonResponse(
        {"python_code_blocks": python_code_blocks, "r_code_blocks": r_code_blocks},
        safe=False,
    )


@require_POST
def get_available_geos(request):
    geo_values = []
    data, error_response = _parse_indicators_request(request)
    if error_response:
        return error_response
    indicators = data.get("indicators", [])
    # Fluview takes its locations from this dropdown too. Read it from the
    # request now: ``data`` and ``indicators`` are reused below.
    include_fluview_places = any(
        indicator.get("_endpoint") == "fluview" for indicator in indicators
    )
    include_pophive_places = any(
        indicator.get("_endpoint") == "pophive" for indicator in indicators
    )
    include_nwss_places = any(
        indicator.get("_endpoint") == "nwss" for indicator in indicators
    )
    selected_endpoints = {indicator.get("_endpoint") for indicator in indicators}
    # Covidcast signals v5 serves are listed from v5, which cannot list
    # geo values: every unit at the levels v5 says their source has. Only
    # the rest still ask v4 which geos it has; v4's geo coverage only
    # knows covidcast, and the other endpoints add their places below.
    v5_levels = v5_location_levels(indicators)
    indicators = [
        indicator
        for indicator in indicators
        if is_covidcast_indicator(indicator) and not get_v5_source(indicator)
    ]
    grouped_indicators = group_by_property(indicators, "data_source")
    for data_source, indicators in grouped_indicators.items():
        indicators_str = ",".join(
            indicator["indicator"] for indicator in indicators
        )
        try:
            response = requests.get(
                f"{settings.EPIDATA_URL}covidcast/geo_indicator_coverage",
                params={"data_source": data_source, "signals": indicators_str},
                auth=epidata_auth(),
                timeout=(5, 30),
            )
            response.raise_for_status()
        except requests.RequestException:
            logger.exception(
                "Error getting geo indicator coverage",
                extra={"data_source": data_source, "signals": indicators_str},
            )
            continue
        data = response.json()
        if len(data["epidata"]):
            geo_values.extend(data["epidata"])
    unique_values = set(geo_values)
    geo_levels = set([el.split(":")[0] for el in unique_values])
    geo_unit_ids = set([geo_value.split(":")[1] for geo_value in unique_values])
    # The places each kind of source takes, keyed the way the modal
    # groups indicators: every covidcast-shaped endpoint is "covidcast".
    source_queries = {
        "covidcast": Q(geo_level__name__in=geo_levels, geo_id__in=geo_unit_ids)
        | Q(geo_level__name__in=v5_levels)
    }
    if include_fluview_places:
        source_queries["fluview"] = Q(geo_level__name__in=FLUVIEW_LOCATION_LEVELS)
    if include_pophive_places:
        # Pophive (Cosmos) too, minus the territories it has no data for.
        source_queries["pophive"] = Q(
            geo_level__name__in=POPHIVE_LOCATION_LEVELS
        ) & ~Q(
            geo_level__name="state",
            geo_id__in=[
                *POPHIVE_STATES_WITHOUT_DATA,
                *(geo_id.upper() for geo_id in POPHIVE_STATES_WITHOUT_DATA),
            ],
        )
    if include_nwss_places:
        # NWSS, at the counties some sewershed serves.
        source_queries["nwss"] = Q(
            geo_level__name="county", geo_id__in=nwss_counties()
        )
    if "flusurv" in selected_endpoints:
        # FluSurv-NET's networks, the states it covers and its two New
        # York sites, which are MSAs.
        source_queries["flusurv"] = (
            Q(geo_level__name=FLUSURV_NETWORK_LEVEL)
            | Q(
                geo_level__name="state",
                geo_id__in=[
                    *FLUSURV_STATES,
                    *(geo_id.lower() for geo_id in FLUSURV_STATES),
                ],
            )
            | Q(geo_level__name="msa", geo_id__in=list(FLUSURV_MSAS))
        )
    if "nidss_flu" in selected_endpoints:
        source_queries["nidss_flu"] = Q(geo_level__name=TAIWAN_REGION_LEVEL)
    if "nidss_dengue" in selected_endpoints:
        source_queries["nidss_dengue"] = Q(
            geo_level__name__in=[TAIWAN_REGION_LEVEL, TAIWAN_COUNTY_LEVEL]
        )
    units_by_source = {
        source: set(GeographyUnit.objects.filter(query).values_list("pk", flat=True))
        for source, query in source_queries.items()
    }
    geographic_granularities = [
        {
            "id": f"{geo_unit.geo_level.name}:{geo_unit.geo_id}",
            "geoType": geo_unit.geo_level.name,
            "text": geo_unit.display_name,
            "geoTypeDisplayName": geo_unit.geo_level.display_name,
            "endpoints": [
                source
                for source, units in units_by_source.items()
                if geo_unit.pk in units
            ],
        }
        for geo_unit in sorted(
            GeographyUnit.objects.filter(
                pk__in=set().union(*units_by_source.values())
            ).select_related("geo_level"),
            key=GeographyUnit.dropdown_sort_key,
        )
    ]
    grouped_geographic_granularities = group_by_property(
        geographic_granularities, "geoTypeDisplayName"
    )
    geographic_granularities = []
    for key, value in grouped_geographic_granularities.items():
        geographic_granularities.append(
            {
                "text": key,
                "children": value,
            }
        )
    return JsonResponse(
        {"geographic_granularities": geographic_granularities}, safe=False
    )


def get_table_stats_info(request):
    try:
        queryset = IndicatorSet.objects.all()
    except Exception as e:
        indicatorsets_logger.error(f"Error fetching indicator sets: {e}")
        queryset = IndicatorSet.objects.none()

    filter = IndicatorSetFilter(request.GET, queryset=queryset)
    related_indicators = filter.indicators_qs.filter(
        indicator_set__id__in=filter.qs.values_list("id", flat=True)
    )
    num_locations = get_num_locations_from_meta(
        related_indicators.values("source__name", "name").distinct()
    )
    return JsonResponse(
        {
            "num_of_indicator_sets": filter.qs.count(),
            "num_of_indicators": related_indicators.count(),
            "num_of_locations": num_locations,
        }
    )


def get_related_indicators_json(request):
    try:
        queryset = IndicatorSet.objects.all().prefetch_related(
            "geographic_scope",
            "pathogens",
            "severity_pyramid_rungs",
            "geographic_levels",
        )
    except Exception as e:
        indicatorsets_logger.error(f"Error fetching indicator sets: {e}")
        queryset = IndicatorSet.objects.none()

    filter = IndicatorSetFilter(request.GET, queryset=queryset)
    related_indicators = get_related_indicators(
        filter.indicators_qs.select_related("indicator_set", "source"),
        filter.qs.values_list("id", flat=True),
    )
    return JsonResponse({"related_indicators": related_indicators})


def _epiweek_coverage_response(request, source_key=None):
    try:
        data = json.loads(request.body)
    except ValueError:
        return JsonResponse({"error": "Invalid JSON body"}, status=400)
    source_key = source_key or data.get("source")
    if source_key not in EPIWEEK_SOURCES:
        return JsonResponse({"error": "Unknown epiweek source"}, status=400)
    indicators = data.get("indicators") or []
    if not isinstance(indicators, list):
        return JsonResponse({"error": "Expected indicators"}, status=400)
    try:
        window = parse_date_window(data.get("start_date"), data.get("end_date"))
    except InvalidDateWindowError as e:
        return JsonResponse({"error": str(e)}, status=400)
    return JsonResponse(
        {
            "coverage": get_epiweek_geo_coverage(
                source_key,
                data.get("geo") or "",
                indicators,
                fill_method=normalize_fill_method(data.get("fill_method")),
                window=window,
            )
        }
    )


@require_POST
def check_fluview_geo_coverage(request):
    """Tell the selected-indicators modal which fluview indicators have data
    for one main-dropdown location.

    Expects a JSON body ``{"geo": "geo_type:geo_value", "indicators": [...]}``,
    plus optional ``fill_method`` and ``start_date``/``end_date`` (no dates
    means all time). See ``get_epiweek_geo_coverage`` for the answer.
    """
    return _epiweek_coverage_response(request, "fluview")


@require_POST
def check_epiweek_geo_coverage(request):
    """The same for any epiweek endpoint (FluSurv, NIDSS), named by the
    body's ``source``: one of ``EPIWEEK_SOURCES``."""
    return _epiweek_coverage_response(request)


@require_POST
def check_pophive_geo_coverage(request):
    """Tell the selected-indicators modal which Cosmos (pophive) indicators
    have data for one main-dropdown location.

    Expects a JSON body ``{"geo": "geo_type:geo_value", "indicators": [...],
    "age_group": "..."}``, plus optional ``fill_method`` and
    ``start_date``/``end_date`` (no dates means all time), since exports ask
    ``/viz/`` with all of them. See ``get_pophive_geo_coverage`` for the answer.
    """
    try:
        data = json.loads(request.body)
    except ValueError:
        return JsonResponse({"error": "Invalid JSON body"}, status=400)
    indicators = data.get("indicators") or []
    if not isinstance(indicators, list):
        return JsonResponse({"error": "Expected indicators"}, status=400)
    try:
        window = parse_date_window(data.get("start_date"), data.get("end_date"))
    except InvalidDateWindowError as e:
        return JsonResponse({"error": str(e)}, status=400)
    return JsonResponse(
        {
            "coverage": get_pophive_geo_coverage(
                data.get("geo") or "",
                indicators,
                data.get("age_group") or "",
                fill_method=normalize_fill_method(data.get("fill_method")),
                window=window,
            )
        }
    )


@require_POST
def check_nwss_geo_coverage(request):
    """Tell the selected-indicators modal which NWSS indicators have data for
    one main-dropdown location, per selected NWSS source.

    Expects a JSON body ``{"geo": "geo_type:geo_value", "indicators": [...],
    "nwss_sources": [...]}``, plus optional ``fill_method`` and
    ``start_date``/``end_date`` (no dates means all time), since exports ask
    ``/viz/`` with all of them. See ``get_nwss_geo_coverage`` for the answer.
    """
    try:
        data = json.loads(request.body)
    except ValueError:
        return JsonResponse({"error": "Invalid JSON body"}, status=400)
    indicators = data.get("indicators") or []
    nwss_sources = data.get("nwss_sources") or []
    if not isinstance(indicators, list) or not isinstance(nwss_sources, list):
        return JsonResponse({"error": "Expected indicators and nwss_sources"}, status=400)
    try:
        window = parse_date_window(data.get("start_date"), data.get("end_date"))
    except InvalidDateWindowError as e:
        return JsonResponse({"error": str(e)}, status=400)
    return JsonResponse(
        {
            "coverage": get_nwss_geo_coverage(
                data.get("geo") or "",
                indicators,
                nwss_sources,
                fill_method=normalize_fill_method(data.get("fill_method")),
                window=window,
            )
        }
    )


@require_POST
def check_covidcast_geo_coverage(request):
    """Tell the selected-indicators modal which covidcast indicators have data
    for one geo, and whether v5 or v4 will serve them.

    Expects a JSON body ``{"geo": "geo_type:geo_value", "indicators": [...]}``,
    plus an optional ``fill_method``: exports only fall back to v4 for the
    ``source`` one, so the answer depends on it. Optional ``start_date`` and
    ``end_date`` limit the check to those dates; none means all time.
    """
    try:
        data = json.loads(request.body)
    except ValueError:
        return JsonResponse({"error": "Invalid JSON body"}, status=400)
    geo = data.get("geo") or ""
    indicators = data.get("indicators") or []
    if ":" not in geo or not isinstance(indicators, list):
        return JsonResponse({"error": "Expected geo and indicators"}, status=400)
    fill_method = normalize_fill_method(data.get("fill_method"))
    try:
        window = parse_date_window(data.get("start_date"), data.get("end_date"))
    except InvalidDateWindowError as e:
        return JsonResponse({"error": str(e)}, status=400)
    return JsonResponse(
        {
            "coverage": get_covidcast_geo_coverage(
                geo, indicators, fill_method=fill_method, window=window
            )
        }
    )


def age_group_sort_key(value):
    if value == "all":
        return float("inf")
    if value.startswith("<"):
        return int(value[-1]) - 0.5
    if value.endswith("+"):
        return int(value[:-1]) + 0.5
    return int(value.split("-", 1)[0])


def get_pophive_age_groups(request):
    pophive_age_groups = safe_cache_get("pophive_age_groups", []) or []
    if not pophive_age_groups:
        try:
            response = requests.get(
                settings.EPIDATA_V5_URL + "metadata/extra_key_values/?source=pophive",
                timeout=(5, 30),
            )
            response.raise_for_status()
            pophive_age_groups = response.json().get("extra_key_values", {}).get(
                "age_group", []
            )
            pophive_age_groups.sort(key=age_group_sort_key)
            safe_cache_set("pophive_age_groups", pophive_age_groups, 60 * 60 * 24)
        except requests.RequestException:
            logger.exception("Error getting pophive age groups")
    return JsonResponse({"age_groups": pophive_age_groups})
