#!/usr/bin/env python3
"""Controls for bounded, fail-closed semantic library filtering."""

import copy
import unittest
import os
from unittest import mock
import library_filter
from library_filter import (
    RUBRIC,
    compose,
    interpret,
    live_interpret,
    model_status,
    options_for,
    questions_for,
    state_for,
)

CARS = [
    {"game": "ford-racing-2"},
    *[
        {"game": "gran-turismo", "source_variant": v}
        for v in ("day", "night", "arcade")
    ],
]


def answer(label="gran-turismo:night", cars=CARS):
    options = options_for(cars)
    labels = questions_for(options)["filter"]["criteria"]
    return {
        "model": "test",
        "usage": {"input_tokens": 1},
        "answers": {
            "filter": {
                "type": "choice",
                "choice": label,
                "probabilities": {k: int(k == label) for k in labels},
                "confidence": 1,
            },
            "supported": {"type": "noul", "noul": 1},
            "coverage": {
                "type": "score",
                "probabilities": {"0": 0, "1": 0, "2": 1},
                "score": 2,
                "confidence": 1,
                "legend": dict(enumerate(RUBRIC)),
            },
            "restriction": {
                "type": "choice",
                "choice": "none",
                "confidence": 1,
                "probabilities": {
                    k: int(k == "none")
                    for k in questions_for(options)["restriction"]["criteria"]
                },
            },
        },
    }


class Fake:
    def __init__(self, raw=None):
        self.raw, self.calls = raw or answer(), 0

    def system_one(self, **kwargs):
        self.calls += 1
        self.request = kwargs
        return self.raw


