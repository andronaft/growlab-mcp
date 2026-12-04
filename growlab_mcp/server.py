"""GrowLab MCP: hydroponic nutrient, EC/ppm and VPD math as a read-only MCP server (Python MCP SDK 2.x).

    pip install -r requirements.txt && python server.py      # http://127.0.0.1:8000/mcp
    python server.py --stdio                                 # for Claude Desktop, Cursor and other local clients
The Dre Dev MCP host imports this package next to the other apps' servers and mounts build_app() at /growlab.

Pure arithmetic on the user's numbers: nothing is stored, nothing is logged with the inputs, nothing is sent anywhere.
"""
import math
import os
import sys
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import core as s
from .links import AppLinks, WEBSITE_URL, app_links

MAX_VOLUME = 1e6  # litres or gallons: far above any reservoir, low enough that no call can strain the server
MAX_EC_VALUE = 1e5  # in the chosen EC unit (100 000 µS/cm = 100 mS/cm), far above any nutrient solution
MAX_PRODUCTS = 20
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _ro(title: str) -> ToolAnnotations:
    """READ_ONLY with the tool's title: directories (Claude's) read annotations.title."""
    return READ_ONLY.model_copy(update={"title": title})
MEASURE = ("Treat the numbers as a starting point: EC is taken as proportional to the dose, which holds in the dilute "
           "range used in hydroponics. Mix, stir, then measure EC and pH and adjust.")

EcUnit = Literal["ms_cm", "us_cm", "ppm500", "ppm640", "ppm700"]
EC_UNIT_HELP = ("ms_cm = mS/cm (EC), us_cm = µS/cm, ppm500 = TDS meter on the 500 (NaCl) scale, ppm640 = 640 scale, "
                "ppm700 = 700 (442) scale")
EC_LABEL = {"ms_cm": "mS/cm", "us_cm": "µS/cm", "ppm500": "ppm (500 scale)", "ppm640": "ppm (640 scale)",
            "ppm700": "ppm (700 scale)"}
DoseUnit = Literal["ml_per_l", "ml_per_gal", "tsp_per_gal", "g_per_l", "g_per_gal"]
VolumeUnit = Literal["l", "gal"]
Stage = Literal["seedling", "vegetative", "flowering"]
LineId = Literal["gh_flora_3part", "masterblend_4_18_38", "jacks_321", "foxfarm_grow_big_hydro"]

server = MCPServer(
    name="growlab",
    title="GrowLab: Hydroponic Nutrient Calculator",
    version="0.1.0",
    website_url=WEBSITE_URL,
    instructions=(
        "Hydroponics math from the GrowLab app: EC to ppm on the 500, 640 and 700 scales and back, how many ml or "
        "grams of each nutrient part go into a reservoir (any brand, from the label doses), how to fix a reservoir "
        "whose EC is too high or too low or that needs topping up, leaf VPD with the humidity to aim for, and the "
        "EC and pH ranges for 23 hydroponic crops (OSU Extension HLA-6722). Ask the user which scale their meter uses "
        "before reading a ppm number, and for the reservoir volume and the label doses before dosing; mixing to a "
        "target EC needs the EC the full dose adds (or one test mix). Give amounts with their unit and pass on the "
        "warnings. All results are estimates: tell the user to measure EC and pH after mixing."
    ),
)


def _ec_in(value: float | None, unit: str) -> float | None:
    return None if value is None else s.to_ec(value, unit)


def _r(x: float, digits: int = 2) -> float:
    return round(x, digits)


def _litres(volume: float, unit: str) -> float:
    return volume * s.LITRES_PER_GALLON if unit == "gal" else volume


def _vol_out(litres: float, unit: str) -> float:
    return _r(litres / s.LITRES_PER_GALLON if unit == "gal" else litres)


def _crop(name: str) -> s.Crop:
    crop = s.crop_by_name(name)
    if crop is None:
        raise ToolError(f"Unknown crop: {name}. Known crops: " + ", ".join(c.name for c in s.CROPS) + ".")
    return crop


class ProductIn(BaseModel):
    name: str = Field(min_length=1, max_length=80, description="The product as on its label, e.g. 'FloraGro', 'Part A'")
    dose: float = Field(gt=0, le=1000, allow_inf_nan=False, description="The full label dose, in dose_unit")
    dose_unit: DoseUnit = Field(description="How the label states the dose: ml_per_l, ml_per_gal, tsp_per_gal "
                                            "(US teaspoons per US gallon), g_per_l or g_per_gal")


