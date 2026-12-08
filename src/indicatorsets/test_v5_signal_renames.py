"""v4 fluview signals that v5 names differently, routed to v5 when it has them.

v5 has no per-age ILINet signals: the age breakdown is the ``age_group``
extra key on ``num_ili``, so v4's ``num_age_0`` is v5's ``num_ili`` at
``age_group`` 0-4. The clinical-labs signals are plain renames
(``total_a`` -> ``positive_a``). Every request is built from the v5 name,
and every row read back is named by the v4 indicator it answers.
"""

from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from django.core.cache import cache
from django.test import TestCase, override_settings

from indicatorsets.utils.epidata import (
    get_v5_source,
    v5_indicator_key,
    v5_request_params,
    v5_row_key,
)
from indicatorsets.utils.exports import generate_epiweek_export_url
from indicatorsets.utils.geos import get_fluview_geo_coverage
from indicatorsets.utils.previews import preview_epiweek_data
from indicatorsets.utils.query_code import generate_query_code_epiweek
from indicatorsets.utils.sources import EPIWEEK_SOURCES

FLUVIEW = EPIWEEK_SOURCES["fluview"]


def _indicator(name, data_source="fluview"):
    return {"_endpoint": "fluview", "data_source": data_source, "indicator": name}


WILI = _indicator("wili")
NUM_ILI = _indicator("num_ili")
AGE_0 = _indicator("num_age_0")
AGE_5 = _indicator("num_age_5")
CLINICAL_PERCENT = _indicator("percent_positive", "fluview_clinical")
CLINICAL_SPECIMENS = _indicator("total_specimens", "fluview_clinical")

# What v5 lists today.
V5_METADATA = {
    "fluview_ilinet": {
        "signals": ["ili", "num_ili", "num_patients", "num_providers", "wili"]
    },
    "fluview_resp_lab_clinical": {
        "signals": [
            "pct_positive",
            "pct_positive_a",
            "pct_positive_b",
            "positive_a",
            "positive_b",
            "total_specimens",
        ]
    },
}


def _response(payload):
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    return response


def _v5_get(rows_by_source):
    """Fake ``requests.get`` answering v5 /viz/ with fixed rows per source,
    each copied to every requested geo, and recording every call."""
    calls = []

    def fake_get(url, params=None, **kwargs):
        calls.append((url, dict(params or {})))
        if url.endswith("/viz/"):
            geos = str(params.get("geo_value", "")).split(",")
            rows = [
                {**row, "geo_value": geo}
                for row in rows_by_source.get(params["source"], [])
                for geo in geos
            ]
            return _response(rows)
        return _response({"result": -2, "epidata": [], "message": "no results"})

    return fake_get, calls


