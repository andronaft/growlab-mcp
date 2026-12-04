"""Hydroponics math: a Python port of the GrowLab app's calculator (lib/feature/calc.dart, models.dart, dli.dart,
nutrient_profiles.dart; Dart → Python).

All math runs in metric, as in the app: litres, °C, EC in mS/cm. Units convert only at the edges. The formulas and
their sources are the app's docs/SOURCES.md. Pure functions, no I/O.
"""
import math
import re
import unicodedata
from dataclasses import dataclass

# ---------------------------------------------------------------- units

LITRES_PER_GALLON = 3.785411784  # US gallon
ML_PER_TSP = 4.92892159375  # US teaspoon


def f_to_c(f: float) -> float:
    return (f - 32) * 5 / 9


def c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


# ---------------------------------------------------------------- vapour pressure (FAO-56)

def svp(t_c: float) -> float:
    """Saturation vapour pressure over water in kPa at t_c °C (FAO-56, Allen et al. 1998, Eq. 11)."""
    return 0.6108 * math.exp(17.27 * t_c / (t_c + 237.3))


def leaf_vpd(air_c: float, leaf_c: float, rh: float) -> float:
    """Leaf VPD in kPa: leaf air spaces saturated at leaf temperature, the air holds rh % of what it could."""
    return svp(leaf_c) - svp(air_c) * rh / 100


def rh_for_vpd(air_c: float, leaf_c: float, vpd: float) -> float:
    """Relative humidity (%) that gives vpd kPa at these temperatures; the inverse of leaf_vpd."""
    return (svp(leaf_c) - vpd) / svp(air_c) * 100


def dew_point(air_c: float, rh: float) -> float | None:
    """Dew point in °C: FAO-56 Eq. 14 (e°(T_dew) = e_a) with Eq. 11 solved for T. None for perfectly dry air."""
    ea = svp(air_c) * rh / 100
    if ea <= 0:
        return None
    x = math.log(ea / 0.6108)
    return 237.3 * x / (17.27 - x)


# Stage bands in kPa (the app's VpdStage): editable starting points from greenhouse guidance (docs/SOURCES.md).
VPD_BANDS = {"seedling": (0.4, 0.8), "vegetative": (0.8, 1.2), "flowering": (1.0, 1.5)}
STAGE_NAMES = {"seedling": "Seedlings & cuttings", "vegetative": "Vegetative", "flowering": "Flower & fruit"}

# The app's plausibility checks (lib/feature/widgets.dart, Checks): outside them it asks to check the input.
MIN_AIR_C, MAX_AIR_C = 0.0, 50.0
MAX_LEAF_OFFSET_C = 10.0


def place(value: float, band: tuple[float, float]) -> int:
    """-1 below the band, 0 inside, 1 above."""
    return -1 if value < band[0] else (1 if value > band[1] else 0)


# ---------------------------------------------------------------- light (DLI)

def dli(ppfd: float, hours: float) -> float:
    """Daily light integral, mol/m²/day: PPFD × hours × 0.0036 (Purdue Extension HO-238-W)."""
    return ppfd * hours * 0.0036


def hours_for(ppfd: float, target: float) -> float:
    return math.inf if ppfd <= 0 else target / (ppfd * 0.0036)


# Cornell University (Neil Mattson), greenhouse DLI table: (least, best, best is the top of a range).
DLI_TARGETS = {
    "lettuce": (12, 17, True),
    "basil": (12, 17, True),
    "parsley": (12, 17, True),
    "sage": (12, 17, True),
    "cucumber": (15, 30, False),
    "tomato": (20, 30, False),
    "pepper": (20, 30, False),
    "strawberry": (17, 20, False),
}

# ---------------------------------------------------------------- EC and ppm

# ppm per mS/cm. 500 and 700: Hanna Instruments (0.5 for NaCl-calibrated meters, 0.7 for "442" meters), as in the
# app's EcScale. 640: the site's converter adds it as plain arithmetic; no meter maker's manual confirms it.
EC_SCALES = {"ms_cm": 1.0, "us_cm": 1000.0, "ppm500": 500.0, "ppm640": 640.0, "ppm700": 700.0}
CALIBRATION_FLUID_MS = 1.413

# mS/cm a nutrient solution can plausibly read (Checks.minSolutionEc / maxSolutionEc).
MIN_SOLUTION_EC, MAX_SOLUTION_EC = 0.1, 6.0


def to_ec(value: float, unit: str) -> float:
    return value / EC_SCALES[unit]


def from_ec(ec: float, unit: str) -> float:
    return ec * EC_SCALES[unit]


# ---------------------------------------------------------------- doses

# One unit of each label dose, per litre of water; liquid → ml, else g.
DOSE_UNITS = {
    "ml_per_l": (True, 1.0),
    "ml_per_gal": (True, 1 / LITRES_PER_GALLON),
    "tsp_per_gal": (True, ML_PER_TSP / LITRES_PER_GALLON),
    "g_per_l": (False, 1.0),
    "g_per_gal": (False, 1 / LITRES_PER_GALLON),
}
PER_GALLON_TWIN = {"ml_per_l": "ml_per_gal", "g_per_l": "g_per_gal"}