class ProductAmount(BaseModel):
    name: str
    label_dose: str
    amount: float = Field(description="ml for liquids, g for powders, for the water given")
    amount_unit: Literal["ml", "g"]
    teaspoons: float | None = Field(None, description="The same amount in US teaspoons (liquids)")


def _amounts(products: list[tuple[str, float, str]], litres: float, strength: float,
             warnings: list[str]) -> list[ProductAmount]:
    out = []
    for name, dose, unit in products:
        liquid = s.DOSE_UNITS[unit][0]
        ml_or_g = s.dose_amount(dose, unit, litres, strength)
        out.append(ProductAmount(name=name, label_dose=f"{dose:g} {unit.replace('_per_', '/')}",
                                 amount=_r(ml_or_g), amount_unit="ml" if liquid else "g",
                                 teaspoons=_r(ml_or_g / s.ML_PER_TSP) if liquid else None))
        if s.dose_looks_too_high(dose, unit):
            per_l = dose * s.DOSE_UNITS[unit][1]
            twin = s.PER_GALLON_TWIN.get(unit)
            hint = (f" Does the label give it per gallon ({twin.replace('_per_', '/')})? Typed per litre, it would be "
                    f"3.8 times too strong." if twin else " Check the unit on the label.")
            warnings.append(f"{name}: {per_l:.1f} {'ml' if liquid else 'g'} in every litre of water is a lot for a "
                            f"nutrient concentrate.{hint} (GrowLab's own rule of thumb, over 10 ml or g per litre, "
                            f"not a published limit.)")
    return out


def _products(products: list[ProductIn] | None, line: str | None) -> tuple[list[tuple[str, float, str]], str | None]:
    if products:
        return [(p.name, p.dose, p.dose_unit) for p in products], None
    if line:
        nl = s.NUTRIENT_LINES[line]
        return list(nl.products), (f"{nl.line}: label doses from {nl.source}, checked {nl.checked}. Labels change: "
                                   f"compare with your bottle.")
    return [], None


# ---------------------------------------------------------------- EC ↔ ppm

class CropRangeCheck(BaseModel):
    crop: str
    ec_low_ms_cm: float
    ec_high_ms_cm: float
    low_in_your_unit: float
    high_in_your_unit: float
    verdict: Literal["below", "in_range", "above"]
    ph_low: float
    ph_high: float
    source: str


class EcConversion(BaseModel):
    ec_ms_cm: float = Field(description="Electrical conductivity in mS/cm (= dS/m)")
    ec_us_cm: float
    ppm_500_scale: float = Field(description="TDS meter on the 500 / NaCl scale (EC µS/cm × 0.5)")
    ppm_640_scale: float = Field(description="640 scale (EC µS/cm × 0.64)")
    ppm_700_scale: float = Field(description="TDS meter on the 700 / 442 scale (EC µS/cm × 0.7)")
    cf: float = Field(description="Conductivity factor, CF = EC mS/cm × 10")
    crop_check: CropRangeCheck | None = None
    which_scale_is_my_meter: str
    warnings: list[str]
    method: str
    more: AppLinks


@server.tool(title="Convert EC to ppm (500, 640, 700 scale) and back", annotations=_ro("Convert EC to ppm (500, 640, 700 scale) and back"))
def convert_ec_ppm(
    value: float = Field(ge=0, le=MAX_EC_VALUE, allow_inf_nan=False, description="The reading to convert"),
    from_unit: EcUnit = Field("ms_cm", description=EC_UNIT_HELP),
    crop: str | None = Field(None, max_length=60,
                             description="Optional crop to check the reading against (e.g. 'lettuce', 'tomato')"),
) -> EcConversion:
    """Convert a hydroponic nutrient solution reading between EC (mS/cm, µS/cm, CF) and TDS ppm on the 500 (NaCl),
    640 and 700 (442) scales, and optionally check it against the crop's optimum EC range from Oklahoma State
    University Extension HLA-6722. ppm = EC in µS/cm × 0.5 or × 0.7 (Hanna Instruments); 640 is EC × 640. Use it when
    a feeding chart is in a different ppm scale than the user's meter: 840 ppm on the 700 scale is 1.2 mS/cm, which a
    500-scale meter shows as 600 ppm."""
    ec = s.to_ec(value, from_unit)
    warnings = []
    if ec > s.MAX_SOLUTION_EC:
        warnings.append(f"{ec:.2f} mS/cm is more than a nutrient solution reads (up to about 6): check the unit or "
                        f"the meter's scale.")
    elif 0 < ec < s.MIN_SOLUTION_EC:
        warnings.append(f"{ec:.3f} mS/cm is about plain water, not a nutrient solution: check the unit.")
    check = None
    if crop:
        c = _crop(crop)
        place = s.place(ec, (c.ec_low, c.ec_high))
        check = CropRangeCheck(crop=c.name, ec_low_ms_cm=c.ec_low, ec_high_ms_cm=c.ec_high,
                               low_in_your_unit=_r(s.from_ec(c.ec_low, from_unit)),
                               high_in_your_unit=_r(s.from_ec(c.ec_high, from_unit)),
                               verdict=("below", "in_range", "above")[place + 1], ph_low=c.ph_low, ph_high=c.ph_high,
                               source=s.CROP_SOURCE)
    return EcConversion(
        ec_ms_cm=_r(ec, 3), ec_us_cm=_r(ec * 1000, 1),
        ppm_500_scale=_r(ec * 500, 1), ppm_640_scale=_r(ec * 640, 1), ppm_700_scale=_r(ec * 700, 1),
        cf=_r(ec * 10, 2), crop_check=check,
        which_scale_is_my_meter=("Dip the meter in 1.413 mS/cm calibration solution: about 706.5 ppm means the 500 "
                                 "scale, about 904.3 the 640 scale, about 989.1 the 700 scale."),
        warnings=warnings,
        method=("ppm = EC µS/cm × 0.5 (NaCl-calibrated meters) or × 0.7 (442 meters), Hanna Instruments, \"What is "
                "the relationship between TDS and EC?\". The 640 scale is plain arithmetic (× 0.64): no meter maker's "
                "manual we found confirms it, so check your meter's manual. A TDS meter measures conductivity, not "
                "weight: compare feeds in EC."),
        more=app_links("convert_ec_ppm"),
    )