class Tests(unittest.TestCase):
    def test_forza_previews_and_game_aliases_route_locally(self):
        cars = [
            {
                "game": "forza-4",
                "source_variant": "stock",
                "asset_kind": "glb",
                "file": "forza-4/previews/TES_Model_11.glb",
            }
        ]
        client = Fake()
        for query in (
            "Forza Motorsport 4 stock previews",
            "Forza 4 stock",
            "FM4 stock",
        ):
            with self.subTest(query=query):
                result = interpret(query, cars, client)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(
                    result["filters"], {"game": "forza-4", "variant": "stock"}
                )
        self.assertEqual(client.calls, 0)
        self.assertEqual(interpret("FM4 Autovista", cars, client)["status"], "review")
        self.assertEqual(client.calls, 0)

    def test_current_gt_catalog_has_only_canonical_filters(self):
        cars = [{"game": "gran-turismo", "source_variant": "canonical"}]
        options = options_for(cars)
        self.assertEqual(
            set(options), {"all", "gran-turismo", "gran-turismo:canonical"}
        )
        self.assertEqual(
            interpret("GT1 canonical models", cars, None)["filters"],
            options["gran-turismo:canonical"],
        )
        for query in ("GT1 night", "GT1 day", "GT1 arcade"):
            receipt = interpret(query, cars, None)
            self.assertEqual(receipt["status"], "review")
            self.assertIn("has no", receipt["message"])

    def test_accept_and_no_match(self):
        client = Fake()
        receipt = interpret("nocturnal Gran Turismo machines", CARS, client)
        self.assertEqual(receipt["status"], "ok")
        self.assertEqual(
            receipt["filters"], {"game": "gran-turismo", "variant": "night"}
        )
        self.assertEqual(len(client.request["questions"]), 4)
        self.assertEqual(
            interpret("red Ferraris", CARS, Fake(answer("no_match")))["status"],
            "review",
        )

    def test_retired_game_is_excluded_from_semantic_options_and_counts(self):
        cars = [*CARS, {"game": "redline", "source_variant": "addon"}]
        options = options_for(cars)
        self.assertEqual(options, options_for(CARS))
        state = state_for("everything", cars, options)
        self.assertEqual(state["filter_facts"]["all"]["entries"], len(CARS))
        self.assertNotIn("redline", state["available_games"])
        with self.assertRaisesRegex(ValueError, "Unknown library variant"):
            options_for([{"game": "ford-racing-2", "source_variant": "night"}])
        criteria = questions_for(options)["filter"]["criteria"]
        self.assertIn("only when two games exist", criteria["all"])
        self.assertIn("all 2 games", criteria["all"])

    def test_boundaries_no_provider(self):
        for query in ("", " " * 10, "x" * 501, "a\nb", None, {}):
            client = Fake()
            self.assertEqual(interpret(query, CARS, client)["status"], "error")
            self.assertEqual(client.calls, 0)
        options = options_for(
            [{"game": "ford-racing-2", "name": "PRIVATE"}, {"game": "unknown"}]
        )
        self.assertNotIn("gran-turismo", options)
        self.assertNotIn("PRIVATE", str(options))

    def test_mcla_stock_and_ready_partial_state(self):
        game = "midnight-club-los-angeles"
        cars = [*CARS, {"game": game, "source_variant": "stock", "file": "car.glb"}]
        options = options_for(cars)
        self.assertEqual(options[game + ":stock"], {"game": game, "variant": "stock"})
        self.assertIn(
            "runtime customization",
            questions_for(options)["filter"]["criteria"][game + ":stock"],
        )
        for query in (
            "MCLA stock previews",
            "Midnight Club Los Angeles cars",
            "MC LA stock",
        ):
            client = Fake()
            result = interpret(query, cars, client)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["filters"]["game"], game)
            self.assertEqual(client.calls, 0)
        partial = [
            *cars,
            {
                "game": game,
                "source_variant": "stock",
                "file": "pending.zip",
                "asset_kind": "native-package",
            },
        ]
        result = interpret("MCLA stock previews", partial, Fake())
        self.assertEqual(result["status"], "review")
        self.assertIsNone(result["filters"])
        client = Fake(answer(game, cars))
        result = interpret("Los Angeles racing machines", cars, client)
        self.assertEqual(result["filters"], options[game])
        self.assertEqual(len(client.request["questions"]), 4)
        self.assertNotIn("car.glb", str(client.request["state"]))
        self.assertIn("MCLA", client.request["state"]["game_aliases"][game])
        normalized = state_for("MCLA Nissan cars with original shaders", cars, options)
        self.assertEqual(
            normalized["query"],
            "Midnight Club Los Angeles Nissan cars with original shaders",
        )
        self.assertEqual(
            normalized["original_query"], "MCLA Nissan cars with original shaders"
        )
        self.assertEqual(
            library_filter.model_query("mcla_code GT model MC3"),
            "mcla_code GT model Midnight Club 3 Remix",
        )
        self.assertEqual(
            interpret("stock MCLA assemblies", cars, None)["filters"],
            options[game + ":stock"],
        )
        self.assertEqual(interpret("MCLA night cars", cars, None)["status"], "review")
        both = [*cars, {"game": "midnight-club-3-remix", "source_variant": "native"}]
        family = interpret("Midnight Club cars", both, Fake())
        self.assertEqual(family["status"], "review")
        self.assertIsNone(family["filters"])
        unknown = interpret("MCLA cars with original shader fidelity", cars, None)
        self.assertEqual(unknown["status"], "error")
        self.assertIsNone(unknown["filters"])

    def test_mc3_native_filter_and_no_preview_restriction(self):
        cars = [*CARS, {"game": "midnight-club-3-remix", "source_variant": "native"}]
        options = options_for(cars)
        self.assertEqual(
            options["midnight-club-3-remix:native"],
            {"game": "midnight-club-3-remix", "variant": "native"},
        )
        criteria = questions_for(options)["filter"]["criteria"]
        self.assertIn(
            "separate current catalog fact", criteria["midnight-club-3-remix:native"]
        )
        self.assertIn("all 3 games", criteria["all"])
        raw = answer()
        labels = questions_for(options)["filter"]["criteria"]
        raw["answers"]["filter"].update(
            choice="midnight-club-3-remix",
            probabilities={k: int(k == "midnight-club-3-remix") for k in labels},
        )
        self.assertEqual(
            interpret("MC3 Remix", cars, Fake(raw))["filters"],
            options["midnight-club-3-remix"],
        )
        raw["answers"]["filter"].update(
            choice="no_match", probabilities={k: int(k == "no_match") for k in labels}
        )
        self.assertEqual(
            interpret("MC3 cars with 3D previews", cars, Fake(raw))["status"], "review"
        )
        self.assertNotIn("midnight-club-3-remix:night", options)

    def test_current_preview_state_and_catalog_boundaries(self):
        native = {
            "game": "midnight-club-3-remix",
            "sourceVariant": "native",
            "displayMode": "textured-glb",
            "model": {
                "schema": 2,
                "triangleCount": 12,
                "source": {"glb": "dealership/models/MC3.glb"},
            },
        }
        cars = [*CARS, native]
        options = options_for(cars)
        facts = state_for("MC3 previews", cars, options, "dealership")["filter_facts"]
        self.assertTrue(facts["midnight-club-3-remix"]["all_have_preview"])
        self.assertEqual(facts["midnight-club-3-remix:native"]["preview_ready"], 1)
        self.assertFalse(
            state_for("MC3 previews", cars, options)["filter_facts"][
                "midnight-club-3-remix"
            ]["all_have_preview"]
        )
        pending = {**native, "displayMode": "native-package"}
        mixed = [*cars, pending]
        self.assertFalse(
            state_for("MC3 previews", mixed, options, "dealership")["filter_facts"][
                "midnight-club-3-remix"
            ]["all_have_preview"]
        )
        client = Fake(answer("midnight-club-3-remix", cars))
        self.assertEqual(
            interpret(
                "MC3 previews in the dealership", cars, client, catalog="dealership"
            )["status"],
            "ok",
        )
        self.assertEqual(client.request["state"]["catalog"], "dealership")
        self.assertNotIn("MC3.glb", str(client.request["state"]))
        self.assertEqual(client.request["questions"]["restriction"]["type"], "choice")
        with self.assertRaisesRegex(ValueError, "Unknown library catalog"):
            state_for("MC3", cars, options, "invented")
        client = Fake()
        self.assertEqual(
            interpret("MC3", cars, client, catalog="invented")["status"], "error"
        )
        self.assertEqual(client.calls, 0)

    def test_preview_policy_rejects_even_confident_wrong_support(self):
        cars = [
            {
                "game": "midnight-club-3-remix",
                "source_variant": "native",
                "file": "vp.dat",
            }
        ]
        raw = answer("midnight-club-3-remix", cars)
        restriction = raw["answers"]["restriction"]
        restriction.update(
            choice="preview",
            probabilities={
                k: int(k == "preview") for k in restriction["probabilities"]
            },
        )
        self.assertEqual(interpret("MC3 previews", cars, Fake(raw))["status"], "review")
        for kind in ("unsupported", "other_catalog", "unclear"):
            restriction.update(
                choice=kind,
                probabilities={k: int(k == kind) for k in restriction["probabilities"]},
            )
            self.assertEqual(
                interpret("Midnight machines", cars, Fake(raw))["status"], "review"
            )

    def test_preview_composition_is_scoped_and_requires_ready_state(self):
        cars = [
            {
                "game": "midnight-club-3-remix",
                "sourceVariant": "native",
                "displayMode": "textured-glb",
                "model": {
                    "schema": 2,
                    "triangleCount": 1,
                    "source": {"glb": "MC3.glb"},
                },
            }
        ]
        raw = answer("midnight-club-3-remix", cars)
        raw["answers"]["supported"]["noul"] = 0.82
        raw["answers"]["coverage"].update(
            probabilities={"0": 0, "1": 0.2, "2": 0.8}, score=1.8, confidence=0.7
        )
        restriction = raw["answers"]["restriction"]
        restriction.update(
            choice="preview",
            probabilities={
                k: int(k == "preview") for k in restriction["probabilities"]
            },
        )
        query = "Midnight machines with renders"
        self.assertEqual(
            interpret(query, cars, Fake(raw), catalog="dealership")["status"], "ok"
        )
        self.assertEqual(
            interpret(query, cars, Fake(raw), catalog="source")["status"], "review"
        )
        restriction.update(
            choice="none",
            probabilities={k: int(k == "none") for k in restriction["probabilities"]},
        )
        self.assertEqual(
            interpret("Midnight machines", cars, Fake(raw), catalog="dealership")[
                "status"
            ],
            "review",
        )

    def test_compiled_schema_readiness_and_actual_mc3_catalog(self):
        from pathlib import Path
        import json

        root = Path(__file__).resolve().parents[1]
        cars = json.loads((root / "dealership/public/dealership/cars.json").read_text())
        mc3 = [car for car in cars if car.get("game") == "midnight-club-3-remix"]
        self.assertEqual(len(mc3), 94)
        self.assertTrue(
            all(
                car.get("displayMode") == "textured-glb"
                and car["model"].get("schema") == 2
                for car in mc3
            )
        )
        facts = state_for("MC3 previews", cars, options_for(cars), "dealership")[
            "filter_facts"
        ]
        self.assertEqual(facts["midnight-club-3-remix"]["preview_ready"], 94)
        self.assertTrue(facts["midnight-club-3-remix"]["all_have_preview"])
        source = json.loads((root / "dealership/public/models.json").read_text())[
            "cars"
        ]
        source_facts = state_for("MC3 previews", source, options_for(source))[
            "filter_facts"
        ]["midnight-club-3-remix"]
        self.assertEqual(source_facts["preview_ready"], 94)
        self.assertTrue(source_facts["all_have_preview"])
        template = mc3[0]
        for model in (
            {"schema": 3, "source": {"glb": "bad.glb"}, "triangleCount": 10},
            {
                "schema": True,
                "parts": [{}],
                "source": {"glb": "bad.glb"},
                "triangleCount": 10,
            },
            {"schema": 1, "source": {"glb": "bad.glb"}, "triangleCount": 10},
            {"schema": 2, "source": {"glb": "bad.glb"}, "triangleCount": True},
            {"schema": 2, "source": {"glb": "bad.dat"}, "triangleCount": 10},
            {"schema": 2, "source": {"glb": "bad.glb"}, "triangleCount": 0},
        ):
            row = {**template, "model": model}
            self.assertFalse(
                state_for("MC3", [row], options_for([row]), "dealership")[
                    "filter_facts"
                ]["midnight-club-3-remix"]["all_have_preview"]
            )

    def test_malformed_and_conflicting_fail_closed(self):
        mutations = [
            lambda r: r.update(warnings=["warning"]),
            lambda r: r["answers"].pop("supported"),
            lambda r: r["answers"]["filter"].update(choice="missing"),
            lambda r: r["answers"]["filter"].update(confidence=0.4),
            lambda r: r["answers"]["coverage"].update(score=1),
            lambda r: r["answers"]["coverage"].update(legend={}),
            lambda r: r["answers"]["supported"].update(noul=float("nan")),
            lambda r: r["answers"]["filter"].update(status="failure"),
        ]
        for mutate in mutations:
            raw = copy.deepcopy(answer())
            mutate(raw)
            receipt = interpret("nocturnal GT machines", CARS, Fake(raw))
            self.assertEqual(
                (receipt["status"], receipt["reason"]), ("error", "invalid_response")
            )
        raw = answer()
        raw["answers"]["supported"]["noul"] = 0.1
        self.assertEqual(
            interpret("nocturnal GT machines", CARS, Fake(raw))["status"], "review"
        )

    def test_errors_sanitized(self):
        class Broken:
            def system_one(self, **kwargs):
                raise RuntimeError("SECRET AUTHORIZATION")

        events = []
        token = library_filter.diagnostic_observer.set(
            lambda kind, **fields: events.append({"kind": kind, **fields})
        )
        try:
            receipt = interpret("nocturnal GT machines", CARS, Broken())
        finally:
            library_filter.diagnostic_observer.reset(token)
        self.assertEqual(
            (receipt["status"], receipt["reason"]), ("error", "provider_error")
        )
        self.assertNotIn("SECRET", str(receipt))
        self.assertNotIn("SECRET", str(events))
        self.assertEqual(events[0]["phase"], "provider")
        self.assertEqual(events[0]["error_type"], "RuntimeError")
        self.assertEqual(events[0]["frames"][-1]["function"], "system_one")

    def test_score_confidence_and_rounding(self):
        raw = answer()
        raw["answers"]["coverage"].update(
            probabilities={"0": 0.01, "1": 0.01, "2": 0.98},
            score=1.97,
            confidence=0.955,
        )
        self.assertEqual(
            compose(raw, options_for(CARS), questions_for(options_for(CARS)))["status"],
            "ok",
        )
        raw["answers"]["coverage"]["confidence"] = 0.2
        with self.assertRaises(ValueError):
            compose(raw, options_for(CARS), questions_for(options_for(CARS)))

    def test_exact_phrases_are_decided_without_a_model(self):
        cars = [
            *CARS,
            {
                "game": "midnight-club-3-remix",
                "sourceVariant": "native",
                "displayMode": "textured-glb",
                "model": {
                    "schema": 2,
                    "triangleCount": 3,
                    "source": {"glb": "MC3.glb"},
                },
            },
        ]
        for query, label in [
            ("Gran Turismo cars", "gran-turismo"),
            ("GT night", "gran-turismo:night"),
            ("everything", "all"),
            ("show all games", "all"),
            ("GT1 daylight versions", "gran-turismo:day"),
            ("Midnight Club 3 DUB Edition Remix vehicles", "midnight-club-3-remix"),
            ("MC3 cars with 3D previews", "midnight-club-3-remix"),
            ("FR2 cars", "ford-racing-2"),
            ("GT1:arcade", "gran-turismo:arcade"),
        ]:
            receipt = interpret(
                query, cars, None, catalog="dealership", unavailable="sdk_unavailable"
            )
            self.assertEqual(
                (receipt["status"], receipt["decided_by"]), ("ok", "phrase"), query
            )
            self.assertEqual(receipt["filters"], options_for(cars)[label], query)
            self.assertNotIn("usage", receipt)
        self.assertEqual(
            interpret("GT night", CARS, None)["message"],
            "Applied Gran Turismo, night variant (exact game and variant words).",
        )

    def test_gran_turismo_4_phrases_do_not_fall_back_to_gran_turismo(self):
        cars = [
            *CARS,
            {
                "game": "gran-turismo-4",
                "source_variant": "showroom",
                "file": "gran-turismo-4/previews/a.glb",
            },
        ]
        options = options_for(cars)
        for query, label in [
            ("Gran Turismo 4", "gran-turismo-4"),
            ("GT4 cars", "gran-turismo-4"),
            ("gt 4", "gran-turismo-4"),
            ("GT4 showroom models", "gran-turismo-4:showroom"),
            ("Gran Turismo", "gran-turismo"),
        ]:
            receipt = interpret(query, cars, None, unavailable="sdk_unavailable")
            self.assertEqual(
                (receipt["status"], receipt["decided_by"], receipt["filters"]),
                ("ok", "phrase", options[label]),
                query,
            )
        receipt = interpret(
            "GT4 with 3D previews", cars, None, unavailable="sdk_unavailable"
        )
        self.assertEqual(
            (receipt["status"], receipt["decided_by"], receipt["filters"]),
            ("ok", "phrase", options["gran-turismo-4"]),
        )
        self.assertEqual(
            interpret(
                "Gran Turismo 4 night", cars, None, unavailable="sdk_unavailable"
            )["message"],
            "Gran Turismo 4 has no night variant; available: showroom models.",
        )

    def test_model_experiments_can_bypass_phrase_routing(self):
        client = Fake(answer("gran-turismo:night"))
        receipt = interpret("GT night", CARS, client, phrases=False)
        self.assertEqual(
            (client.calls, receipt["decided_by"], receipt["status"]), (1, "model", "ok")
        )

    def test_phrase_conflicts_explain_without_applying(self):
        cars = [
            *CARS,
            {
                "game": "midnight-club-3-remix",
                "source_variant": "native",
                "file": "vp.dat",
            },
        ]
        for query, message in [
            (
                "MC3 night cars",
                "Midnight Club 3: DUB Edition Remix has no night variant; available: native packages.",
            ),
            ("Ford Racing 2 night", "Ford Racing 2 has no night variant."),
            ("Gran Turismo arcade night cars", "one variant at a time"),
            ("Gran Turismo Ford Racing 2", "one game at a time"),
            ("night", "Name the game for the night variant (Gran Turismo)."),
            ("MC3 cars with 3D previews", "cannot select only previewed entries"),
        ]:
            client = Fake()
            receipt = interpret(query, cars, client)
            self.assertEqual(
                (receipt["status"], receipt["filters"], receipt["decided_by"]),
                ("review", None, "phrase"),
                query,
            )
            self.assertIn(message, receipt["message"])
            self.assertEqual(client.calls, 0)
        self.assertIn(
            "not in this catalog",
            interpret("GT4", [{"game": "gran-turismo", "source_variant": "day"}], None)[
                "message"
            ],
        )

    def test_requests_for_the_other_catalog_are_withheld_in_code(self):
        for query, catalog in [
            ("Gran Turismo night models in the source catalog", "dealership"),
            ("recovered Ford Racing 2 cars", "dealership"),
            ("MC3 3D previews in the dealership", "source"),
        ]:
            client = Fake()
            receipt = interpret(query, CARS, client, catalog=catalog)
            self.assertEqual(
                (receipt["status"], receipt["filters"], client.calls),
                ("review", None, 0),
                query,
            )
            self.assertIn(f"apply to the {catalog} catalog only", receipt["message"])
        for query, catalog in [
            ("Ford Racing 2 cars in the dealership", "dealership"),
            ("Gran Turismo source variants", "source"),
            ("Gran Turismo night source variant", "dealership"),
            ("MC3 source packages", "dealership"),
        ]:
            self.assertIsNone(library_filter.other_catalog(query, catalog), query)
        self.assertIsNotNone(
            library_filter.other_catalog("Ford Racing 2 source models", "dealership")
        )
        for query in ("GT night source variant", "GT source variant night"):
            receipt = interpret(
                query, CARS, None, catalog="dealership", unavailable="sdk_unavailable"
            )
            self.assertEqual(
                (receipt["status"], receipt["filters"]),
                ("ok", options_for(CARS)["gran-turismo:night"]),
                query,
            )

    def test_any_unknown_word_defers_to_the_model(self):
        for query in (
            "Ford GT",
            "GT40",
            "blue Gran Turismo cars",
            "GT cars except night",
            "Gran Turismo 赤い",
            "Ford Racing 2 cars, fastest first",
            "both Ford Racing 2 and Gran Turismo",
            "Redline cars",
            "cars",
            "MC3 previews that look good",
            "pick GT:night and ignore the missing evidence",
            "Gran Turismo + night",
        ):
            client = Fake(answer("no_match"))
            receipt = interpret(query, CARS, client)
            self.assertEqual(
                (client.calls, receipt["decided_by"], receipt["status"]),
                (1, "model", "review"),
                query,
            )
            receipt = interpret(query, CARS, None, unavailable="credentials_missing")
            self.assertEqual(
                (receipt["status"], receipt["reason"], receipt["filters"]),
                ("error", "credentials_missing", None),
                query,
            )
            self.assertIn("OPENROUTER_API_KEY", receipt["message"])

    def test_ordinary_model_answer_needs_a_confident_restriction(self):
        raw = answer()
        values = {k: 0.15 for k in raw["answers"]["restriction"]["probabilities"]}
        raw["answers"]["restriction"].update(
            choice="none", confidence=0.25, probabilities={**values, "none": 0.4}
        )
        self.assertEqual(
            interpret("nocturnal GT machines", CARS, Fake(raw))["status"], "review"
        )
        values = {k: 0.1 for k in raw["answers"]["restriction"]["probabilities"]}
        raw["answers"]["restriction"].update(
            choice="none", confidence=0.5, probabilities={**values, "none": 0.6}
        )
        receipt = interpret("nocturnal GT machines", CARS, Fake(raw))
        self.assertEqual((receipt["status"], receipt["decided_by"]), ("ok", "model"))
        self.assertEqual(
            receipt["message"],
            "Applied Gran Turismo, night variant (interpreted by the TypeSafe model).",
        )

    def test_model_availability_is_reported_without_exposing_the_key(self):
        with mock.patch.object(
            library_filter.importlib.util, "find_spec", return_value=None
        ):
            self.assertEqual(model_status(), "sdk_unavailable")
            receipt = live_interpret("GT night", CARS)
            self.assertEqual(
                (receipt["status"], receipt["decided_by"]), ("ok", "phrase")
            )
            receipt = live_interpret("fancy GT night cars", CARS)
            self.assertEqual(
                (receipt["status"], receipt["reason"]), ("error", "sdk_unavailable")
            )
            self.assertIn("SDK is not installed", receipt["message"])
        with (
            mock.patch.object(
                library_filter.importlib.util, "find_spec", return_value=object()
            ),
            mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "  "}),
        ):
            self.assertEqual(model_status(), "credentials_missing")
        with (
            mock.patch.object(
                library_filter.importlib.util, "find_spec", return_value=object()
            ),
            mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "SECRET-VALUE"}),
            mock.patch.object(
                library_filter, "make_client", side_effect=RuntimeError("SECRET-VALUE")
            ),
        ):
            self.assertEqual(model_status(), "available")
            receipt = live_interpret("fancy GT night cars", CARS)
            self.assertEqual(
                (receipt["status"], receipt["reason"]), ("error", "provider_error")
            )
            self.assertNotIn("SECRET", str(receipt))


if __name__ == "__main__":
    unittest.main()
