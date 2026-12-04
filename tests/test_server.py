"""Control values from the GrowLab app's own tests (test/calc_test.dart, test/dli_test.dart) and their published
sources (FAO-56, Hanna Instruments, OSU HLA-6722), through the MCP client the way ChatGPT or Claude would call the
tools.  Run: python -m unittest discover tests"""
import asyncio
import unittest

from growlab_mcp import core as s


def call(tool, args):
    from mcp import Client

    from growlab_mcp import server

    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(tool, args)

    r = asyncio.run(run())
    return (not r.is_error, r.structured_content if not r.is_error else r.content[0].text)


class Core(unittest.TestCase):
    def test_svp_matches_fao_table(self):
        # calc_test.dart "matches the FAO table": FAO-56 Annex 2, Table 2.3.
        self.assertAlmostEqual(s.svp(20), 2.338, delta=0.001)
        self.assertAlmostEqual(s.svp(25), 3.168, delta=0.001)
        self.assertAlmostEqual(s.svp(30), 4.243, delta=0.001)

    def test_vpd_and_dew_point(self):
        # calc_test.dart: leaf = air 25 °C at 50 % → 1.584; leaf 23 °C, air 25 °C at 60 % → 0.908;
        # dew point of 25 °C at 60 % ≈ 16.7 °C; the RH inverse round-trips.
        self.assertAlmostEqual(s.leaf_vpd(25, 25, 50), 1.584, delta=0.001)
        self.assertAlmostEqual(s.leaf_vpd(25, 23, 60), 0.908, delta=0.002)
        self.assertAlmostEqual(s.dew_point(25, 60), 16.7, delta=0.05)
        self.assertAlmostEqual(s.dew_point(20, 100), 20, places=9)
        self.assertIsNone(s.dew_point(25, 0))
        rh = s.rh_for_vpd(26, 24, 1.0)
        self.assertAlmostEqual(s.leaf_vpd(26, 24, rh), 1.0, places=9)

    def test_corrections(self):
        # calc_test.dart "reservoir corrections".
        c = s.correct_reservoir(100, 2.0, 1.5, 0, 2)
        self.assertEqual(c.kind, "dilute")
        self.assertAlmostEqual(c.add_litres, 33.33, delta=0.01)
        self.assertAlmostEqual(c.drain_litres, 25, places=9)
        self.assertAlmostEqual(s.correct_reservoir(100, 1.0, 1.5, 0.2, 2).strength, 0.25, places=9)
        self.assertEqual(s.correct_reservoir(100, 1.52, 1.5, 0, 2).kind, "on_target")
        self.assertIsNone(s.correct_reservoir(100, 1.0, 0.3, 0.4, 2))
        t = s.top_up(80, 100, 2.0, 1.5, 0, 2)
        self.assertEqual(t.strength, 0)
        self.assertAlmostEqual(t.result_ec, 1.6, places=9)

    def test_starter_schedule(self):
        # calc_test.dart "crop starter weeks span the OSU range".
        tomato = s.starter_weeks(s.crop_by_name("tomato"))
        self.assertEqual(len(tomato), 14)
        self.assertEqual(tomato[0], ("seedling", 2.0))
        self.assertEqual(tomato[-1], ("flowering", 4.0))
        lettuce = s.starter_weeks(s.crop_by_name("Lettuce"))
        self.assertEqual(len(lettuce), 6)
        self.assertNotIn("flowering", [w[0] for w in lettuce])
        self.assertEqual(lettuce[-1][1], 1.8)
        self.assertEqual(len(s.CROPS), 23)  # HLA-6722 rows the app uses
        self.assertEqual(s.crop_by_name("zucchini").id, "courgette")

    def test_doses_and_strength(self):
        # calc_test.dart "doses" and "mixing to EC".
        self.assertAlmostEqual(s.dose_amount(2, "ml_per_l", 40, 0.5), 40, places=9)
        self.assertAlmostEqual(s.dose_amount(1, "tsp_per_gal", 10 * s.LITRES_PER_GALLON) / s.ML_PER_TSP, 10, places=9)
        self.assertAlmostEqual(s.dose_amount(4, "g_per_gal", 5 * s.LITRES_PER_GALLON), 20, places=9)
        self.assertAlmostEqual(s.strength_for_ec(1.4, 0.2, 1.6), 0.75, places=9)
        self.assertEqual(s.strength_for_ec(0.3, 0.5, 1.6), 0)
        self.assertAlmostEqual(s.calibrate_full_dose_ec(1.8, 0.2, 0.5), 3.2, places=9)

    def test_dli(self):
        # dli_test.dart: 100 µmol/m²/s for 13 h is 4.68 mol/m²/day (Ohio State OHCEAC); 250 PPFD to 12 mol → 13.33 h.
        self.assertAlmostEqual(s.dli(100, 13), 4.68, places=9)
        self.assertAlmostEqual(s.hours_for(250, 12), 13.33, delta=0.01)


