"""Generators for the Python/R snippets that reproduce a user's query."""

from textwrap import dedent

from indicatorsets.utils.constants import DEFAULT_FILL_METHOD
from indicatorsets.utils.epidata import (
    group_v5_indicators_by_source,
    split_v4_v5_indicators,
    v5_request_params,
)
from indicatorsets.utils.helpers import get_epiweek
from indicatorsets.utils.locations import group_covidcast_geos
from indicatorsets.utils.nwss import nwss_source_ids


def _python_snapshot_call(variable, args):
    """Render ``variable = epidata.epidata_snapshot(...).df()``.

    ``args`` are ``(name, literal)`` pairs; a ``None`` literal is left out, so
    an unset fill_method drops its argument and Epidata applies its default.
    """
    lines = [f"{variable} = epidata.epidata_snapshot("]
    lines += [f"    {name}={value}," for name, value in args if value is not None]
    lines.append(").df()")
    return "\n".join(lines) + "\n"


def _r_snapshot_call(variable, args):
    """Render ``variable <- epidata_snapshot(...)``; see ``_python_snapshot_call``.

    R rejects a trailing comma, so only the arguments actually present are
    comma-separated.
    """
    present = [f"    {name} = {value}" for name, value in args if value is not None]
    return f"{variable} <- epidata_snapshot(\n" + ",\n".join(present) + "\n)\n"


def _fill_method_literal(fill_method):
    return f'"{fill_method}"' if fill_method else None


def generate_v5_covidcast_snippets(
    v5_indicators,
    v5_source,
    data_source,
    geo_type,
    geo_values,
    start_date,
    end_date,
    fill_method=DEFAULT_FILL_METHOD,
):
    """Build the v5 snippets for indicators whose source has migrated.

    Both epidatpy's and epidatr's ``epidata_snapshot()`` take a list/vector of
    signals, so each client batches every v5 indicator for this geo_type into
    a single call -- mirroring how the v4 branch batches its signals into one
    ``pub_covidcast`` call. The ``_v5`` suffix on the variable names keeps them
    from clobbering the v4 block's variables in a mixed group.
    """
    python_code_blocks = []
    r_code_blocks = []
    if v5_indicators:
        signals_list = ", ".join(
            f'"{indicator["indicator"]}"' for indicator in v5_indicators
        )
        geo_values_list = ", ".join(f'"{geo_value}"' for geo_value in geo_values)
        data_source_safe = data_source.replace("-", "_")
        fill = _fill_method_literal(fill_method)
        python_code_blocks.append(
            _python_snapshot_call(
                f"{data_source_safe}_{geo_type}_v5_df",
                [
                    ("source", f'"{v5_source}"'),
                    ("signals", f"[{signals_list}]"),
                    ("geo_type", f'"{geo_type}"'),
                    ("geo_values", f"[{geo_values_list}]"),
                    ("reference_time", f'EpiRange("{start_date}", "{end_date}")'),
                    ("fill_method", fill),
                ],
            )
        )
        r_code_blocks.append(
            _r_snapshot_call(
                f"epidata_{data_source_safe}_{geo_type}_v5",
                [
                    ("source", f'"{v5_source}"'),
                    ("signals", f"c({signals_list})"),
                    ("geo_type", f'"{geo_type}"'),
                    ("geo_values", f"c({geo_values_list})"),
                    ("reference_time", f'epirange("{start_date}", "{end_date}")'),
                    ("fill_method", fill),
                ],
            )
        )
    return python_code_blocks, r_code_blocks


def generate_v4_covidcast_snippet(
    data_source, indicators_str, time_type, geo_type, geo_values, start_date, end_date
):
    """Build the single ``pub_covidcast`` snippet covering every v4 indicator.

    ``pub_covidcast`` takes a comma-joined ``signals`` string, so all v4
    indicators for this geo_type are fetched in one call.
    """
    if time_type == "week":
        start_week, end_week = get_epiweek(start_date, end_date)
        python_time_values = f"EpiRange({start_week}, {end_week})"
        r_time_values = f"epirange({start_week}, {end_week})"
    else:
        start_day = start_date.replace("-", "")
        end_day = end_date.replace("-", "")
        python_time_values = f"EpiRange({start_day}, {end_day})"
        r_time_values = f"epirange({start_day}, {end_day})"
    python_code_block = dedent(
        f"""\
        {data_source.replace('-', '_')}_{geo_type}_df = epidata.pub_covidcast(
            data_source="{data_source}",
            signals="{indicators_str}",
            geo_type="{geo_type}",
            time_type="{time_type}",
            geo_values="{','.join(geo_values)}",
            time_values={python_time_values},
        ).df()
    """
    )
    r_code_block = dedent(
        f"""\
        epidata_{data_source.replace("-", "_")}_{geo_type} <- pub_covidcast(
            source = "{data_source}",
            signals = "{indicators_str}",
            geo_type = "{geo_type}",
            time_type = "{time_type}",
            geo_values = "{','.join(geo_values)}",
            time_values = {r_time_values}
        )
    """
    )
    return python_code_block, r_code_block