# ml or g per litre above which a typed label dose is very likely in the wrong unit (the app's own rule of thumb).
MAX_PLAUSIBLE_DOSE_PER_LITRE = 10.0


def dose_looks_too_high(dose: float, unit: str) -> bool:
    return dose > 0 and dose * DOSE_UNITS[unit][1] > MAX_PLAUSIBLE_DOSE_PER_LITRE


def dose_amount(dose: float, unit: str, litres: float, strength: float = 1) -> float:
    """ml or g of a product for litres of water at strength (1 = the full label dose)."""
    return dose * DOSE_UNITS[unit][1] * litres * strength


def mix_ec(water_ec: float, full_dose_ec: float, strength: float) -> float:
    return water_ec + full_dose_ec * strength


def strength_for_ec(target_ec: float, water_ec: float, full_dose_ec: float) -> float:
    return 0.0 if full_dose_ec <= 0 else max(0.0, (target_ec - water_ec) / full_dose_ec)


def calibrate_full_dose_ec(measured_ec: float, water_ec: float, strength: float) -> float:
    return 0.0 if strength <= 0 else max(0.0, (measured_ec - water_ec) / strength)


# ---------------------------------------------------------------- reservoir corrections

EC_TOLERANCE = 0.05


@dataclass(frozen=True)
class Correction:
    kind: str  # on_target | dilute | strengthen
    add_litres: float = 0.0
    drain_litres: float = 0.0
    strength: float = 0.0


def correct_reservoir(litres: float, current_ec: float, target_ec: float, water_ec: float,
                      full_dose_ec: float) -> Correction | None:
    """Mass balance on EC (C1·V1 + C2·V2 = C3·V3). None when the target can't be reached that way."""
    if abs(current_ec - target_ec) < EC_TOLERANCE:
        return Correction("on_target")
    if current_ec > target_ec:
        if target_ec <= water_ec:
            return None
        return Correction("dilute",
                          add_litres=litres * (current_ec - target_ec) / (target_ec - water_ec),
                          drain_litres=litres * (current_ec - target_ec) / (current_ec - water_ec))
    if full_dose_ec <= 0:
        return None
    return Correction("strengthen", strength=(target_ec - current_ec) / full_dose_ec)


@dataclass(frozen=True)
class TopUp:
    add_litres: float
    strength: float
    result_ec: float


def top_up(current_litres: float, full_litres: float, current_ec: float, target_ec: float, water_ec: float,
           full_dose_ec: float) -> TopUp:
    add = max(0.0, full_litres - current_litres)
    if add == 0 or full_litres <= 0:
        return TopUp(0.0, 0.0, current_ec)
    needed_in_added = (target_ec * full_litres - current_ec * current_litres) / add
    if needed_in_added <= water_ec or full_dose_ec <= 0:
        return TopUp(add, 0.0, (current_ec * current_litres + water_ec * add) / full_litres)
    return TopUp(add, (needed_in_added - water_ec) / full_dose_ec, target_ec)


# ---------------------------------------------------------------- crops

CROP_SOURCE = ("Oklahoma State University Extension fact sheet HLA-6722, \"Electrical Conductivity and pH Guide for "
               "Hydroponics\" (Dunn & Singh, 2017), Table 2")


@dataclass(frozen=True)
class Crop:
    id: str
    name: str
    ec_low: float
    ec_high: float
    ph_low: float
    ph_high: float
    flowers: bool = False


# HLA-6722 Table 2, the 23 rows the app uses, exactly as printed (lib/feature/models.dart `crops`).
CROPS = [
    Crop("asparagus", "Asparagus", 1.4, 1.8, 6.0, 6.8),
    Crop("africanViolet", "African violet", 1.2, 1.5, 6.0, 7.0, True),
    Crop("basil", "Basil", 1.0, 1.6, 5.5, 6.0),
    Crop("bean", "Beans", 2.0, 4.0, 6.0, 6.0, True),
    Crop("broccoli", "Broccoli", 2.8, 3.5, 6.0, 6.8),
    Crop("cabbage", "Cabbage", 2.5, 3.0, 6.5, 7.0),
    Crop("carnation", "Carnation", 2.0, 3.5, 6.0, 6.0, True),
    Crop("celery", "Celery", 1.8, 2.4, 6.5, 6.5),
    Crop("courgette", "Zucchini", 1.8, 2.4, 6.0, 6.0, True),
    Crop("cucumber", "Cucumber", 1.7, 2.0, 5.0, 5.5, True),
    Crop("eggplant", "Eggplant", 2.5, 3.5, 6.0, 6.0, True),
    Crop("leek", "Leek", 1.4, 1.8, 6.5, 7.0),
    Crop("lettuce", "Lettuce", 1.2, 1.8, 6.0, 7.0),
    Crop("okra", "Okra", 2.0, 2.4, 6.5, 6.5, True),
    Crop("pakChoi", "Pak choi", 1.5, 2.0, 7.0, 7.0),
    Crop("parsley", "Parsley", 1.8, 2.2, 6.0, 6.5),
    Crop("pepper", "Peppers", 0.8, 1.8, 5.5, 6.0, True),
    Crop("rhubarb", "Rhubarb", 1.6, 2.0, 5.5, 6.0),
    Crop("rose", "Rose", 1.5, 2.5, 5.5, 6.0, True),
    Crop("sage", "Sage", 1.0, 1.6, 5.5, 6.5),
    Crop("spinach", "Spinach", 1.8, 2.3, 6.0, 7.0),
    Crop("strawberry", "Strawberry", 1.8, 2.2, 6.0, 6.0, True),
    Crop("tomato", "Tomato", 2.0, 4.0, 6.0, 6.5, True),
]
_ALIASES = {
    "zucchini": "courgette", "aubergine": "eggplant", "brinjal": "eggplant", "bokchoy": "pakChoi",
    "bokchoi": "pakChoi", "pakchoy": "pakChoi", "chili": "pepper", "chilli": "pepper", "capsicum": "pepper",
    "bellpepper": "pepper", "greenbean": "bean", "violet": "africanViolet", "saintpaulia": "africanViolet",
    "tomatoe": "tomato", "strawberrie": "strawberry",
}