# ---------------------------------------------------------------- dosing

class DoseResult(BaseModel):
    water_volume: float
    volume_unit: str
    water_litres: float
    strength_percent: float = Field(description="Share of the full label dose used, %")
    strength_from: str = Field(description="Where the strength came from: your input, or mixing to the target EC")
    products: list[ProductAmount]
    full_dose_ec_ms_cm: float | None = Field(None, description="EC the full label dose adds on top of the water")
    target_ec_ms_cm: float | None = None
    expected_ec_ms_cm: float | None = Field(None, description="Expected EC of the fresh mix, water included")
    expected_ec_in_your_unit: float | None = None
    ec_unit: str
    order: str
    warnings: list[str]
    method: str
    more: AppLinks


@server.tool(title="Nutrient amounts for a hydroponic reservoir (ml, g, tsp)", annotations=_ro("Nutrient amounts for a hydroponic reservoir (ml, g, tsp)"))
def calculate_nutrient_doses(
    reservoir_volume: float = Field(gt=0, le=MAX_VOLUME, allow_inf_nan=False, description="Water to mix into"),
    volume_unit: VolumeUnit = Field("l", description="l = litres, gal = US gallons"),
    products: list[ProductIn] | None = Field(None, max_length=MAX_PRODUCTS,
                                             description="The nutrient parts with their full label doses, any brand"),
    nutrient_line: LineId | None = Field(None, description="Instead of products: a line's published label doses "
                                                           "(GH Flora 3-part grow, Masterblend 4-18-38, Jack's 321, "
                                                           "FoxFarm Grow Big Hydro)"),
    strength_percent: float = Field(100, ge=0, le=400, allow_inf_nan=False,
                                    description="Mix at this % of the label dose (25, 50, 75, 100…); ignored when "
                                                "mixing to target_ec"),
    ec_unit: EcUnit = Field("ms_cm", description="Unit of every EC input below. " + EC_UNIT_HELP),
    water_ec: float = Field(0, ge=0, le=MAX_EC_VALUE, allow_inf_nan=False, description="EC of the source water"),
    full_dose_ec: float | None = Field(None, ge=0, le=MAX_EC_VALUE, allow_inf_nan=False,
                                       description="EC the full (100 %) label dose adds on top of the water"),
    test_mix_measured_ec: float | None = Field(None, gt=0, le=MAX_EC_VALUE, allow_inf_nan=False,
                                               description="Instead of full_dose_ec: what one test mix read"),
    test_mix_strength_percent: float = Field(100, gt=0, le=400, allow_inf_nan=False,
                                             description="Strength the test mix was made at"),
    target_ec: float | None = Field(None, gt=0, le=MAX_EC_VALUE, allow_inf_nan=False,
                                    description="Mix to this EC (needs full_dose_ec or a test mix)"),
    crop: str | None = Field(None, max_length=60, description="Instead of target_ec: the crop, to aim for its stage "
                                                              "EC from OSU HLA-6722"),
    stage: Stage = Field("vegetative", description="Growth stage, with crop"),
) -> DoseResult:
    """How many ml, grams or teaspoons of each nutrient part (A+B, 3-part, powder salts, any brand) go into a
    hydroponic reservoir, from the label doses in ml/L, ml/gal, tsp/gal, g/L or g/gal, at any strength. Optionally
    mixes to a target EC or ppm: strength = (EC target − EC water) ÷ EC of the full dose, where the full-dose EC is
    measured once or calibrated from a test mix (EC full = (EC measured − EC water) ÷ test strength). Also gives the
    expected EC of the fresh mix and flags label doses that look like the wrong unit (per gallon typed as per litre)."""
    items, line_note = _products(products, nutrient_line)
    if not items:
        raise ToolError("Give products (name, dose, dose_unit from the label) or a nutrient_line.")
    litres = _litres(reservoir_volume, volume_unit)
    water = s.to_ec(water_ec, ec_unit)
    warnings: list[str] = []
    full = _ec_in(full_dose_ec, ec_unit)
    if full is None and test_mix_measured_ec is not None:
        full = s.calibrate_full_dose_ec(s.to_ec(test_mix_measured_ec, ec_unit), water, test_mix_strength_percent / 100)
        if full <= 0:
            raise ToolError("The test mix reads no higher than the water: the full-dose EC can't be worked out.")
    target = _ec_in(target_ec, ec_unit)
    if target is None and crop:
        target = s.stage_ec(_crop(crop), stage)
    strength, strength_from = strength_percent / 100, "your strength_percent"
    if target is not None:
        if full:
            strength = s.strength_for_ec(target, water, full)
            strength_from = f"mixing to {target:.2f} mS/cm"
            if target <= water:
                warnings.append("The water's own EC is already at or above the target: no nutrients would be added. "
                                "Use water with a lower EC (filtered or rain water) or a higher target.")
        else:
            warnings.append("To mix to a target EC, give full_dose_ec (what the full label dose adds to the water) or "
                            "one test mix (test_mix_measured_ec). Amounts below are at strength_percent.")
    if strength > 2:
        warnings.append(f"That is {strength * 100:.0f} % of the label dose: check the target and the full-dose EC.")
    amounts = _amounts(items, litres, strength, warnings)
    if line_note:
        warnings.insert(0, line_note)
    expected = s.mix_ec(water, full, strength) if full else None
    return DoseResult(
        water_volume=reservoir_volume, volume_unit=volume_unit, water_litres=_r(litres),
        strength_percent=_r(strength * 100, 1), strength_from=strength_from, products=amounts,
        full_dose_ec_ms_cm=_r(full, 3) if full else None,
        target_ec_ms_cm=_r(target, 3) if target is not None else None,
        expected_ec_ms_cm=_r(expected, 3) if expected is not None else None,
        expected_ec_in_your_unit=_r(s.from_ec(expected, ec_unit)) if expected is not None else None,
        ec_unit=ec_unit,
        order="Add each part to the water separately, stirring between parts, in the order the label gives; never "
              "mix concentrates together.",
        warnings=warnings,
        method="amount = label dose per litre × litres × strength (1 US gal = 3.785411784 L, 1 US tsp = 4.92892 ml). "
               "Expected EC = water EC + full-dose EC × strength. " + MEASURE,
        more=app_links("dose"),
    )


