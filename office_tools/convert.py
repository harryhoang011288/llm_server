"""Unit and currency conversion tools for llm_server (plugin file: copy it into the tools folder).

convert_units     length, weight, area, volume, temperature, speed, energy, data size... (pint)
convert_currency  money between currencies, from a free daily rates feed (needs web access)

Needs: pip install pint (the installers add it). Rates are cached in memory for 6 hours.
"""
import re
import threading
import time

# Rates feeds, tried in order. Both are free and need no key; the first asks for the
# attribution line below to be shown with its rates.
RATE_FEEDS = [
    "https://open.er-api.com/v6/latest/{base}",
    "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/{base_lower}.json",
]
CACHE_SECONDS = 6 * 3600

_ureg = None
_ureg_lock = threading.Lock()

# Words people (and small models) use that pint doesn't know, or knows differently.
_UNIT_ALIASES = {
    "mét": "meter", "lít": "liter", "giờ": "hour", "phút": "minute", "giây": "second",
    "celsius": "degC", "°c": "degC", "c": "degC", "degrees celsius": "degC", "deg c": "degC",
    "fahrenheit": "degF", "°f": "degF", "f": "degF", "degrees fahrenheit": "degF", "deg f": "degF",
    "kelvin": "kelvin", "k": "kelvin",
    "kph": "km/h", "kmh": "km/h", "km/hr": "km/h", "kilometers per hour": "km/h", "kilometres per hour": "km/h",
    "mph": "mile/hour", "miles per hour": "mile/hour", "knots": "knot", "kt": "knot",
    "m/s": "m/s", "meters per second": "m/s",
    "sq m": "m**2", "sqm": "m**2", "m2": "m**2", "m²": "m**2", "square meters": "m**2", "square metres": "m**2",
    "sq ft": "ft**2", "sqft": "ft**2", "ft2": "ft**2", "ft²": "ft**2", "square feet": "ft**2",
    "sq km": "km**2", "km2": "km**2", "km²": "km**2", "square kilometers": "km**2",
    "sq mi": "mile**2", "square miles": "mile**2", "ha": "hectare", "hectares": "hectare",
    "m3": "m**3", "m³": "m**3", "cubic meters": "m**3", "cc": "cm**3", "cm3": "cm**3",
    "l": "liter", "litre": "liter", "litres": "liter", "ml": "milliliter",
    "gal": "gallon", "us gallon": "gallon", "uk gallon": "imperial_gallon", "imperial gallon": "imperial_gallon",
    "fl oz": "fluid_ounce", "floz": "fluid_ounce", "cups": "cup", "tbsp": "tablespoon", "tsp": "teaspoon",
    "lb": "pound", "lbs": "pound", "oz": "ounce", "st": "stone", "t": "metric_ton", "tonne": "metric_ton",
    "tonnes": "metric_ton", "ton": "metric_ton", "short ton": "short_ton", "long ton": "long_ton",
    "in": "inch", '"': "inch", "ft": "foot", "'": "foot", "yd": "yard", "mi": "mile", "nmi": "nautical_mile",
    "kwh": "kilowatt_hour", "wh": "watt_hour", "kcal": "kilocalorie", "cal": "calorie", "btu": "BTU",
    "hp": "horsepower", "ps": "metric_horsepower",
    "kb": "kilobyte", "mb": "megabyte", "gb": "gigabyte", "tb": "terabyte", "pb": "petabyte",
    "kib": "kibibyte", "mib": "mebibyte", "gib": "gibibyte", "tib": "tebibyte",
    "kbps": "kilobit/second", "mbps": "megabit/second", "gbps": "gigabit/second",
    "psi": "psi", "bar": "bar", "atm": "atmosphere", "kpa": "kilopascal", "mmhg": "mmHg",
    "l/100km": "liter/hectokilometer", "l/100 km": "liter/hectokilometer", "mpg": "mile/gallon", "km/l": "km/liter",
}

# A small b is bits and a capital B bytes, so these are looked up before the case is dropped.
# All-lowercase "mb" and "gb" still mean bytes: people rarely type them for bits.
_BIT_UNITS = {
    "Kb": "kilobit", "Mb": "megabit", "Gb": "gigabit", "Tb": "terabit",
    "Kb/s": "kilobit/second", "kb/s": "kilobit/second", "Mb/s": "megabit/second", "Gb/s": "gigabit/second",
    "KB/s": "kilobyte/second", "KBps": "kilobyte/second", "kBps": "kilobyte/second",
    "MBps": "megabyte/second", "GBps": "gigabyte/second", "TBps": "terabyte/second",
}


