"""Plan geographies: ISO 3166 alpha-3 country codes plus three aggregates.

Each source names places differently (World Bank ISO3, Eurostat ISO2 with EL/UK,
Comtrade numeric M49, IMF ISO3 with its own aggregates). The plan always uses
these codes; every source maps them deterministically, never via the model.
"""

AGGREGATES = {
    "WLD": "World",
    "EU27": "European Union (27)",
    "EA": "Euro area",
}

# ISO3 -> (ISO2, name). Covers the economies most data requests ask about.
COUNTRIES: dict[str, tuple[str, str]] = {
    "ARG": ("AR", "Argentina"),
    "AUS": ("AU", "Australia"),
    "AUT": ("AT", "Austria"),
    "BEL": ("BE", "Belgium"),
    "BGR": ("BG", "Bulgaria"),
    "BOL": ("BO", "Bolivia"),
    "BRA": ("BR", "Brazil"),
    "CAN": ("CA", "Canada"),
    "CHE": ("CH", "Switzerland"),
    "CHL": ("CL", "Chile"),
    "CHN": ("CN", "China"),
    "COL": ("CO", "Colombia"),
    "CRI": ("CR", "Costa Rica"),
    "CYP": ("CY", "Cyprus"),
    "CZE": ("CZ", "Czechia"),
    "DEU": ("DE", "Germany"),
    "DNK": ("DK", "Denmark"),
    "ECU": ("EC", "Ecuador"),
    "EGY": ("EG", "Egypt"),
    "ESP": ("ES", "Spain"),
    "EST": ("EE", "Estonia"),
    "FIN": ("FI", "Finland"),
    "FRA": ("FR", "France"),
    "GBR": ("GB", "United Kingdom"),
    "GRC": ("GR", "Greece"),
    "HRV": ("HR", "Croatia"),
    "HUN": ("HU", "Hungary"),
    "IDN": ("ID", "Indonesia"),
    "IND": ("IN", "India"),
    "IRL": ("IE", "Ireland"),
    "ISL": ("IS", "Iceland"),
    "ISR": ("IL", "Israel"),
    "ITA": ("IT", "Italy"),
    "JPN": ("JP", "Japan"),
    "KAZ": ("KZ", "Kazakhstan"),
    "KOR": ("KR", "South Korea"),
    "LTU": ("LT", "Lithuania"),
    "LUX": ("LU", "Luxembourg"),
    "LVA": ("LV", "Latvia"),
    "MAR": ("MA", "Morocco"),
    "MEX": ("MX", "Mexico"),
    "MLT": ("MT", "Malta"),
    "MYS": ("MY", "Malaysia"),
    "NGA": ("NG", "Nigeria"),
    "NLD": ("NL", "Netherlands"),
    "NOR": ("NO", "Norway"),
    "NZL": ("NZ", "New Zealand"),
    "PER": ("PE", "Peru"),
    "PHL": ("PH", "Philippines"),
    "POL": ("PL", "Poland"),
    "PRT": ("PT", "Portugal"),
    "PRY": ("PY", "Paraguay"),
    "ROU": ("RO", "Romania"),
    "RUS": ("RU", "Russia"),
    "SAU": ("SA", "Saudi Arabia"),
    "SGP": ("SG", "Singapore"),
    "SVK": ("SK", "Slovakia"),
    "SVN": ("SI", "Slovenia"),
    "SWE": ("SE", "Sweden"),
    "THA": ("TH", "Thailand"),
    "TUR": ("TR", "Turkey"),
    "UKR": ("UA", "Ukraine"),
    "URY": ("UY", "Uruguay"),
    "USA": ("US", "United States"),
    "VNM": ("VN", "Vietnam"),
    "ZAF": ("ZA", "South Africa"),
}


def is_known(code: str) -> bool:
    return code in AGGREGATES or code in COUNTRIES


def name(code: str) -> str:
    if code in AGGREGATES:
        return AGGREGATES[code]
    if code in COUNTRIES:
        return COUNTRIES[code][1]
    return code


def iso2(code: str) -> str | None:
    entry = COUNTRIES.get(code)
    return entry[0] if entry else None


def prompt_table() -> str:
    """Compact list for the parser prompt."""
    countries = ", ".join(f"{iso3}={label}" for iso3, (_, label) in COUNTRIES.items())
    aggregates = ", ".join(f"{code}={label}" for code, label in AGGREGATES.items())
    return f"Aggregates: {aggregates}. Countries: {countries}."