# ---------------------------------------------------------------- reservoir corrections

class ReservoirFix(BaseModel):
    action: Literal["on_target", "add_water", "add_nutrients", "top_up_plain_water", "top_up_with_nutrients",
                    "cannot_reach"]
    volume_unit: str
    add_water: float | None = Field(None, description="Plain water to add, in volume_unit")
    or_drain_and_refill: float | None = Field(None, description="Or drain this much and refill with plain water")
    strength_percent: float | None = Field(None, description="% of the label dose to add, for the water it is dosed "
                                                             "into (whole tank, or only the top-up water)")
    dosed_water: float | None = Field(None, description="The water that strength applies to, in volume_unit")
    products: list[ProductAmount]
    current_ec_ms_cm: float
    target_ec_ms_cm: float
    result_ec_ms_cm: float = Field(description="EC the tank should read after the fix")
    result_ec_in_your_unit: float
    ec_unit: str
    steps: list[str]
    warnings: list[str]
    method: str
    more: AppLinks


@server.tool(title="Fix a reservoir's EC: dilute, strengthen or top up", annotations=_ro("Fix a reservoir's EC: dilute, strengthen or top up"))
def correct_reservoir_ec(
    reservoir_volume: float = Field(gt=0, le=MAX_VOLUME, allow_inf_nan=False,
                                    description="The tank's volume when full (or now, if not topping up)"),
    current_ec: float = Field(ge=0, le=MAX_EC_VALUE, allow_inf_nan=False, description="What the reservoir reads now"),
    volume_unit: VolumeUnit = Field("l", description="l = litres, gal = US gallons"),
    current_volume: float | None = Field(None, gt=0, le=MAX_VOLUME, allow_inf_nan=False,
                                         description="Solution left in the tank, to top it up to reservoir_volume"),
    ec_unit: EcUnit = Field("ms_cm", description="Unit of every EC input. " + EC_UNIT_HELP),
    target_ec: float | None = Field(None, gt=0, le=MAX_EC_VALUE, allow_inf_nan=False),
    crop: str | None = Field(None, max_length=60, description="Instead of target_ec: the crop, for its stage EC"),
    stage: Stage = Field("vegetative", description="Growth stage, with crop"),
    water_ec: float = Field(0, ge=0, le=MAX_EC_VALUE, allow_inf_nan=False, description="EC of the source water"),
    full_dose_ec: float | None = Field(None, gt=0, le=MAX_EC_VALUE, allow_inf_nan=False,
                                       description="EC the full label dose adds to the water; needed to strengthen"),
    products: list[ProductIn] | None = Field(None, max_length=MAX_PRODUCTS,
                                             description="Optional label doses, to turn the strength into ml or g"),
    nutrient_line: LineId | None = None,
) -> ReservoirFix:
    """What to do when a hydroponic reservoir's EC (or ppm) is off target: how much plain water to add, or how much to
    drain and refill, when EC is too high; what share of the nutrient dose to add when it is too low; and how to top
    up a tank that has dropped so the full tank lands on target (dosing only the added water, or plain water when it
    is already strong). Mass balance on EC, C1·V1 + C2·V2 = C3·V3, the procedure in Oklahoma State University
    Extension HLA-6722 (dilute when high, add concentrate when low); within 0.05 mS/cm counts as on target."""
    target = _ec_in(target_ec, ec_unit)
    if target is None:
        if not crop:
            raise ToolError("Give target_ec, or a crop (and stage) to use its EC.")
        target = s.stage_ec(_crop(crop), stage)
    now = s.to_ec(current_ec, ec_unit)
    water = s.to_ec(water_ec, ec_unit)
    full = _ec_in(full_dose_ec, ec_unit)
    litres = _litres(reservoir_volume, volume_unit)
    items, line_note = _products(products, nutrient_line)
    warnings: list[str] = [line_note] if line_note else []
    u = volume_unit
    v = lambda x: _vol_out(x, u)  # noqa: E731
    fmt = lambda x: f"{s.from_ec(x, ec_unit):.{3 if ec_unit == 'ms_cm' else 0}f} {EC_LABEL[ec_unit]}"  # noqa: E731
    un = "L" if u == "l" else "gal"
    common = dict(volume_unit=u, current_ec_ms_cm=_r(now, 3), target_ec_ms_cm=_r(target, 3), ec_unit=ec_unit,
                  more=app_links("correct"),
                  method="Mass balance on EC (C1·V1 + C2·V2 = C3·V3), EC proportional to dissolved salts. " + MEASURE)

    def result(ec: float, **kw) -> ReservoirFix:
        return ReservoirFix(result_ec_ms_cm=_r(ec, 3), result_ec_in_your_unit=_r(s.from_ec(ec, ec_unit)),
                            warnings=warnings, **common, **kw)

    cur_l = litres if current_volume is None else _litres(current_volume, u)
    if cur_l > litres + 1e-9:
        raise ToolError("current_volume is more than reservoir_volume (the full tank).")
    if cur_l < litres - 1e-9:
        t = s.top_up(cur_l, litres, now, target, water, full or 0)
        if t.strength > 0:
            return result(t.result_ec, action="top_up_with_nutrients", strength_percent=_r(t.strength * 100, 1),
                          dosed_water=v(t.add_litres), products=_amounts(items, t.add_litres, t.strength, warnings),
                          steps=[f"Mix {v(t.add_litres)} {un} of water at {_r(t.strength * 100, 1):g} % of the label dose.",
                                 f"Add it to the tank: the full {v(litres)} {un} should read {fmt(t.result_ec)}."])
        if full is None and (target * litres - now * cur_l) / t.add_litres > water:
            warnings.append("Plain water leaves the tank below target: give full_dose_ec to know how much nutrient "
                            "to add to the top-up water.")
        return result(t.result_ec, action="top_up_plain_water", add_water=v(t.add_litres), products=[],
                      steps=[f"Top up with {v(t.add_litres)} {un} of plain water: the tank should read "
                             f"{fmt(t.result_ec)}."])
    c = s.correct_reservoir(litres, now, target, water, full or 0)
    if c is None and now > target:
        return result(now, action="cannot_reach", products=[],
                      steps=["The target is at or below the source water's own EC: diluting can't get there. Use "
                             "water with a lower EC (reverse osmosis, rain) or a higher target."])
    if c is None:
        raise ToolError("EC is below target: to say how much nutrient to add, give full_dose_ec (what the full label "
                        "dose adds to the water, measured once).")
    if c.kind == "on_target":
        return result(now, action="on_target", products=[],
                      steps=["Within 0.05 mS/cm of the target: nothing to do. Check pH."])
    if c.kind == "dilute":
        return result(target, action="add_water", add_water=v(c.add_litres), or_drain_and_refill=v(c.drain_litres),
                      products=[],
                      steps=[f"Add {v(c.add_litres)} {un} of plain water (the tank then holds "
                             f"{v(litres + c.add_litres)} {un}),",
                             f"or, if the tank is full, drain {v(c.drain_litres)} {un} and refill the same amount with "
                             f"plain water.", "Stir, wait a few minutes and measure again."])
    return result(target, action="add_nutrients", strength_percent=_r(c.strength * 100, 1), dosed_water=v(litres),
                  products=_amounts(items, litres, c.strength, warnings),
                  steps=[f"Add {_r(c.strength * 100, 1):g} % of the label dose for the whole {v(litres)} {un}, each part "
                         f"separately, stirring between them.", "Stir, wait a few minutes and measure again."])