@patch("indicatorsets.utils.epidata.get_v5_metadata", return_value=V5_METADATA)
class V5SignalRenameTests(TestCase):
    def test_age_signals_are_on_v5_when_num_ili_is(self, _meta):
        self.assertEqual(get_v5_source(AGE_0), "fluview_ilinet")
        self.assertEqual(get_v5_source(AGE_5), "fluview_ilinet")

    def test_age_signals_stay_on_v4_when_v5_lacks_num_ili(self, meta):
        meta.return_value = {"fluview_ilinet": {"signals": ["wili"]}}
        self.assertIsNone(get_v5_source(AGE_0))

    def test_renamed_clinical_signals_are_on_v5(self, _meta):
        self.assertEqual(get_v5_source(CLINICAL_PERCENT), "fluview_resp_lab_clinical")
        self.assertEqual(
            get_v5_source(_indicator("total_a", "fluview_clinical")),
            "fluview_resp_lab_clinical",
        )

    def test_request_asks_for_the_v5_signal_and_only_the_chosen_age_groups(self, _meta):
        self.assertEqual(
            v5_request_params("fluview_ilinet", ["wili", "num_age_0", "num_age_5"]),
            {
                "signal": "wili,num_ili",
                "extra_keys": "age_group:all,age_group:0-4,age_group:65+",
            },
        )

    def test_a_total_signal_is_asked_for_its_all_ages_series_only(self, _meta):
        # v5 returns every age group of num_ili otherwise, all named num_ili.
        self.assertEqual(
            v5_request_params("fluview_ilinet", ["num_ili"]),
            {"signal": "num_ili", "extra_keys": "age_group:all"},
        )

    def test_age_signals_alone_leave_the_all_ages_series_out(self, _meta):
        self.assertEqual(
            v5_request_params("fluview_ilinet", ["num_age_0", "num_age_2"]),
            {"signal": "num_ili", "extra_keys": "age_group:0-4,age_group:25-64"},
        )

    def test_clinical_request_uses_v5_names_and_no_age_filter(self, _meta):
        self.assertEqual(
            v5_request_params(
                "fluview_resp_lab_clinical", ["percent_positive", "total_specimens", "total_a"]
            ),
            {"signal": "pct_positive,total_specimens,positive_a"},
        )

    def test_sources_without_renames_are_untouched(self, _meta):
        self.assertEqual(
            v5_request_params("flusurv", ["rate_overall", "rate_age_0"]),
            {"signal": "rate_overall,rate_age_0"},
        )

    def test_rows_match_the_v4_indicator_they_answer_and_no_other(self, _meta):
        for name, row in (
            ("num_age_0", {"signal": "num_ili", "age_group": "0-4"}),
            ("num_age_2", {"signal": "num_ili", "age_group": "25-64"}),
            ("num_age_3", {"signal": "num_ili", "age_group": "25-49"}),
            ("num_age_5", {"signal": "num_ili", "age_group": "65+"}),
            ("num_ili", {"signal": "num_ili", "age_group": "all"}),
            ("wili", {"signal": "wili", "age_group": "all"}),
            ("wili", {"signal": "wili"}),
        ):
            with self.subTest(name=name, row=row):
                self.assertEqual(
                    v5_indicator_key("fluview_ilinet", name),
                    v5_row_key("fluview_ilinet", row),
                )
        # The all-ages series never passes for an age group, nor one for it.
        all_ages = v5_row_key("fluview_ilinet", {"signal": "num_ili", "age_group": "all"})
        self.assertNotEqual(v5_indicator_key("fluview_ilinet", "num_age_0"), all_ages)
        self.assertNotEqual(
            v5_indicator_key("fluview_ilinet", "num_ili"),
            v5_row_key("fluview_ilinet", {"signal": "num_ili", "age_group": "0-4"}),
        )

    def test_clinical_rows_match_both_spellings_of_a_renamed_signal(self, _meta):
        row = v5_row_key("fluview_resp_lab_clinical", {"signal": "pct_positive"})
        self.assertEqual(v5_indicator_key("fluview_resp_lab_clinical", "percent_positive"), row)
        self.assertEqual(v5_indicator_key("fluview_resp_lab_clinical", "pct_positive"), row)

    def test_rows_of_sources_without_age_groups_ignore_their_age_group(self, _meta):
        # pophive rows carry the one age_group asked for; that is a filter.
        self.assertEqual(
            v5_row_key("pophive", {"signal": "x", "age_group": "0-4"}),
            v5_indicator_key("pophive", "x"),
        )