def generate_query_code_covidcast(
    indicators,
    covidcast_geos,
    start_date,
    end_date,
    data_source,
    indicators_str,
    fill_method=DEFAULT_FILL_METHOD,
):
    """Generate snippets for a covidcast data source, routing per indicator.

    Signals this source has migrated to Epidata v5 get an ``epidata_snapshot()``
    call; anything still on v4 keeps its ``pub_covidcast`` call. ``indicators_str``
    is only used when nothing has migrated; otherwise the v4 signal list is
    recomputed from the indicators that are actually still on v4.
    """
    python_code_blocks = []
    r_code_blocks = []
    v5_indicators, v4_indicators, v5_source = split_v4_v5_indicators(indicators)
    if v5_indicators:
        indicators_str = ",".join(
            [indicator["indicator"] for indicator in v4_indicators]
        )
    time_type = (v4_indicators[0].get("time_type") or "").lower() if v4_indicators else None
    # Census regions and divisions only exist on v5, so v4 gets its own, smaller grouping.
    v4_geos = group_covidcast_geos(covidcast_geos)
    geos = group_covidcast_geos(covidcast_geos, on_v5=bool(v5_indicators))
    for geo_type, geo_values in geos.items():
        v5_python_blocks, v5_r_blocks = generate_v5_covidcast_snippets(
            v5_indicators,
            v5_source,
            data_source,
            geo_type,
            geo_values,
            start_date,
            end_date,
            fill_method,
        )
        python_code_blocks.extend(v5_python_blocks)
        r_code_blocks.extend(v5_r_blocks)
        if not v4_indicators or geo_type not in v4_geos:
            continue
        v4_python_block, v4_r_block = generate_v4_covidcast_snippet(
            data_source,
            indicators_str,
            time_type,
            geo_type,
            v4_geos[geo_type],
            start_date,
            end_date,
        )
        python_code_blocks.append(v4_python_block)
        r_code_blocks.append(v4_r_block)
    return python_code_blocks, r_code_blocks





def generate_v5_epiweek_snippets(
    source,
    v5_indicators,
    geos,
    start_date,
    end_date,
    fill_method=DEFAULT_FILL_METHOD,
):
    """Build the v5 snippets for epiweek indicators whose source has migrated.

    Mirrors ``generate_v5_covidcast_snippets``: migrated signals are batched
    into one ``epidata_snapshot()`` call per v5 geo_type. Epiweek geo ids do
    not carry an explicit geo_type the way covidcast_geos does, and every
    endpoint spells them differently, so ``source`` supplies the bucketing --
    see ``EpiweekSource.group_geos_by_v5_type``.

    Batching is also per v5 source, not per endpoint: one endpoint can serve
    several data sources mapping to different v5 sources, and asking one
    source for another's signals returns the wrong data rather than an error.
    The v5 source name goes into the variable name for the same reason --
    several sources in one request would otherwise generate identically-named
    dataframes, each clobbering the last.
    """
    python_code_blocks = []
    r_code_blocks = []
    grouped_geos = source.group_geos_by_v5_type(geos)
    for v5_source, indicators in group_v5_indicators_by_source(v5_indicators).items():
        for geo_type, geo_values in grouped_geos.items():
            # v5's names can depend on the geo_type (state wili is ili).
            request = v5_request_params(
                v5_source, [indicator["indicator"] for indicator in indicators], geo_type
            )
            signals_list = ", ".join(
                f'"{signal}"' for signal in request["signal"].split(",")
            )
            # The age groups asked for, kept by filtering the returned dataframe,
            # as the pophive snippet does: epidatpy has no extra-key argument.
            age_groups = [
                key.split(":", 1)[1]
                for key in request.get("extra_keys", "").split(",")
                if key
            ]
            age_groups_list = ", ".join(f'"{age}"' for age in age_groups)
            geo_values_str = ", ".join(f'"{geo_value}"' for geo_value in geo_values)
            fill = _fill_method_literal(fill_method)
            python_name = f"{v5_source}_{geo_type}_v5_df"
            python_block = _python_snapshot_call(
                python_name,
                [
                    ("source", f'"{v5_source}"'),
                    ("signals", f"[{signals_list}]"),
                    ("geo_type", f'"{geo_type}"'),
                    ("geo_values", f"[{geo_values_str}]"),
                    ("reference_time", f'EpiRange("{start_date}", "{end_date}")'),
                    ("fill_method", fill),
                ],
            )
            r_name = f"epidata_{v5_source}_{geo_type}_v5"
            r_block = _r_snapshot_call(
                r_name,
                [
                    ("source", f'"{v5_source}"'),
                    ("signals", f"c({signals_list})"),
                    ("geo_type", f'"{geo_type}"'),
                    ("geo_values", f"c({geo_values_str})"),
                    ("reference_time", f'epirange("{start_date}", "{end_date}")'),
                    ("fill_method", fill),
                ],
            )
            if age_groups:
                python_block += (
                    f'{python_name} = {python_name}['
                    f'{python_name}["age_group"].isin([{age_groups_list}])]\n'
                )
                r_block += (
                    f"{r_name} <- {r_name}["
                    f"{r_name}$age_group %in% c({age_groups_list}), ]\n"
                )
            python_code_blocks.append(python_block)
            r_code_blocks.append(r_block)
    return python_code_blocks, r_code_blocks