# ---------------------------------------------------------------- VPD

class RhRange(BaseModel):
    low_percent: float
    high_percent: float


class DliOut(BaseModel):
    dli_mol_m2_day: float
    crop_target: str | None = None
    hours_for_minimum: float | None = Field(None, description="Hours a day at this PPFD that reach the crop's minimum")


class VpdResult(BaseModel):
    vpd_kpa: float = Field(description="Leaf VPD, kPa")
    air_vpd_kpa: float = Field(description="VPD with the leaf at air temperature, kPa")
    temp_unit: str
    air_temp: float
    leaf_temp: float
    dew_point: float | None
    stage: str
    band_kpa: tuple[float, float]
    verdict: str
    humidity_for_band: RhRange = Field(description="Relative humidity that puts this air and leaf in the stage's band")
    condensation: bool = Field(description="Leaf at or below the dew point: water condenses on it")
    light: DliOut | None = None
    method: str
    more: AppLinks


@server.tool(title="Leaf VPD from temperature and humidity, with the humidity to aim for", annotations=_ro("Leaf VPD from temperature and humidity, with the humidity to aim for"))
def calculate_leaf_vpd(
    air_temp: float = Field(ge=-100, le=200, allow_inf_nan=False),
    relative_humidity_percent: float = Field(ge=0, le=100, allow_inf_nan=False),
    temp_unit: Literal["c", "f"] = "c",
    leaf_offset: float | None = Field(None, ge=-50, le=50, allow_inf_nan=False,
                                      description="Leaf minus air temperature in degrees of temp_unit; default −2 °C "
                                                  "(−3.6 °F). Measure with an infrared thermometer"),
    leaf_temp: float | None = Field(None, ge=-100, le=200, allow_inf_nan=False,
                                    description="Measured leaf temperature, instead of leaf_offset"),
    stage: Stage = Field("vegetative", description="seedling (and cuttings), vegetative, flowering (flower & fruit)"),
    ppfd: float | None = Field(None, ge=0, le=5000, allow_inf_nan=False,
                               description="Optional light at the plants, µmol/m²/s, for the daily light integral"),
    light_hours: float | None = Field(None, gt=0, le=24, allow_inf_nan=False, description="Hours of light a day"),
    crop: str | None = Field(None, max_length=60, description="Optional crop, for its DLI target"),
) -> VpdResult:
    """Leaf vapour pressure deficit (VPD, kPa) for a grow room or greenhouse from air temperature, relative humidity
    and leaf temperature (default leaf 2 °C cooler than the air), against the stage band: seedlings and cuttings
    0.4–0.8, vegetative 0.8–1.2, flower and fruit 1.0–1.5 kPa. Gives the relative humidity range to aim for at this
    temperature, the dew point and a condensation warning. Saturation vapour pressure from FAO-56 Eq. 11
    (0.6108·exp(17.27·T/(T+237.3))); leaf VPD = e°(T leaf) − e°(T air)·RH/100. With PPFD and hours it also gives the
    daily light integral (DLI = PPFD × hours × 0.0036 mol/m²/day) against the crop's Cornell target."""
    f = temp_unit == "f"
    air_c = s.f_to_c(air_temp) if f else air_temp
    if leaf_temp is not None:
        leaf_c = s.f_to_c(leaf_temp) if f else leaf_temp
    else:
        offset = -2.0 if leaf_offset is None else (leaf_offset * 5 / 9 if f else leaf_offset)
        leaf_c = air_c + offset
    if not s.MIN_AIR_C <= air_c <= s.MAX_AIR_C:
        raise ToolError("Check the air temperature: VPD is given for air at 0–50 °C (32–122 °F). Is temp_unit right?")
    if abs(leaf_c - air_c) > s.MAX_LEAF_OFFSET_C:
        raise ToolError("Check the leaf temperature: it should be within 10 °C (18 °F) of the air.")
    vpd = s.leaf_vpd(air_c, leaf_c, relative_humidity_percent)
    band = s.VPD_BANDS[stage]
    place = s.place(vpd, band)
    dew = s.dew_point(air_c, relative_humidity_percent)
    wet = dew is not None and leaf_c <= dew
    name = s.STAGE_NAMES[stage]
    if wet:
        verdict = "Leaves are at or below the dew point: water condenses on them. Lower humidity or warm the room."
    else:
        verdict = {-1: f"{name}: too humid. Lower humidity or raise the temperature a little.",
                   0: f"{name}: in range.",
                   1: f"{name}: too dry. Raise humidity or lower the temperature a little."}[place]

    def rh(x: float) -> float:
        return _r(min(100.0, max(0.0, s.rh_for_vpd(air_c, leaf_c, x))), 1)

    out_t = (lambda c: _r(s.c_to_f(c), 1)) if f else (lambda c: _r(c, 1))
    light = None
    if ppfd is not None or light_hours is not None:
        if ppfd is None or light_hours is None:
            raise ToolError("For the daily light integral give both ppfd and light_hours.")
        value = s.dli(ppfd, light_hours)
        light = DliOut(dli_mol_m2_day=_r(value, 1))
        if crop:
            c = _crop(crop)
            t = s.DLI_TARGETS.get(c.id)
            if t is None:
                light.crop_target = f"Cornell's DLI table has no target for {c.name}."
            else:
                lo, best, is_range = t
                light.crop_target = (f"{c.name}: {lo}–{best} mol/m²/day" if is_range else
                                     f"{c.name}: at least {lo}, best over {best} mol/m²/day") + " (Cornell, Mattson)"
                h = s.hours_for(ppfd, lo)
                light.hours_for_minimum = _r(h, 1) if math.isfinite(h) else None
    return VpdResult(
        vpd_kpa=_r(vpd), air_vpd_kpa=_r(s.leaf_vpd(air_c, air_c, relative_humidity_percent)), temp_unit=temp_unit,
        air_temp=out_t(air_c), leaf_temp=out_t(leaf_c), dew_point=out_t(dew) if dew is not None else None,
        stage=name, band_kpa=band, verdict=verdict,
        humidity_for_band=RhRange(low_percent=rh(band[1]), high_percent=rh(band[0])),
        condensation=wet, light=light,
        method=("FAO-56 (Allen et al. 1998) Eq. 11 for saturation vapour pressure at leaf and air temperature; dew "
                "point from Eq. 14. Bands are starting points from greenhouse guidance (MSU Floriculture: above about "
                "1.5 kPa water loss is high). DLI: Purdue Extension HO-238-W."),
        more=app_links("vpd"),
    )