# pint works out every power in a unit's text, however big, and the whole server stands still until it is done.
# So only the powers that units have get there: a small one for a name, and one for a group such as (m/s)^2.
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_NAME = r"(?!(?:square|sq|squared|cubic|cubed)\b)[^\W\d]\w*"
_WORDS = re.compile(rf"\b(?:(square|sq)|cubic)\s+({_NAME})|({_NAME})\s+(?:(squared)|cubed)\b", re.I)
_POWER = r"\s*\*\*\s*(?:[+-]?\d(?:\.\d{1,2})?|\(\s*[+-]?\d(?:\s*/\s*\d)?\s*\))(?![\w.])"
_LEFT_OVER = re.compile(r"\s(?:squared|cubed)|(?:square|cubic|sq)\s", re.I)   # words that pint would read as powers


def _plain_powers(raw: str) -> str:
    """The unit with its powers written as **, or an error if one of them isn't a unit's."""
    text = re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+", lambda m: "**" + m[0].translate(_SUPERSCRIPT), raw[:101].replace(",", ""))
    text = re.sub("[·⋅]", "*", text).replace("^", "**")
    text = _WORDS.sub(lambda m: f"{m[2] or m[3]}**{2 if m[1] or m[4] else 3}", text)
    rest = re.sub(rf"\){_POWER}", ")", re.sub(_NAME + _POWER, "u", text), count=1)
    if len(raw) > 100 or "**" in rest or _LEFT_OVER.search(text):
        raise ValueError(f"unclear unit {raw[:100]!r}: write it like m/s^2 or kg*m^2")
    return text


def _registry():
    global _ureg
    with _ureg_lock:
        if _ureg is None:
            try:
                import pint
            except ImportError:
                raise RuntimeError("unit conversion needs the pint package: pip install pint")
            _ureg = pint.UnitRegistry(autoconvert_offset_to_baseunit=True)
        return _ureg


def _unit(text: str):
    ureg = _registry()
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("a unit is missing")
    key = raw.lower().replace("degrees ", "degrees ").strip()
    name = _BIT_UNITS.get(raw) or _UNIT_ALIASES.get(key) or _plain_powers(raw)
    try:
        return ureg.parse_units(name)
    except Exception:
        try:
            return ureg.parse_units(name.lower())
        except Exception:
            raise ValueError(f"unknown unit {raw!r}")


def _fmt(x: float) -> str:
    if x == int(x) and abs(x) < 1e15:
        return f"{int(x):,}"
    a = abs(x)
    if a >= 1e15 or a < 1e-6:
        return f"{x:.6g}"
    if a >= 1e6:
        return f"{x:,.2f}"
    if a >= 1:
        return f"{x:,.7g}"
    return f"{x:.6g}"


def convert_units(args, ctx):
    value = args.get("value")
    try:
        value = float(str(value).replace(",", "")) if value is not None else 1.0
    except ValueError:
        raise ValueError(f"value must be a number, not {value!r}")
    src, dst = _unit(args.get("from_unit")), _unit(args.get("to_unit"))
    ureg = _registry()
    try:
        q = ureg.Quantity(value, src)
        # Fuel use is the one common pair that is inverse (L/100 km <-> mpg).
        try:
            out = q.to(dst)
        except Exception:
            if (1 / q).dimensionality == ureg.Quantity(1, dst).dimensionality and value != 0:
                out = (1 / q).to(dst)
            else:
                raise
    except Exception:
        raise ValueError(f"can't convert {args.get('from_unit')} to {args.get('to_unit')}: "
                         "they measure different things")
    magnitude = out.magnitude
    # Subtracting temperature offsets can leave a floating-point residue at zero.
    # Check the input against the zero point so genuine tiny measurements survive.
    if magnitude and abs(magnitude) < 1e-10 and src != dst:
        temperatures = (ureg.degC, ureg.degF, ureg.kelvin)
        if src in temperatures and dst in temperatures and value == round(ureg.Quantity(0, dst).to(src).magnitude, 10):
            magnitude = 0
    return f"{_fmt(value)} {args.get('from_unit')} = {_fmt(magnitude)} {args.get('to_unit')}"


# ---------------------------------------------------------------- currency

_rates = {}          # base -> (fetched_at, {code: rate}, date_text, attribution)
_rates_lock = threading.Lock()
_CODE = re.compile(r"[A-Za-z]{3}")
_NAMES = {
    "dollar": "USD", "us dollar": "USD", "dollars": "USD", "$": "USD", "usd": "USD",
    "euro": "EUR", "euros": "EUR", "€": "EUR", "pound": "GBP", "pounds": "GBP", "£": "GBP", "sterling": "GBP",
    "yen": "JPY", "¥": "JPY", "yuan": "CNY", "rmb": "CNY", "renminbi": "CNY", "won": "KRW", "₩": "KRW",
    "dong": "VND", "vnd": "VND", "₫": "VND", "đồng": "VND", "baht": "THB", "rupee": "INR", "rupees": "INR",
    "₹": "INR", "ringgit": "MYR", "peso": "PHP", "rupiah": "IDR", "singapore dollar": "SGD",
    "australian dollar": "AUD", "canadian dollar": "CAD", "swiss franc": "CHF", "franc": "CHF",
    "hong kong dollar": "HKD", "taiwan dollar": "TWD", "new taiwan dollar": "TWD",
}