@override_settings(
    EPIDATA_URL="https://v4.test/", EPIDATA_V5_URL="https://v5.test/", EPIDATA_API_KEY="key"
)
@patch("indicatorsets.utils.epidata.get_v5_metadata", return_value=V5_METADATA)
class FluviewV5RenameCoverageTests(TestCase):
    def _coverage(self, geo, indicators, fake, **kwargs):
        with patch("indicatorsets.utils.geos.requests.get", side_effect=fake):
            return {
                e["indicator"]: e
                for e in get_fluview_geo_coverage(geo, indicators, **kwargs)
            }

    def test_age_signal_is_answered_by_v5(self, _meta):
        fake, calls = _v5_get(
            {
                "fluview_ilinet": [
                    {"signal": "wili", "age_group": "all", "value": 1.2},
                    {"signal": "num_ili", "age_group": "0-4", "value": 5},
                ]
            }
        )
        coverage = self._coverage("nation:US", [WILI, AGE_0], fake)
        self.assertEqual(
            (coverage["num_age_0"]["covered"], coverage["num_age_0"]["route"]),
            (True, "v5"),
        )
        self.assertEqual((coverage["wili"]["covered"], coverage["wili"]["route"]), (True, "v5"))
        [(url, params)] = calls
        self.assertEqual(url, "https://v5.test/viz/")
        self.assertEqual(params["signal"], "wili,num_ili")
        self.assertEqual(params["extra_keys"], "age_group:all,age_group:0-4")

    def test_renamed_clinical_signal_is_answered_by_v5(self, _meta):
        fake, calls = _v5_get(
            {"fluview_resp_lab_clinical": [{"signal": "pct_positive", "value": 1.1}]}
        )
        coverage = self._coverage("nation:US", [CLINICAL_PERCENT], fake)
        self.assertEqual(
            (coverage["percent_positive"]["covered"], coverage["percent_positive"]["route"]),
            (True, "v5"),
        )
        [(_url, params)] = calls
        self.assertEqual(params["signal"], "pct_positive")
        self.assertNotIn("extra_keys", params)

    def test_v5_lacking_an_age_group_falls_back_to_v4(self, _meta):
        # States have no age breakdown on either API; v4 answers, as Export does.
        fake, calls = _v5_get(
            {"fluview_ilinet": [{"signal": "num_ili", "age_group": "all", "value": 9}]}
        )
        coverage = self._coverage("state:PA", [AGE_0], fake)
        self.assertIs(coverage["num_age_0"]["covered"], False)
        self.assertEqual(
            [url for url, _p in calls], ["https://v5.test/viz/", "https://v4.test/fluview/"]
        )


@override_settings(EPIDATA_URL="https://v4.test/", EPIDATA_V5_URL="https://v5.test/")
@patch("indicatorsets.utils.epidata.get_v5_metadata", return_value=V5_METADATA)
class FluviewV5RenameExportTests(TestCase):
    def setUp(self):
        cache.clear()

    def _export(self, indicators, rows_by_source, geos=({"id": "nat"},)):
        fake, calls = _v5_get(rows_by_source)
        with patch("indicatorsets.utils.epidata.requests.get", side_effect=fake):
            commands = generate_epiweek_export_url(
                FLUVIEW,
                list(geos),
                "2023-10-01",
                "2023-10-31",
                None,
                "csv",
                indicators,
            )
        return commands, calls

    def test_age_signals_export_from_v5_filtered_to_their_age_groups(self, _meta):
        commands, calls = self._export(
            [WILI, AGE_5],
            {
                "fluview_ilinet": [
                    {"signal": "wili", "age_group": "all", "value": 1.2},
                    {"signal": "num_ili", "age_group": "65+", "value": 5},
                ]
            },
        )
        [command] = commands
        self.assertIn("curl -o", command)
        self.assertNotIn("wget", command)
        export_url = command.rsplit(">", 2)[1].split("<", 1)[0]
        query = parse_qs(urlparse(export_url).query)
        self.assertEqual(query["signal"], ["wili,num_ili"])
        # 65+ must survive the URL: a bare "+" would reach v5 as a space.
        self.assertEqual(query["extra_keys"], ["age_group:all,age_group:65+"])
        download_url = command.split('href="', 1)[1].split('"', 1)[0]
        download_query = parse_qs(urlparse(download_url).query)
        self.assertEqual(download_query["extra_keys"], ["age_group:all,age_group:65+"])
        [(_url, probe)] = calls
        self.assertEqual(probe["signal"], "wili,num_ili")
        self.assertEqual(probe["extra_keys"], "age_group:all,age_group:65+")

    def test_renamed_clinical_signal_exports_from_v5(self, _meta):
        commands, _calls = self._export(
            [CLINICAL_PERCENT],
            {"fluview_resp_lab_clinical": [{"signal": "pct_positive", "value": 1.1}]},
        )
        [command] = commands
        self.assertIn("signal=pct_positive&", command)
        self.assertNotIn("extra_keys", command)

    def test_a_location_v5_lacks_an_age_group_for_exports_from_v4(self, _meta):
        commands, _calls = self._export(
            [AGE_0],
            {"fluview_ilinet": [{"signal": "num_ili", "age_group": "all", "value": 9}]},
            geos=({"id": "PA"},),
        )
        self.assertEqual(len(commands), 1)
        self.assertIn("wget", commands[0])
        self.assertIn("regions=PA", commands[0])