# ---------------------------------------------------------------- crop targets

class Week(BaseModel):
    week: int
    stage: str
    ec_ms_cm: float


class CropTargets(BaseModel):
    crop: str
    ec_low_ms_cm: float
    ec_high_ms_cm: float
    ppm_500_scale: tuple[float, float]
    ppm_700_scale: tuple[float, float]
    ph_low: float
    ph_high: float
    stage: str | None = None
    stage_ec_ms_cm: float | None = Field(None, description="EC the starter schedule aims for in the stage")
    vpd_band_kpa: tuple[float, float] | None = None
    dli_target: str | None = None
    starter_schedule: list[Week]
    source: str
    more: AppLinks | None = None


class CropTable(BaseModel):
    crops: list[CropTargets] = Field(description="One crop, or all 23 when no crop is given")
    source: str
    more: AppLinks


def _targets(c: s.Crop, stage: str | None, schedule: bool) -> CropTargets:
    t = s.DLI_TARGETS.get(c.id)
    dli = None if t is None else (f"{t[0]}–{t[1]} mol/m²/day" if t[2] else f"at least {t[0]}, best over {t[1]} "
                                                                            f"mol/m²/day") + " (Cornell, Mattson)"
    return CropTargets(
        crop=c.name, ec_low_ms_cm=c.ec_low, ec_high_ms_cm=c.ec_high,
        ppm_500_scale=(_r(c.ec_low * 500, 0), _r(c.ec_high * 500, 0)),
        ppm_700_scale=(_r(c.ec_low * 700, 0), _r(c.ec_high * 700, 0)),
        ph_low=c.ph_low, ph_high=c.ph_high,
        stage=s.STAGE_NAMES[stage] if stage else None,
        stage_ec_ms_cm=s.stage_ec(c, stage) if stage else None,
        vpd_band_kpa=s.VPD_BANDS[stage] if stage else None,
        dli_target=dli,
        starter_schedule=[Week(week=i + 1, stage=st, ec_ms_cm=ec) for i, (st, ec) in enumerate(s.starter_weeks(c))]
        if schedule else [],
        source=s.CROP_SOURCE,
    )