def _code(text: str) -> str:
    t = str(text or "").strip()
    c = _NAMES.get(t.lower())
    if c:
        return c
    if _CODE.fullmatch(t):
        return t.upper()
    raise ValueError(f"use a 3-letter currency code such as USD, EUR or VND, not {t!r}")


def _parse_feed(data: dict, base: str):
    """(rates, date text, attribution) from either feed's JSON."""
    if isinstance(data.get("rates"), dict):  # open.er-api.com
        if data.get("result") not in (None, "success"):
            raise ValueError(f"rates feed said: {data.get('error-type') or data.get('result')}")
        rates = {k.upper(): float(v) for k, v in data["rates"].items() if isinstance(v, (int, float))}
        date = data.get("time_last_update_utc") or ""
        return rates, date, "Rates by Exchange Rate API (https://www.exchangerate-api.com)"
    inner = data.get(base.lower())
    if isinstance(inner, dict):  # fawazahmed0 currency-api
        rates = {k.upper(): float(v) for k, v in inner.items() if isinstance(v, (int, float))}
        return rates, str(data.get("date") or ""), "Rates from the free currency-api (fawazahmed0)"
    raise ValueError("the rates feed sent something unexpected")


def _get_rates(ctx, base: str):
    now = time.time()
    with _rates_lock:
        hit = _rates.get(base)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1], hit[2], hit[3]
    errors = []
    for url in RATE_FEEDS:
        try:
            r = ctx.fetch(url.format(base=base, base_lower=base.lower()), timeout=10, max_bytes=1_000_000)
            if r.status_code != 200:
                raise ValueError(f"HTTP {r.status_code}")
            rates, date, attribution = _parse_feed(r.json(), base)
            if not rates:
                raise ValueError("no rates")
            rates[base] = 1.0
            with _rates_lock:
                _rates[base] = (now, rates, date, attribution)
            return rates, date, attribution
        except Exception as e:  # try the next feed
            errors.append(f"{url.split('/')[2]}: {e}")
    if hit:  # stale is better than nothing; say how old
        age = int((now - hit[0]) / 3600)
        return hit[1], f"{hit[2]} (cached {age} h ago; the feed can't be reached now)", hit[3]
    raise RuntimeError("today's exchange rates can't be fetched right now (" + "; ".join(errors)[:200] + "). "
                       "Tell the user you couldn't get today's rate. Don't give a rate or a converted amount "
                       "from memory: old rates can be far off")


def convert_currency(args, ctx):
    amount = args.get("amount", 1)
    try:
        amount = float(str(amount).replace(",", "").replace("_", ""))
    except ValueError:
        raise ValueError(f"amount must be a number, not {amount!r}")
    src, dst = _code(args.get("from_currency")), _code(args.get("to_currency"))
    rates, date, attribution = _get_rates(ctx, src)
    if dst not in rates:
        raise ValueError(f"no rate for {dst}; check the currency code")
    rate = rates[dst]
    out = amount * rate
    digits = 0 if dst in ("VND", "JPY", "KRW", "IDR") else 2
    return (f"{amount:,.{0 if amount == int(amount) else 2}f} {src} = {out:,.{digits}f} {dst} "
            f"(1 {src} = {_fmt(rate)} {dst}; rate date: {date or 'today'}). {attribution}. "
            "Mid-market rate: banks and card providers add their own margin.")


TOOLS = [
    dict(name="convert_units",
         description="Convert a measurement from one unit to another: length, weight, area, volume, "
                     "temperature, speed, energy, pressure, fuel use, data size. Use it instead of converting "
                     "in your head. Not for money: use convert_currency.",
         parameters={"type": "object", "properties": {
             "value": {"type": "number", "description": "The number to convert, e.g. 12.5"},
             "from_unit": {"type": "string", "description": "Unit of the value, e.g. km, lb, °F, sq ft, L/100km"},
             "to_unit": {"type": "string", "description": "Unit wanted, e.g. mile, kg, °C, m2, mpg"}},
             "required": ["value", "from_unit", "to_unit"]},
         run=convert_units, timeout=10, max_output=500),
    dict(name="convert_currency",
         description="Convert money between currencies at today's exchange rate. Use it whenever the user "
                     "asks what an amount is worth in another currency.",
         parameters={"type": "object", "properties": {
             "amount": {"type": "number", "description": "The amount, e.g. 250"},
             "from_currency": {"type": "string", "description": "3-letter code, e.g. USD, EUR, VND"},
             "to_currency": {"type": "string", "description": "3-letter code, e.g. VND, JPY, GBP"}},
             "required": ["amount", "from_currency", "to_currency"]},
         run=convert_currency, timeout=25, max_output=600, requires="web"),
]