@override_settings(EPIDATA_URL="https://v4.test/", EPIDATA_V5_URL="https://v5.test/")
@patch("indicatorsets.utils.epidata.get_v5_metadata", return_value=V5_METADATA)
class FluviewV5RenamePreviewTests(TestCase):
    def test_each_indicator_is_previewed_under_its_v5_name(self, _meta):
        fake, calls = _v5_get(
            {
                "fluview_ilinet": [{"signal": "num_ili", "age_group": "0-4", "value": 5}],
                "fluview_resp_lab_clinical": [{"signal": "pct_positive", "value": 1.1}],
            }
        )
        with patch("indicatorsets.utils.previews.requests.get", side_effect=fake):
            preview_epiweek_data(
                FLUVIEW,
                [{"id": "nat"}],
                "2023-10-01",
                "2023-10-31",
                None,
                "json",
                [AGE_0, CLINICAL_PERCENT],
            )
        viz = {p["source"]: p for url, p in calls if url.endswith("/viz/")}
        self.assertEqual(viz["fluview_ilinet"]["signal"], "num_ili")
        self.assertEqual(viz["fluview_ilinet"]["extra_keys"], "age_group:0-4")
        self.assertEqual(viz["fluview_resp_lab_clinical"]["signal"], "pct_positive")
        self.assertNotIn("extra_keys", viz["fluview_resp_lab_clinical"])
        self.assertFalse([url for url, _p in calls if url.startswith("https://v4.test/")])


@patch("indicatorsets.utils.epidata.get_v5_metadata", return_value=V5_METADATA)
class FluviewV5RenameQueryCodeTests(TestCase):
    def test_snippets_use_v5_names_and_keep_only_the_chosen_age_groups(self, _meta):
        python_blocks, r_blocks = generate_query_code_epiweek(
            FLUVIEW,
            [{"id": "nat"}],
            "2023-10-01",
            "2023-10-31",
            [WILI, AGE_0],
        )
        python_code = "".join(python_blocks)
        r_code = "".join(r_blocks)
        self.assertNotIn("pub_fluview", python_code)
        self.assertIn('    signals=["wili", "num_ili"],\n', python_code)
        self.assertIn(
            'fluview_ilinet_nation_v5_df = fluview_ilinet_nation_v5_df['
            'fluview_ilinet_nation_v5_df["age_group"].isin(["all", "0-4"])]\n',
            python_code,
        )
        self.assertIn('    signals = c("wili", "num_ili"),\n', r_code)
        self.assertIn(
            "epidata_fluview_ilinet_nation_v5 <- epidata_fluview_ilinet_nation_v5["
            'epidata_fluview_ilinet_nation_v5$age_group %in% c("all", "0-4"), ]\n',
            r_code,
        )

    def test_clinical_snippets_use_v5_names_without_an_age_filter(self, _meta):
        python_blocks, _r_blocks = generate_query_code_epiweek(
            FLUVIEW,
            [{"id": "nat"}],
            "2023-10-01",
            "2023-10-31",
            [CLINICAL_PERCENT, CLINICAL_SPECIMENS],
        )
        python_code = "".join(python_blocks)
        self.assertIn('    signals=["pct_positive", "total_specimens"],\n', python_code)
        self.assertNotIn("age_group", python_code)


# v5 has no state-level wili: weighting by state population means nothing
# within one state, and v4's state wili is identical to its ili. So at a
# state-level location, wili is asked of v5 as ili.