@server.tool(title="Hydroponic EC and pH targets by crop and stage", annotations=_ro("Hydroponic EC and pH targets by crop and stage"))
def get_crop_ec_ph_targets(
    crop: str | None = Field(None, max_length=60,
                             description="Crop name, e.g. lettuce, basil, tomato, strawberry, pepper, cucumber; "
                                         "empty lists all 23 crops"),
    stage: Stage | None = Field(None, description="seedling, vegetative or flowering, for the stage EC and VPD band"),
) -> CropTable:
    """Optimum EC (mS/cm, with ppm on the 500 and 700 scales) and pH range for 23 hydroponic crops (lettuce, basil,
    tomato, strawberry, peppers, cucumber, spinach, herbs, flowers) from Oklahoma State University Extension fact
    sheet HLA-6722 Table 2, with the EC to aim for in a growth stage and a week-by-week starter feeding schedule
    (seedlings at the low end, vegetative ramping up, flowering and fruiting toward the top), the stage's VPD band and
    the crop's daily light integral target where Cornell lists one."""
    if not crop:
        return CropTable(crops=[_targets(c, stage, False) for c in s.CROPS], source=s.CROP_SOURCE,
                         more=app_links("crop_targets"))
    return CropTable(crops=[_targets(_crop(crop), stage, True)], source=s.CROP_SOURCE, more=app_links("crop_targets"))