def _key(text: str) -> str:
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z]", "", t)
    return t[:-1] if len(t) > 3 and t.endswith("s") and not t.endswith("ss") else t


_BY_KEY = {}
for _c in CROPS:
    _BY_KEY[_key(_c.id)] = _c
    _BY_KEY[_key(_c.name)] = _c
for _alias, _id in _ALIASES.items():
    _BY_KEY[_key(_alias)] = next(c for c in CROPS if c.id == _id)


def crop_by_name(text: str) -> Crop | None:
    return _BY_KEY.get(_key(text))


def _round1(v: float) -> float:
    """Dart's (v * 10).round() / 10: halves away from zero (Python's round() goes to even)."""
    return math.floor(v * 10 + 0.5) / 10 if v >= 0 else -math.floor(-v * 10 + 0.5) / 10


def starter_weeks(crop: Crop, seedling: int = 2, vegetative: int = 4, flowering: int = 8) -> list[tuple[str, float]]:
    """The app's starting schedule: seedlings at the low end, vegetative weeks ramping to the middle (to the top for
    leafy crops), flowering weeks ramping from the middle to the top. (stage, EC mS/cm) per week."""
    mid = (crop.ec_low + crop.ec_high) / 2

    def ramp(a: float, b: float, i: int, n: int) -> float:
        return b if n <= 1 else a + (b - a) * i / (n - 1)

    veg_top = mid if crop.flowers else crop.ec_high
    weeks = [("seedling", _round1(crop.ec_low)) for _ in range(seedling)]
    weeks += [("vegetative", _round1(ramp(crop.ec_low, veg_top, i, vegetative))) for i in range(vegetative)]
    if crop.flowers:
        weeks += [("flowering", _round1(ramp(mid, crop.ec_high, i, flowering))) for i in range(flowering)]
    return weeks


def stage_ec(crop: Crop, stage: str) -> float:
    """EC the starter schedule aims for in a stage (first week of that stage, or the last week)."""
    weeks = starter_weeks(crop)
    for s, ec in weeks:
        if s == stage:
            return ec
    return weeks[-1][1]


# ---------------------------------------------------------------- nutrient lines

@dataclass(frozen=True)
class NutrientLine:
    id: str
    line: str
    products: tuple[tuple[str, float, str], ...]  # (name, dose, dose unit)
    source: str
    checked: str


# The lines offered in the app's recipe editor, doses from the makers' own pages (checked 2026-11-28).
NUTRIENT_LINES = {
    "gh_flora_3part": NutrientLine(
        "gh_flora_3part", "Flora Series 3-part · grow (W3 Early Growth)",
        (("FloraMicro", 5.6, "ml_per_gal"), ("FloraGro", 5.2, "ml_per_gal"), ("FloraBloom", 3.8, "ml_per_gal")),
        "generalhydroponics.com/pages/flora-series-3-part-feed-program", "2026-11-28"),
    "masterblend_4_18_38": NutrientLine(
        "masterblend_4_18_38", "Masterblend 4-18-38 Tomato Formula",
        (("4-18-38", 2.4, "g_per_gal"), ("Magnesium Sulfate", 1.5, "g_per_gal"), ("Calcium Nitrate", 2.4, "g_per_gal")),
        "masterblend.com/4-18-38-tomato-formula", "2026-11-28"),
    "jacks_321": NutrientLine(
        "jacks_321", "Jack's 321",
        (("Part A (5-12-26)", 3.6, "g_per_gal"), ("Epsom Salts", 1.1, "g_per_gal"),
         ("Part B (Calcium Nitrate)", 2.4, "g_per_gal")),
        "jacksnutrients.com/post/how-do-i-mix-jack-s-321", "2026-11-28"),
    "foxfarm_grow_big_hydro": NutrientLine(
        "foxfarm_grow_big_hydro", "Grow Big Hydroponic",
        (("Grow Big Hydroponic", 10.0, "ml_per_gal"),),
        "foxfarm.com/product/grow-big-hydro-liquid-fertilizer", "2026-11-28"),
}
