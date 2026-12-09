"""Static messages and mappings shared across the indicatorsets utils package."""

FLUVIEW_INDICATORS_MAPPING = {"wili": "%wILI", "ili": "%ILI"}
INVALID_API_KEY_MESSAGE = (
    "API key does not exist. Register a new key at "
    "https://api.delphi.cmu.edu/epidata/admin/registration_form or contact "
    "delphi-support+privacy@andrew.cmu.edu to troubleshoot"
)

NO_DATA_MESSAGE = (
    "No data found for the selected parameters. Try adjusting the date range, "
    "indicators, or locations."
)

# Key, value pairs {"v4 name": "v5 name"}
MIGRATED_DATASOURCES = {
    "nhsn": "nhsn",
    "nssp": "nssp",
    "beta_nssp": "nssp",
    "beta_nssp_github": "nssp",
    "fluview": "fluview_ilinet",
    "fluview_clinical": "fluview_resp_lab_clinical",
    "nchs-mortality": "nchs_mortality",
    "flusurv": "flusurv",
}

# Epidata v5 keys every source on ``fill_method``, naming how gaps in the
# reported series were filled. Users pick one for the whole submission rather
# than per indicator, since a single value keeps mixed selections comparable.
FILL_METHODS = ("source", "ave", "zero")
DEFAULT_FILL_METHOD = ""
# v5 renamed these; pages cached before the rename and saved download links
# still send the old names.
LEGACY_FILL_METHODS = {"fill_ave": "ave", "fill_zero": "zero"}

# Endpoints that are v5-native: they have no v4 equivalent to fall back to, so
# they are not in MIGRATED_DATASOURCES yet every request for them is a v5 one.
V5_NATIVE_ENDPOINTS = ("nwss", "pophive")

# Covidcast-shaped sources that exist only on v5 ({"portal name": "v5 name"}):
# keyed on signal/geo_type/geo_value/reference_time like a migrated covidcast
# source, so they take the covidcast code paths, but never fall back to v4.
# The portal name is both the indicators' data_source and their indicator
# set's endpoint; a set whose endpoint the sheet leaves blank takes the
# portal name (see ``get_related_indicators``). Adding one here is all a new
# such source needs.
V5_ONLY_DATASOURCES = {
    "sleepcycle": "sleepcycle",
    "vha_respiratory_cases": "vha_respiratory_cases",
    "vha_respiratory_vaccinations": "vha_respiratory_vaccinations",
}

# Endpoints served by the covidcast code paths and the main Location(s) list.
COVIDCAST_ENDPOINTS = ("covidcast", *V5_ONLY_DATASOURCES)

# Covidcast geo_types only v5 has, so a geo of one cannot fall back to v4.
V5_ONLY_GEO_TYPES = frozenset({"census_region", "census_division"})

# Per v5 source, the v4 signals v5 names differently: v4 signal ->
# (v5 signal, v5 age_group, or None for none). v5 has no per-age ILINet
# signals; the breakdown is the ``age_group`` extra key on ``num_ili``. Every
# pair was confirmed against live data rather than inferred from the names:
# v4 and v5 report identical values for nat and hhs3 at 2023-10-07 (and
# 1997-10-04 for 25-64, which v4 last reports in 2010).
V5_SIGNAL_RENAMES = {
    "fluview_ilinet": {
        "num_age_0": ("num_ili", "0-4"),
        "num_age_1": ("num_ili", "5-24"),
        "num_age_2": ("num_ili", "25-64"),
        "num_age_3": ("num_ili", "25-49"),
        "num_age_4": ("num_ili", "50-64"),
        "num_age_5": ("num_ili", "65+"),
    },
    "fluview_resp_lab_clinical": {
        "total_a": ("positive_a", None),
        "total_b": ("positive_b", None),
        "percent_positive": ("pct_positive", None),
        "percent_a": ("pct_positive_a", None),
        "percent_b": ("pct_positive_b", None),
    },
}

# v5 sources whose signals come in several ``age_group``s, where only the
# groups asked for are requested; a v4 signal with no age is the "all" group.
# Without the filter, v5 answers ``num_ili`` with every age group at once.
V5_AGE_GROUP_SOURCES = frozenset({"fluview_ilinet"})

# Renames that hold at one v5 geo_type only, applied before
# ``V5_SIGNAL_RENAMES``: (v5 source, geo_type) -> {v4 signal: (v5 signal,
# age_group)}. v5 publishes no ``wili`` for state-level locations (states,
# NYC, NY minus NYC): weighting by state population means nothing within one
# state, and v4's state ``wili`` is identical to its ``ili`` (0 differences
# over 842 weeks for PA, CA, jfk and ny_minus_jfk).
V5_GEO_SIGNAL_RENAMES = {
    ("fluview_ilinet", "state"): {"wili": ("ili", None)},
}