# Plain-text routes next to /mcp: the OpenAI domain check and a health check for the proxy and uptime monitors.
from starlette.requests import Request
from starlette.responses import PlainTextResponse


@server.custom_route("/.well-known/openai-apps-challenge", methods=["GET"])
async def openai_apps_challenge(request: Request) -> PlainTextResponse:
    token = os.environ.get("OPENAI_APPS_CHALLENGE", "").strip()
    return PlainTextResponse(token, status_code=200 if token else 404)


@server.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def build_app():
    """PUBLIC_HOST (e.g. mcp.zhukovskyi.space) is the Host the proxy passes; other hosts are refused (DNS rebinding
    protection). Without it only localhost works."""
    from mcp.server.transport_security import TransportSecuritySettings

    port = os.environ.get("PORT", "8000")
    hosts = ["127.0.0.1", f"127.0.0.1:{port}", "localhost", f"localhost:{port}"]
    origins = ["https://chatgpt.com", "https://chat.openai.com", "https://platform.openai.com", "https://claude.ai"]
    origins += [o.strip() for o in os.environ.get("EXTRA_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    public = os.environ.get("PUBLIC_HOST", "").strip()
    if public:
        hosts.append(public)
        origins.append(f"https://{public}")
    security = TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)
    app = server.streamable_http_app(stateless_http=True, json_response=True, transport_security=security,
                                     host=os.environ.get("HOST", "127.0.0.1"),
                                     streamable_http_path=os.environ.get("MCP_PATH", "/mcp"))
    return NoStreamOnGet(app)  # .app is the inner Starlette app; the multi-server host starts its lifespan


class NoStreamOnGet:
    """Stateless JSON server: GET on the MCP path answers 405 at once instead of holding an event stream open."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"].rstrip("/").endswith("/mcp"):
            await PlainTextResponse("MCP endpoint: send JSON-RPC with POST.", status_code=405,
                                    headers={"Allow": "POST"})(scope, receive, send)
            return
        await self.app(scope, receive, send)


def main():
    if "--stdio" in sys.argv:
        server.run("stdio")
    else:
        import uvicorn

        uvicorn.run(build_app(), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")),
                    proxy_headers=True, forwarded_allow_ips="127.0.0.1", access_log=True)