def generate_v4_epiweek_snippet(source, data_source, geos, start_date, end_date):
    """Build the ``pub_{data_source}`` snippet for an epiweek-based endpoint.

    ``data_source`` is the actual v4 URL segment to call. It is often the same
    as ``source.key``, but not always: one :class:`EpiweekSource` (one geo
    widget, one ``_endpoint``) can cover several data sources that live at
    different v4 endpoints, so the caller passes the indicator's own
    ``data_source`` rather than letting this assume ``source.key``.

    These endpoints return every signal unfiltered, so this always covers the
    full geo list regardless of which indicators are still on v4.
    """
    geo_values = ",".join([geo["id"] for geo in geos])
    start_week, end_week = get_epiweek(start_date, end_date)
    var_name = data_source.replace("-", "_")
    python_code_block = dedent(
        f"""\
        {var_name}_df = epidata.pub_{data_source}(
            {source.geo_param}="{geo_values}",
            epiweeks="{start_week}-{end_week}",
        ).df()
    """
    )
    r_code_block = dedent(
        f"""\
        epidata_{var_name} <- pub_{data_source}(
            {source.geo_param} = "{geo_values}",
            epiweeks = epirange({start_week}, {end_week})
        )
    """
    )
    return python_code_block, r_code_block


def generate_query_code_epiweek(
    source,
    geos,
    start_date,
    end_date,
    indicators,
    fill_method=DEFAULT_FILL_METHOD,
):
    """Generate snippets for an epiweek-based endpoint, routing per indicator.

    Signals whose source has migrated to v5 get an ``epidata_snapshot()``
    call, batched per v5 source. Anything still on v4 keeps a
    ``pub_{data_source}`` call, one per distinct v4 ``data_source`` still
    present -- one endpoint can cover several data sources, and they can
    migrate independently. Those v4 calls are unfiltered, since these
    endpoints return every signal regardless of what's requested.

    ``get_v5_source`` fails closed to v4, so a source that has not migrated
    keeps emitting exactly the snippet it did before.

    Args:
        source: The :class:`EpiweekSource` describing the endpoint.
        geos: Selected geos, each a dict with an ``id`` key.
        indicators: All submitted indicators; only ones for this source are used.

    Returns:
        A ``(python_code_blocks, r_code_blocks)`` pair.
    """
    python_code_blocks = []
    r_code_blocks = []
    source_indicators = [i for i in indicators if i["_endpoint"] == source.key]
    v5_indicators, v4_indicators, _ = split_v4_v5_indicators(source_indicators)
    v5_python_blocks, v5_r_blocks = generate_v5_epiweek_snippets(
        source, v5_indicators, geos, start_date, end_date, fill_method
    )
    python_code_blocks.extend(v5_python_blocks)
    r_code_blocks.extend(v5_r_blocks)
    if v4_indicators or not v5_indicators:
        v4_data_sources = sorted({i["data_source"] for i in v4_indicators}) or [
            source.key
        ]
        for data_source in v4_data_sources:
            v4_python_block, v4_r_block = generate_v4_epiweek_snippet(
                source, data_source, geos, start_date, end_date
            )
            python_code_blocks.append(v4_python_block)
            r_code_blocks.append(v4_r_block)
    return python_code_blocks, r_code_blocks