@patch("indicatorsets.utils.epidata.get_v5_metadata", return_value=V5_METADATA)
class FluviewStateWiliTests(TestCase):
    def test_state_wili_is_asked_for_as_ili(self, _meta):
        self.assertEqual(
            v5_request_params("fluview_ilinet", ["wili"], geo_type="state"),
            {"signal": "ili", "extra_keys": "age_group:all"},
        )
        self.assertEqual(
            v5_request_params("fluview_ilinet", ["wili", "ili"], geo_type="state"),
            {"signal": "ili", "extra_keys": "age_group:all"},
        )

    def test_wili_elsewhere_is_wili(self, _meta):
        for geo_type in ("nation", "hhs", "census_division", None):
            with self.subTest(geo_type=geo_type):
                self.assertEqual(
                    v5_request_params("fluview_ilinet", ["wili"], geo_type=geo_type)["signal"],
                    "wili",
                )

    def test_state_ili_rows_answer_for_wili(self, _meta):
        row = v5_row_key("fluview_ilinet", {"signal": "ili", "age_group": "all"})
        self.assertEqual(v5_indicator_key("fluview_ilinet", "wili", geo_type="state"), row)
        self.assertNotEqual(v5_indicator_key("fluview_ilinet", "wili", geo_type="hhs"), row)


@override_settings(
    EPIDATA_URL="https://v4.test/", EPIDATA_V5_URL="https://v5.test/", EPIDATA_API_KEY="key"
)
@patch("indicatorsets.utils.epidata.get_v5_metadata", return_value=V5_METADATA)
class FluviewStateWiliRoutingTests(TestCase):
    STATE_ILI = {"fluview_ilinet": [{"signal": "ili", "age_group": "all", "value": 1.5}]}

    def setUp(self):
        cache.clear()

    def test_coverage_answers_state_wili_from_v5(self, _meta):
        fake, calls = _v5_get(self.STATE_ILI)
        with patch("indicatorsets.utils.geos.requests.get", side_effect=fake):
            coverage = {e["indicator"]: e for e in get_fluview_geo_coverage("state:PA", [WILI])}
        self.assertEqual((coverage["wili"]["covered"], coverage["wili"]["route"]), (True, "v5"))
        [(url, params)] = calls
        self.assertEqual((url, params["signal"]), ("https://v5.test/viz/", "ili"))

    def test_state_wili_exports_from_v5(self, _meta):
        fake, calls = _v5_get(self.STATE_ILI)
        with patch("indicatorsets.utils.epidata.requests.get", side_effect=fake):
            commands = generate_epiweek_export_url(
                FLUVIEW, [{"id": "PA"}], "2023-10-01", "2023-10-31", None, "csv", [WILI]
            )
        [command] = commands
        self.assertNotIn("wget", command)
        self.assertIn("signal=ili&", command)
        self.assertIn("geo_value=pa&", command)

    def test_state_wili_previews_from_v5(self, _meta):
        fake, calls = _v5_get(self.STATE_ILI)
        with patch("indicatorsets.utils.previews.requests.get", side_effect=fake):
            preview_epiweek_data(
                FLUVIEW, [{"id": "PA"}], "2023-10-01", "2023-10-31", None, "json", [WILI]
            )
        self.assertEqual([(url, p["signal"]) for url, p in calls], [("https://v5.test/viz/", "ili")])

    def test_query_code_asks_for_ili_at_states_and_wili_elsewhere(self, _meta):
        python_blocks, _r = generate_query_code_epiweek(
            FLUVIEW, [{"id": "nat"}, {"id": "PA"}], "2023-10-01", "2023-10-31", [WILI]
        )
        python_code = "".join(python_blocks)
        nation, state = (
            block for block in python_blocks if "_nation_" in block or "_state_" in block
        )
        self.assertIn('signals=["wili"]', nation)
        self.assertIn('signals=["ili"]', state)
        self.assertNotIn("pub_fluview", python_code)