class Tools(unittest.TestCase):
    def test_ec_ppm_scales(self):
        # calc_test.dart "EC scales": 1.4 mS/cm = 700 (500 scale) / 980 (700 scale); 840 on the 700 scale = 1.2.
        ok, r = call("convert_ec_ppm", {"value": 1.4})
        self.assertTrue(ok, r)
        self.assertEqual((r["ppm_500_scale"], r["ppm_700_scale"], r["ec_us_cm"]), (700, 980, 1400))
        self.assertAlmostEqual(r["ppm_640_scale"], 896, places=6)  # site converter's chart row
        ok, r = call("convert_ec_ppm", {"value": 840, "from_unit": "ppm700", "crop": "lettuce"})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(r["ec_ms_cm"], 1.2, places=9)
        self.assertEqual(r["ppm_500_scale"], 600)
        self.assertEqual(r["crop_check"]["verdict"], "in_range")
        # 1.413 mS/cm calibration fluid: ~706.5 on the 500 scale, ~989.1 on the 700 scale.
        ok, r = call("convert_ec_ppm", {"value": 1413, "from_unit": "us_cm"})
        self.assertEqual((r["ppm_500_scale"], r["ppm_700_scale"]), (706.5, 989.1))

    def test_dose_to_target_ec(self):
        # strength = (1.4 − 0.2) / 1.6 = 75 % (calc_test.dart), 2 ml/L into 40 L → 60 ml.
        ok, r = call("calculate_nutrient_doses", {
            "reservoir_volume": 40, "products": [{"name": "Grow", "dose": 2, "dose_unit": "ml_per_l"}],
            "water_ec": 0.2, "full_dose_ec": 1.6, "target_ec": 1.4})
        self.assertTrue(ok, r)
        self.assertEqual(r["strength_percent"], 75)
        self.assertAlmostEqual(r["products"][0]["amount"], 60, places=6)
        self.assertAlmostEqual(r["expected_ec_ms_cm"], 1.4, places=6)
        self.assertIn("utm_source=mcp", r["more"]["app_page"])

    def test_dose_calibrated_line_in_gallons(self):
        # GH Flora grow, 10 US gal: 56 / 52 / 38 ml; a half-strength test mix reading 1.8 over 0.2 water → 3.2 full.
        ok, r = call("calculate_nutrient_doses", {
            "reservoir_volume": 10, "volume_unit": "gal", "nutrient_line": "gh_flora_3part",
            "water_ec": 0.2, "test_mix_measured_ec": 1.8, "test_mix_strength_percent": 50})
        self.assertTrue(ok, r)
        self.assertEqual([p["amount"] for p in r["products"]], [56, 52, 38])
        self.assertAlmostEqual(r["full_dose_ec_ms_cm"], 3.2, places=6)
        self.assertAlmostEqual(r["expected_ec_ms_cm"], 3.4, places=6)

    def test_dose_unit_warning(self):
        # 20 ml "per litre" is over the app's 10 ml/L rule of thumb: probably per gallon.
        ok, r = call("calculate_nutrient_doses", {
            "reservoir_volume": 20, "products": [{"name": "A", "dose": 20, "dose_unit": "ml_per_l"}]})
        self.assertTrue(ok, r)
        self.assertTrue(any("per gallon" in w for w in r["warnings"]), r["warnings"])

    def test_correct_and_top_up(self):
        ok, r = call("correct_reservoir_ec", {"reservoir_volume": 100, "current_ec": 2.0, "target_ec": 1.5})
        self.assertTrue(ok, r)
        self.assertEqual(r["action"], "add_water")
        self.assertAlmostEqual(r["add_water"], 33.33, places=6)
        self.assertEqual(r["or_drain_and_refill"], 25)
        # calc_test.dart "top-up doses only the added water": 60 → 100 L, 2.0 → 1.5, full dose 2 → 37.5 % in 40 L.
        ok, r = call("correct_reservoir_ec", {"reservoir_volume": 100, "current_volume": 60, "current_ec": 2.0,
                                              "target_ec": 1.5, "full_dose_ec": 2})
        self.assertTrue(ok, r)
        self.assertEqual(r["action"], "top_up_with_nutrients")
        self.assertEqual((r["strength_percent"], r["dosed_water"], r["result_ec_ms_cm"]), (37.5, 40, 1.5))
        # Too weak: 25 % of the label dose (calc_test.dart "too weak: strengthen").
        ok, r = call("correct_reservoir_ec", {"reservoir_volume": 100, "current_ec": 1.0, "target_ec": 1.5,
                                              "water_ec": 0.2, "full_dose_ec": 2})
        self.assertEqual((r["action"], r["strength_percent"]), ("add_nutrients", 25))
        ok, r = call("correct_reservoir_ec", {"reservoir_volume": 100, "current_ec": 1.0, "target_ec": 0.3,
                                              "water_ec": 0.4})
        self.assertEqual(r["action"], "cannot_reach")

    def test_vpd_tool(self):
        # 25 °C air, 60 %, leaf 2 °C cooler → 0.908 kPa (calc_test.dart), in the vegetative band; same in °F.
        ok, r = call("calculate_leaf_vpd", {"air_temp": 25, "relative_humidity_percent": 60})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(r["vpd_kpa"], 0.91, places=6)
        self.assertEqual(r["verdict"], "Vegetative: in range.")
        self.assertEqual(r["dew_point"], 16.7)
        lo, hi = r["humidity_for_band"]["low_percent"], r["humidity_for_band"]["high_percent"]
        self.assertTrue(lo < 60 < hi)
        ok, f = call("calculate_leaf_vpd", {"air_temp": 77, "relative_humidity_percent": 60, "temp_unit": "f"})
        self.assertTrue(ok, f)
        self.assertEqual(f["vpd_kpa"], r["vpd_kpa"])
        # Leaf below the dew point: condensation.
        ok, w = call("calculate_leaf_vpd", {"air_temp": 25, "relative_humidity_percent": 95, "leaf_offset": -3})
        self.assertTrue(w["condensation"])

    def test_crop_targets(self):
        ok, r = call("get_crop_ec_ph_targets", {"crop": "Tomatoes", "stage": "seedling"})
        self.assertTrue(ok, r)
        t = r["crops"][0]
        self.assertEqual((t["ec_low_ms_cm"], t["ec_high_ms_cm"], t["ph_low"], t["ph_high"]), (2.0, 4.0, 6.0, 6.5))
        self.assertEqual(t["stage_ec_ms_cm"], 2.0)
        self.assertEqual(len(t["starter_schedule"]), 14)
        ok, r = call("get_crop_ec_ph_targets", {})
        self.assertEqual(len(r["crops"]), 23)

    def test_limits(self):
        for tool, args in (
            ("convert_ec_ppm", {"value": float("inf")}),
            ("convert_ec_ppm", {"value": float("nan")}),
            ("convert_ec_ppm", {"value": 1e12}),
            ("convert_ec_ppm", {"value": -1}),
            ("calculate_nutrient_doses", {"reservoir_volume": 1e12, "nutrient_line": "jacks_321"}),
            ("calculate_nutrient_doses", {"reservoir_volume": 10, "products": [
                {"name": "A", "dose": 1, "dose_unit": "ml_per_l"}] * 50}),
            ("calculate_nutrient_doses", {"reservoir_volume": 10, "products": [
                {"name": "x" * 500, "dose": 1, "dose_unit": "ml_per_l"}]}),
            ("calculate_leaf_vpd", {"air_temp": 25, "relative_humidity_percent": 150}),
            ("get_crop_ec_ph_targets", {"crop": "y" * 500}),
        ):
            ok, _ = call(tool, args)
            self.assertFalse(ok, (tool, args))
        # Reasons reach the model, not just "Error executing tool".
        ok, msg = call("calculate_nutrient_doses", {"reservoir_volume": 10})
        self.assertFalse(ok)
        self.assertIn("products", msg)
        ok, msg = call("get_crop_ec_ph_targets", {"crop": "unicorn"})
        self.assertIn("Known crops", msg)
        ok, msg = call("calculate_leaf_vpd", {"air_temp": 25, "relative_humidity_percent": 50, "temp_unit": "f"})
        self.assertIn("air temperature", msg)
        ok, msg = call("correct_reservoir_ec", {"reservoir_volume": 100, "current_ec": 1.0, "target_ec": 1.5})
        self.assertIn("full_dose_ec", msg)


if __name__ == "__main__":
    unittest.main()