def generate_query_code_pophive(
    indicators,
    start_date,
    end_date,
    pophive_geos,
    pophive_age_group,
    fill_method=DEFAULT_FILL_METHOD,
):
    """Generate epidatpy/epidatr snippets for the pophive endpoint.

    Every pophive indicator shares one source, so all of them are batched
    into one ``epidata_snapshot()`` call per geo, the same way the covidcast
    branch batches its signals. epidatr filters ``age_group`` server-side via
    its named extra-key argument; epidatpy's client has no such argument yet,
    so the Python snippet filters the returned dataframe locally instead.
    """
    python_code_blocks = []
    r_code_blocks = []
    pophive_indicators = [i for i in indicators if i["_endpoint"] == "pophive"]
    if not pophive_indicators:
        return python_code_blocks, r_code_blocks
    signals_list = ", ".join(f'"{i["indicator"]}"' for i in pophive_indicators)
    age_group = "all"
    if pophive_age_group:
        age_group = pophive_age_group[0]["id"]
    fill = _fill_method_literal(fill_method)
    for geo in pophive_geos:
        name = f"pophive_{geo['geo_type']}_{geo['id']}"
        python_code_blocks.append(
            _python_snapshot_call(
                f"{name}_df",
                [
                    ("source", '"pophive"'),
                    ("signals", f"[{signals_list}]"),
                    ("geo_type", f'"{geo["geo_type"]}"'),
                    ("geo_values", f'"{geo["id"]}"'),
                    ("reference_time", f'EpiRange("{start_date}", "{end_date}")'),
                    ("fill_method", fill),
                ],
            )
            + f'{name}_df = {name}_df[{name}_df["age_group"] == "{age_group}"]\n'
        )
        r_code_blocks.append(
            _r_snapshot_call(
                f"epidata_{name}",
                [
                    ("source", '"pophive"'),
                    ("signals", f"c({signals_list})"),
                    ("geo_type", f'"{geo["geo_type"]}"'),
                    ("geo_values", f'"{geo["id"]}"'),
                    ("reference_time", f'epirange("{start_date}", "{end_date}")'),
                    ("fill_method", fill),
                    ("age_group", f'"{age_group}"'),
                ],
            )
        )
    return python_code_blocks, r_code_blocks


def generate_query_code_nwss(
    indicators,
    start_date,
    end_date,
    nwss_geographic_value,
    nwss_source,
    fill_method,
):
    """Generate epidatpy/epidatr snippets for the nwss endpoint.

    Every nwss indicator shares one source, so all of them are batched into
    one ``epidata_snapshot()`` call per wastewater source, the same way the
    covidcast branch batches its signals. ``fill_method`` is a native
    parameter on both clients. epidatr filters ``nwss_source`` server-side
    via its named extra-key argument; epidatpy's client has no such argument
    yet, so the Python snippet filters the returned dataframe locally. No
    source selected means every source: one unfiltered call.
    """
    python_code_blocks = []
    r_code_blocks = []
    nwss_indicators = [i for i in indicators if i["_endpoint"] == "nwss"]
    if not nwss_indicators:
        return python_code_blocks, r_code_blocks
    signals_list = ", ".join(f'"{i["indicator"]}"' for i in nwss_indicators)
    geo_values_list = ", ".join(f'"{geo}"' for geo in nwss_geographic_value)
    fill = _fill_method_literal(fill_method)
    for source_id in nwss_source_ids(nwss_source):
        name = f"nwss_source_{source_id}" if source_id else "nwss"
        python_code = _python_snapshot_call(
            f"{name}_df",
            [
                ("source", '"nwss"'),
                ("signals", f"[{signals_list}]"),
                ("geo_type", '"sewershed"'),
                ("geo_values", f"[{geo_values_list}]"),
                ("reference_time", f'EpiRange("{start_date}", "{end_date}")'),
                ("fill_method", fill),
            ],
        )
        r_args = [
            ("source", '"nwss"'),
            ("signals", f"c({signals_list})"),
            ("geo_type", '"sewershed"'),
            ("geo_values", f"c({geo_values_list})"),
            ("reference_time", f'epirange("{start_date}", "{end_date}")'),
            ("fill_method", fill),
        ]
        if source_id:
            python_code += f'{name}_df = {name}_df[{name}_df["nwss_source"] == "{source_id}"]\n'
            r_args.append(("nwss_source", f'"{source_id}"'))
        python_code_blocks.append(python_code)
        r_code_blocks.append(_r_snapshot_call(f"epidata_{name}", r_args))
    return python_code_blocks, r_code_blocks
