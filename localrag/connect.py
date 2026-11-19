"""Connect: questions that link two measures, often from different fields, such as "How do Gulf of Maine bottom
temperatures relate to Maine lobster landings?" or "Is the NAO linked to Gulf of Maine heatwaves?".

It works on a database of time series laid out as a `series` table (one row per series: series_id, variable, unit,
place, sector or species, dataset) and an `observations` table (series_id, year or period, value), like the Maine
Ocean Accounts database:

1. The question is split into the two things it links ("Gulf of Maine bottom temperatures" and "Maine lobster
   landings"), by a sentence pattern or, failing that, by the model.
2. Each is looked up in the series catalog by keyword (BM25 over each series' variable, sector or species, unit,
   place and dataset title, with a few synonyms such as temperature / temp / SST), preferring whole-state or
   whole-region series with long records. The runners-up are offered in the app, to switch to.
3. Both series become one value per year (the mean of monthly or daily values, or their total for amounts such as
   rainfall), are lined up on the years they share, and compared: the correlation of the yearly values, of their
   year-to-year changes (which takes out a shared long-term trend), and with one series shifted by up to ten years
   (a delayed response). This arithmetic is done here, not by the model, so the figures can be trusted.
4. The model explains the figures for a scientist, with the dataset documents as numbered sources and the known
   cautions (the database's landmines: breaks, suppression, definitions) of both series.
"""
import json
import math
import re
from collections import Counter

from . import sql as sqlmode

# Words that ask how two things go together. "Auto" tries Connect for these when a series database is there.
CUES = re.compile(r"\b(relat(e|es|ed|ing|ion|ions|ionship|ionships)|correlat\w*|connect(s|ed|ion|ions)?|link(s|ed)?|"
                  r"associat\w*|affect(s|ed|ing)?|impact(s|ed|ing)?|influenc\w*|driv(e|es|en|ing|er|ers)|drove|"
                  r"respond(s|ed|ing)?|response|track(s|ed)?|co-?var\w*|coincid\w*|move(s|d)? together|in step|vs\.?|"
                  r"versus|lag(s|ged)?)\b", re.I)

_END = r"\s*(?:,.*)?[?.!]*\s*$"
PATTERNS = [
    re.compile(r"\bbetween\s+(?P<a>.+?)\s+and\s+(?P<b>.+?)(?=\s+(?:in|for|over|since|from|during|across)\s+(?:the\s+)?"
               r"(?:\d{4}|last|past|years?|decades?)\b|" + _END + ")", re.I),
    re.compile(r"\b(?:effects?|impacts?|influence|role|consequences?) of\s+(?P<a>.+?)\s+on\s+(?P<b>.+?)" + _END, re.I),
    re.compile(r"^(?:how|in what way|to what extent|why)?\s*(?:do|does|did|is|are|was|were|has|have|had|can|could|"
               r"might|would)\s+(?P<a>.+?)\s+(?:relate|related|linked|connected|correlated?|associated|tied|track|"
               r"tracks|tracked|follow|follows|followed|affect|affects|affected|influence|influences|influenced|drive|"
               r"drives|drove|driven|respond|responds|responded|lag|lags|lagged|move|moves|moved|change|changes|"
               r"changed)(?:\s+(?:along\s+)?(?:with|to|by|for|behind))?\s+(?P<b>.+?)" + _END, re.I),
    re.compile(r"^(?:how\s+(?:does|do|did)\s+)?(?P<a>.+?)\s+(?:vs\.?|versus|against|compared (?:with|to))\s+"
               r"(?P<b>.+?)" + _END, re.I),
]
SPLIT_SCHEMA = {"type": "object", "properties": {"first": {"type": "string"}, "second": {"type": "string"}},
                "required": ["first", "second"]}
SPLIT_SYSTEM = """The user asks how two measured things relate. Reply with the two things as short noun phrases that a \
search of a time-series database would find, each with its place if the question gives one. \
Example: {"first": "Gulf of Maine bottom temperature", "second": "Maine lobster landings"}"""

CONNECT_SYSTEM = """You are the Blue Economy Assistant, a research assistant for Bigelow Laboratory for Ocean Sciences. \
You explain how two measured series move together, for a scientist, using only the figures given (computed from the \
database, so they are correct) and the numbered sources. Write in a clear, professional tone.
- First say what the figures show: the years in common, how closely the yearly values move together, whether the \
year-to-year changes do too, and any delay. Copy the numbers exactly.
- Say plainly that moving together does not show that one causes the other. Name what else could explain it (a \
shared trend, a third driver such as prices or effort, a change in how the data were collected), using the sources \
where they help, and the cautions listed.
- Cite a source in square brackets, like [1], after a sentence that uses it. Do not cite the figures.
- Write figures as plain text, like r = +0.75, never with $ signs or LaTeX.
- Four to seven sentences. No headings."""

STOP = set("""a an the of in on at to for from by with and or but as is are was were be been being do does did has have
had how what which who whom whose why when where whether this that these those it its their there here than then over
under between into across about during since per each any all some more most less least much many very can could may
might would should will shall s t vs versus relate related relates relationship relationships link linked links
connect connected connection correlate correlated correlation associated association affect affects affected effect
effects impact impacts influence influences drive drives driven track tracks tracked follow follows followed respond
responds response change changes changed move moves together trend trends level levels over time year years annual
yearly data series number amount total""".split())

SYNONYMS = {
    "temperature": ["temp", "sst", "degc"], "temp": ["temperature", "degc"], "warm": ["temperature", "temp"],
    "warming": ["temperature", "temp"], "heat": ["temperature", "heatwave"], "sst": ["temperature", "surface", "oisst"],
    "bottom": ["floor"], "surface": ["sst", "oisst"], "heatwave": ["heat", "wave"],
    "job": ["employment", "emplvl", "emp"], "employment": ["job", "emplvl", "emp"], "worker": ["employment", "job"],
    "wage": ["pay", "ap", "compensation"], "pay": ["wage"], "income": ["wage", "pay"],
    "value": ["usd", "dollar", "revenue"], "revenue": ["value", "usd", "dollar"], "dollar": ["usd", "value"],
    "earning": ["value", "usd", "revenue"], "worth": ["value", "usd"],
    "landing": ["pound", "lb", "weight"], "catch": ["landing", "pound", "lb", "weight"], "harvest": ["landing", "pound"],
    "license": ["licence"], "licence": ["license"], "permit": ["license", "licence"],
    "tourism": ["recreation", "accommodation"], "tourist": ["tourism", "recreation"], "visitor": ["tourism"],
    "beach": ["enterococcus", "bav"], "closure": ["exceed", "bav"], "bacteria": ["enterococcus"],
    "storm": ["hurricane", "tropical", "episode"], "hurricane": ["storm", "tropical"],
    "rain": ["prcp", "precipitation"], "rainfall": ["prcp", "precipitation"], "precipitation": ["prcp"],
    "wind": ["wspd"], "gust": ["gst"], "sea": ["msl"], "tide": ["msl"],
    "acidity": ["ph"], "acidification": ["ph", "pco2"], "carbon": ["pco2"], "salinity": ["salinity"],
    "gdp": ["output", "va"], "output": ["gdp"], "economy": ["gdp"], "population": ["pop"],
    "biomass": ["index", "kg"], "abundance": ["biomass"], "stock": ["abundance", "biomass"],
    "nao": ["oscillation"], "amo": ["oscillation", "multidecadal"],
}
# How much a series' place counts when the question names no smaller place: whole state or region first.
GEO = {"state": 1.0, "epu": 0.95, "shelf": 0.9, "basin": 0.9, "region": 0.85, "regional_group": 0.8, "nation": 0.7,
       "survey_area": 0.75, "stock": 0.7, "station": 0.7, "mooring": 0.7, "lobster_zone": 0.6, "us_coastal_states": 0.5,
       "county_group": 0.5, "county": 0.45, "port_pool": 0.4, "port": 0.3, "town": 0.3, "place": 0.3,
       "county_subdivision": 0.3, "beach": 0.3, "beach_site": 0.2, "county_unknown": 0.2}
AMOUNT = re.compile(r"^(mm|in\b|inch|lb|usd|\$|storms?|events?|episodes?|distinct episodes|event rows|samples|n days|"
                    r"days)\b", re.I)
META_VARIABLE = re.compile(r"(^|_)(n_obs|nvalid|n_sites|n_samples)$|^(trend_ci_|linear_trend)", re.I)
MIN_YEARS, MAX_LAG = 8, 10

_catalogs = {}


def wants(question):
    """A question that asks how two things go together."""
    return bool(CUES.search(question))


PHRASES = [(re.compile(r"\bsea[ -]?surface[ -]?temp(erature)?s?\b", re.I), " sst sea surface temperature "),
           (re.compile(r"\bsurface[ -]?temp(erature)?s?\b", re.I), " sst surface temperature "),
           (re.compile(r"\bheat[ -]?waves?\b", re.I), " heatwave "),
           (re.compile(r"\bsea[ -]?level\b", re.I), " msl sea level ")]
# qualifiers that rule each other out: a question about the surface is not about the bottom
CONTRASTS = [({"surface", "sst"}, {"bottom", "floor", "btm"}), ({"air"}, {"water", "sea", "sst"}),
             ({"pound", "lb", "weight"}, {"usd", "dollar"}), ({"value", "usd", "dollar"}, {"pound", "lb"})]
ABBREV = {"sst": "sea surface temperature", "msl": "mean sea level", "prcp": "precipitation", "emplvl": "employment",
          "nao": "NAO index", "amo": "AMO index", "wspd": "wind speed", "gst": "wind gust", "tmax": "maximum temperature",
          "tmin": "minimum temperature", "tavg": "mean temperature", "btm": "bottom", "sfc": "surface"}
# place words that do not single out a place
PLACE_GENERIC = set("county zone state town port statewide total row other not specified all area region box cell "
                    "centre center selection oame edab epu ecological production unit".split())


def words(text):
    """Lower-case word stems: 'Temperatures' and 'temperature' match, 'bottom_temp_annual' is three words."""
    out = []
    for w in re.findall(r"[a-z0-9]+", str(text or "").lower()):
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def split(question):
    """The two things a question links, by sentence pattern, or None."""
    q = " ".join(question.split())
    for p in PATTERNS:
        m = p.search(q)
        if m:
            a, b = (re.sub(r"^(the|a|an)\s+", "", m.group(x).strip(" ,;:'\""), flags=re.I) for x in ("a", "b"))
            if [w for w in words(a) if w not in STOP] and [w for w in words(b) if w not in STOP]:
                return [a, b]
    return None


def split_with_model(workspace, question, chat):
    messages = [{"role": "system", "content": SPLIT_SYSTEM}, {"role": "user", "content": question}]
    try:
        reply = "".join(workspace.models().chat(chat, messages, temperature=0, max_tokens=80, json_schema=SPLIT_SCHEMA))
        data = json.loads(reply)
        pair = [str(data.get("first") or "").strip(), str(data.get("second") or "").strip()]
    except (ValueError, AttributeError):
        return None
    return pair if all(pair) and pair[0].lower() != pair[1].lower() else None


def find_tables(tables):
    """The series and observations tables of one database (and its datasets and landmines tables, if there), or
    None when no collection holds such a database."""
    by_file = {}
    for t in tables:
        by_file.setdefault(t["path"], {})[t["name"].rpartition(".")[2].lower()] = t
    cols = lambda t: {c["name"].lower() for c in t["info"]["columns"]}  # noqa: E731
    for named in by_file.values():
        s, o = named.get("series"), named.get("observations")
        if s and o and {"series_id", "variable"} <= cols(s) and {"series_id", "value"} <= cols(o) \
                and cols(o) & {"year", "period"}:
            found = {k: named[k] for k in ("series", "observations", "datasets", "landmines") if k in named}
            found["columns"] = {k: cols(t) for k, t in found.items()}
            return found
    return None


def catalog(tables):
    """The series catalog of a database, built once per file version."""
    key = (tables["series"]["path"], tables["series"].get("sha256"))
    if key not in _catalogs:
        _catalogs.clear()
        _catalogs[key] = Catalog(tables)
    return _catalogs[key]


class Catalog:
    """Every usable series of a database, searchable by keyword."""

    def __init__(self, tables):
        self.tables = tables
        has = tables["columns"]
        col = lambda t, c: c if c in has[t] else "NULL"  # noqa: E731
        series, obs = sqlmode.qualified(tables["series"]["name"]), sqlmode.qualified(tables["observations"]["name"])
        year = "year" if "year" in has["observations"] else "try_cast(left(period, 4) AS INTEGER)"
        self.year_sql = year
        pool = [tables[k] for k in ("series", "observations", "datasets", "landmines") if k in tables]
        con = sqlmode.open_tables(pool)
        try:
            ds = {}
            if "datasets" in tables and "dataset_id" in has["datasets"]:
                d = sqlmode.qualified(tables["datasets"]["name"])
                ds = {r[0]: (r[1], r[2]) for r in con.execute(
                    f"SELECT dataset_id, {col('datasets', 'title')}, {col('datasets', 'domain')} FROM {d}").fetchall()}
            cover = {r[0]: r[1:] for r in con.execute(
                f"SELECT series_id, count(DISTINCT {year}), min({year}), max({year}) FROM {obs} "
                f"WHERE value IS NOT NULL GROUP BY 1").fetchall()}
            fields = ["series_id", "variable", "unit", "frequency", "geo_level", "geo_name", "sector_or_species",
                      "dataset_id", "landmine_ids"]
            rows = con.execute(f"SELECT {', '.join(col('series', f) for f in fields)} FROM {series}").fetchall()
            self.landmines = {}
            if "landmines" in tables and "landmine_id" in has["landmines"]:
                lm = sqlmode.qualified(tables["landmines"]["name"])
                want = ["landmine_id", "type", "severity", "what_happens", "how_to_handle", "break_first_year",
                        "break_last_year"]
                self.landmines = {r[0]: dict(zip(want, r)) for r in con.execute(
                    f"SELECT {', '.join(col('landmines', f) for f in want)} FROM {lm}").fetchall()}
        finally:
            con.close()
        self.rows, self.by_id = [], {}
        for r in rows:
            row = dict(zip(fields, r))
            n, first, last = cover.get(row["series_id"], (0, None, None))
            title, domain = ds.get(row["dataset_id"], (None, None))
            freq = str(row["frequency"] or "annual").lower()
            row.update(years=n, first=first, last=last, dataset_title=title, domain=domain,
                       monthly=freq.startswith("monthly"), daily=freq.startswith("daily"),
                       usable=bool(n >= MIN_YEARS and re.match(r"(annual|monthly|daily)", freq)
                                   and not str(row["unit"] or "").lower().startswith("category")
                                   and not META_VARIABLE.search(str(row["variable"] or ""))))
            row["label"] = label(row)
            self.by_id[row["series_id"]] = len(self.rows)
            self.rows.append(row)
        # the search index: variable and sector count twice, then unit, place, dataset title and field
        self.index, self.lengths, self.geo_words = {}, [], set()
        for i, row in enumerate(self.rows):
            toks = (words(row["variable"]) + words(row["sector_or_species"])) * 2 + words(row["unit"]) \
                + words(row["geo_name"]) + words(row["dataset_title"]) + words(row["domain"]) + words(row["dataset_id"])
            toks = [t for t in toks if not t.isdigit()]
            self.lengths.append(len(toks))
            for t, tf in Counter(toks).items():
                self.index.setdefault(t, []).append((i, tf))
            self.geo_words.update(w for w in words(row["geo_name"])
                                  if w not in STOP and w not in PLACE_GENERIC and not w.isdigit() and len(w) > 2)
        self.avg = sum(self.lengths) / max(1, len(self.lengths))

    def get(self, series_id):
        i = self.by_id.get(series_id)
        return None if i is None else self.rows[i]

    def search(self, concept, k=8):
        """The k best usable series for a phrase, best first, each with its score."""
        for pattern, swap in PHRASES:
            concept = pattern.sub(swap, concept)
        terms = list(dict.fromkeys(w for w in words(concept) if w not in STOP))
        if not terms:
            return []
        weights = {t: 1.0 for t in terms}
        for t in terms:
            for s in SYNONYMS.get(t, []):
                weights.setdefault(s, 0.6)
        n = len(self.rows)
        scores, hit = Counter(), {}
        for term, w in weights.items():
            postings = self.index.get(term, [])
            if not postings:
                continue
            idf = math.log(1 + (n - len(postings) + 0.5) / (len(postings) + 0.5))
            for i, tf in postings:
                scores[i] += w * idf * tf * 2.2 / (tf + 1.2 * (0.7 + 0.3 * self.lengths[i] / self.avg))
                hit.setdefault(i, set()).update([term] if w == 1.0 else _origins(term, terms))
        places = [t for t in terms if t in self.geo_words]  # "Gulf of Maine", "Maine", "Boothbay" ...
        total = "total" not in terms
        ranked = []
        for i, s in scores.items():
            row = self.rows[i]
            if not row["usable"]:
                continue
            covered = len(hit[i] & set(terms)) / len(terms)
            if covered < 0.5:
                continue
            level = GEO.get(row["geo_level"], 0.5)
            if places:  # the place named: the series of that place first, then the broader ones
                here = len(set(places) & set(words(row["geo_name"]))) / len(places)
                geo = (0.55 + 0.45 * here) * (0.85 + 0.15 * level)
            else:  # no place named: whole state or region first
                geo = 0.5 + 0.5 * level
            whole = 1.1 if total and "total" in words(f"{row['sector_or_species']} {row['geo_name']}") else 1.0
            own = set(words(f"{row['variable']} {row['sector_or_species']} {row['unit']}"))
            for want, other in CONTRASTS:
                if want & set(terms) and other & own and not want & own:
                    whole *= 0.6
            fit = s * (0.4 + 0.6 * covered) * geo * whole * (0.8 + 0.2 * min(row["years"], 50) / 50)
            ranked.append((fit * (0.95 if row["daily"] else 0.97 if row["monthly"] else 1.0), i))
        ranked.sort(key=lambda x: -x[0])
        out, seen = [], set()
        for fit, i in ranked:
            row = self.rows[i]
            same = (row["dataset_id"], row["geo_name"], row["unit"],  # sst and sst_unweighted, or a monthly and an
                    re.sub(r"_?(monthly|annual|unweighted)\b.*$", "", str(row["variable"])))  # annual copy: keep one
            if same in seen:
                continue
            seen.add(same)
            out.append({**row, "score": round(fit, 3)})
            if len(out) == k:
                break
        return out

    def yearly(self, con, row):
        """{year: value}: the series as one value per year, and how that was made."""
        obs = sqlmode.qualified(self.tables["observations"]["name"])
        total = bool(AMOUNT.match(str(row["unit"] or "")))
        need = 11 if row["monthly"] else 330 if row["daily"] else 1
        rows = con.execute(f"SELECT {self.year_sql} AS y, {'sum' if total else 'avg'}(value), count(value) FROM {obs} "
                           f"WHERE series_id = ? AND value IS NOT NULL GROUP BY y HAVING count(value) >= ? "
                           f"AND y IS NOT NULL ORDER BY y", [row["series_id"], need]).fetchall()
        how = ("" if not (row["monthly"] or row["daily"])
               else f"{'total' if total else 'mean'} of {'monthly' if row['monthly'] else 'daily'} values per year"
               f"{' (years with at least 11 months)' if row['monthly'] else ' (years with at least 330 days)'}")
        return {int(y): float(v) for y, v, _ in rows}, how

    def missing(self, con, row, first, last):
        """How many values of a series are blank (not published) in a span of years."""
        obs = sqlmode.qualified(self.tables["observations"]["name"])
        return con.execute(f"SELECT count(*) FROM {obs} WHERE series_id = ? AND value IS NULL AND {self.year_sql} "
                           f"BETWEEN ? AND ?", [row["series_id"], first, last]).fetchone()[0]

    def cautions(self, row, first, last):
        out = []
        for lid in [x.strip() for x in str(row["landmine_ids"] or "").split(",") if x.strip()]:
            m = self.landmines.get(lid)
            if not m:
                continue
            b0, b1 = m["break_first_year"], m["break_last_year"]
            if b0 and not (first <= int(b1 or b0) and int(b0) <= last):
                continue  # a break outside the years compared does not matter here
            text = _clip(" ".join(str(m["what_happens"] or "").split()), 220)
            fix = _clip(" ".join(str(m["how_to_handle"] or "").split()), 160)
            out.append(f"{lid} ({str(m['type'] or 'caution').lower()}): {text}{'' if text.endswith(('.', '…')) else '.'}"
                       + (f" Handling: {fix}" if fix else ""))
        return out


def _origins(synonym, terms):
    """The words of a question that a synonym stands for: 'sst' answers for 'surface' and 'temperature'."""
    return [t for t in terms if synonym in SYNONYMS.get(t, [])]


def _clip(text, n):
    return text if len(text) <= n else text[:n - 1].rsplit(" ", 1)[0] + "…"


def label(row):
    """A readable name for a series: 'American lobster: value USD' rather than its id."""
    var = re.sub(r"[_-]+", " ", str(row["variable"] or "")).strip()
    var = " ".join(ABBREV.get(w.lower(), w) for w in var.split())
    var = re.sub(r"\s+(annual|monthly|daily)(\s+(mean|total))?$", "", var, flags=re.I) or var
    var = re.sub(r"\b(usd|degc)\b", lambda m: {"usd": "USD", "degc": "°C"}[m.group(1).lower()], var, flags=re.I)
    sector = " ".join(str(row["sector_or_species"] or "").split())
    if sector.isupper():
        sector = sector.title()
    if sector.lower().startswith("ecodata"):  # 'ecodata heatwave: duration-SurfaceDetrended' says it already
        return var[:1].upper() + var[1:]
    if sector and sector.lower() not in var.lower() and len(sector) <= 70:
        return f"{sector[:1].upper() + sector[1:]}: {var}"
    return var[:1].upper() + var[1:]


# -- the arithmetic ----------------------------------------------------------------------------------------------
def pearson(x, y):
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sxx * syy)


def strength(r):
    a = abs(r)
    return ("little or no" if a < 0.2 else "weak" if a < 0.4 else "moderate" if a < 0.6 else "strong" if a < 0.8
            else "very strong")


def compare(a, b):
    """Figures for two {year: value} series: the years they share, the correlation of the yearly values and of
    their year-to-year changes, and the correlation with b shifted by up to MAX_LAG years either way."""
    years = sorted(set(a) & set(b))
    out = {"n": len(years), "first": years[0] if years else None, "last": years[-1] if years else None}
    if len(years) < 3:
        return out
    out["r"] = pearson([a[y] for y in years], [b[y] for y in years])
    steps = [(y0, y1) for y0, y1 in zip(years, years[1:]) if y1 == y0 + 1]
    if len(steps) >= MIN_YEARS:
        out["r_changes"] = pearson([a[y1] - a[y0] for y0, y1 in steps], [b[y1] - b[y0] for y0, y1 in steps])
        out["n_changes"] = len(steps)
    lags, most = [], min(MAX_LAG, len(years) // 3)  # fewer shifts for short records: less room for chance
    for k in range(-most, most + 1):  # k > 0: b compared with a from k years earlier (a leads)
        pairs = [(a[y], b[y + k]) for y in a if y + k in b]
        if len(pairs) >= max(MIN_YEARS, 10):
            r = pearson([p[0] for p in pairs], [p[1] for p in pairs])
            if r is not None:
                lags.append([k, round(r, 3), len(pairs)])
    out["lags"] = lags
    if lags and out["r"] is not None:
        best = max(lags, key=lambda x: (round(abs(x[1]), 2), -abs(x[0])))  # on a tie, the shorter delay
        if best[0] != 0 and abs(best[1]) >= abs(out["r"]) + 0.1:
            out["lag"] = {"years": best[0], "r": best[1], "n": best[2]}
    return out


def figures_text(fig, a, b):
    """The figures as plain sentences, for the app and the model."""
    if fig.get("r") is None:
        return [f"The two series share {fig['n']} years, too few or too flat to compare."]
    lines = [f"Years in common: {fig['first']} to {fig['last']} ({fig['n']} years)."]
    chance = 2 / math.sqrt(fig["n"])
    r = fig["r"]
    lines.append(f"Yearly values: r = {r:+.2f}, {strength(r)} {'positive' if r > 0 else 'negative'} association"
                 f"{'' if abs(r) >= chance else ' (could easily be chance with this many years)'}.")
    if fig.get("r_changes") is not None:
        rc = fig["r_changes"]
        lines.append(f"Year-to-year changes: r = {rc:+.2f} ({strength(rc)}), over {fig['n_changes']} pairs of years.")
        if abs(r) >= 0.4 and abs(rc) < abs(r) / 2:
            lines.append("The yearly values match much more closely than the year-to-year changes, so much of the "
                         "match comes from long-term trends the two series share, not from the ups and downs.")
    if fig.get("lag"):
        k, rl = fig["lag"]["years"], fig["lag"]["r"]
        lead, follow = (a, b) if k > 0 else (b, a)
        lines.append(f"Delay: the match is strongest when {follow} is compared with {lead} from {abs(k)} year"
                     f"{'s' if abs(k) > 1 else ''} earlier (r = {rl:+.2f}, {fig['lag']['n']} years); this is the best "
                     f"of {len(fig['lags'])} shifts tried, so treat it as a lead to check, not a finding.")
    return lines


def _series_payload(row, values, how):
    return {"id": row["series_id"], "label": row["label"], "dataset": row["dataset_id"] or "",
            "dataset_title": row["dataset_title"] or "", "domain": row["domain"] or "", "unit": row["unit"] or "",
            "place": row["geo_name"] or "", "how": how, "first": min(values) if values else None,
            "last": max(values) if values else None, "points": [[y, _round(values[y])] for y in sorted(values)]}


def _round(v):
    """Four significant figures for small numbers (6.645 °C, 0.3127), whole numbers for large ones."""
    if v == 0 or abs(v) >= 1000:
        return round(v)
    return round(v, max(0, 3 - int(math.floor(math.log10(abs(v))))))


def _alternatives(found, keep):
    return [{"id": r["series_id"], "label": r["label"], "place": r["geo_name"] or "", "dataset": r["dataset_id"] or "",
             "years": f"{r['first']}–{r['last']}"} for r in found if r["series_id"] != keep][:6]


def ask(workspace, question, chat, pinned=None, sure=True):
    """Connect the two things a question links. Yields events like Workspace.ask (plus {"connect": ...}, the series,
    figures and cautions) and returns (answered, reason if not). sure=False (Auto) skips asking the model to split
    the question and returns no reason when the question names no two things, so Auto quietly answers it otherwise."""
    tables = find_tables(workspace.tables())
    if not tables:
        return False, "these collections have no database of time series (series and observations tables)"
    yield {"stage": "Finding the two measures"}
    cat = catalog(tables)
    if pinned:
        rows = [cat.get(p) for p in pinned[:2]]
        if len(rows) < 2 or not all(rows):
            return False, "one of the chosen series is no longer in the database"
        concepts = [r["label"] for r in rows]
        found = [[rows[0]] + cat.search(concepts[0]), [rows[1]] + cat.search(concepts[1])]
    else:
        concepts = split(question)
        if not concepts and not sure:
            return False, None
        if not concepts:
            yield {"stage": "Reading the question"}
            concepts = split_with_model(workspace, question, chat)
        if not concepts:
            return False, "the question does not name two things to connect"
        found = [cat.search(c) for c in concepts]
        for c, f in zip(concepts, found):
            if not f:
                return False, f"no series in the database matches “{c}”"
        if found[1][0]["series_id"] == found[0][0]["series_id"]:
            found[1] = found[1][1:] or found[1]
        rows = [found[0][0], found[1][0]]
    yield {"stage": "Lining up the years"}
    con = sqlmode.open_tables([tables["observations"]])
    try:
        (va, how_a), (vb, how_b) = cat.yearly(con, rows[0]), cat.yearly(con, rows[1])
        fig = compare(va, vb)
        if fig["n"] < MIN_YEARS or fig.get("r") is None:
            return False, (f"{rows[0]['label']} ({rows[0]['first']}–{rows[0]['last']}) and {rows[1]['label']} "
                           f"({rows[1]['first']}–{rows[1]['last']}) share only {fig['n']} years with values")
        blanks = [cat.missing(con, r, fig["first"], fig["last"]) for r in rows]
    finally:
        con.close()
    names = [rows[0]["label"], rows[1]["label"]]
    text = figures_text(fig, names[0], names[1])
    cautions = []
    for r, n in zip(rows, blanks):
        if n:
            cautions.append(f"{r['label']}: {n} value{'s' if n > 1 else ''} in these years "
                            f"{'are' if n > 1 else 'is'} not published (confidential or suppressed) and left out.")
        if "nominal" in str(r["unit"] or "").lower():
            cautions.append(f"{r['label']} is in nominal dollars, not adjusted for inflation, so part of any trend "
                            f"is price change.")
        cautions += [f"{r['label']}: {c}" for c in cat.cautions(r, fig["first"], fig["last"])]
    if rows[0]["geo_name"] and rows[1]["geo_name"] and rows[0]["geo_name"] != rows[1]["geo_name"]:
        cautions.append(f"The two series cover different areas: {rows[0]['geo_name']} and {rows[1]['geo_name']}.")
    payload = {"concepts": concepts, "a": _series_payload(rows[0], va, how_a), "b": _series_payload(rows[1], vb, how_b),
               "alternatives": [_alternatives(found[0], rows[0]["series_id"]),
                                _alternatives(found[1], rows[1]["series_id"])],
               "figures": {k: (round(v, 3) if isinstance(v, float) else v) for k, v in fig.items()},
               "summary": text, "cautions": cautions}
    yield {"route": "connect"}
    yield {"connect": payload}
    hits = workspace.search(f"{question} {rows[0]['dataset_title'] or ''} {rows[1]['dataset_title'] or ''}", 5)
    if hits:
        yield {"sources": hits}
    yield {"stage": "Explaining the result"}
    describe = lambda tag, r, p: (f"Series {tag}: {r['label']} ({r['dataset_id']} {r['dataset_title'] or ''}; "  # noqa: E731
                                  f"{r['domain'] or 'field not given'}; unit {r['unit']}; place {r['geo_name']}; "
                                  f"values {p['first']} to {p['last']}{'; ' + p['how'] if p['how'] else ''})")
    sources = "\n\n".join(f"[{h['n']}] {h['file']}{', ' + h['where'] if h['where'] else ''}\n{h['text']}" for h in hits)
    prompt = (f"Question: {question}\n\n{describe('A', rows[0], payload['a'])}\n{describe('B', rows[1], payload['b'])}"
              f"\n\nFigures:\n" + "\n".join(f"- {t}" for t in text)
              + ("\n\nCautions:\n" + "\n".join(f"- {c}" for c in cautions[:8]) if cautions else "")
              + (f"\n\nSources:\n\n{sources}" if sources else ""))
    messages = [{"role": "system", "content": CONNECT_SYSTEM}, {"role": "user", "content": prompt}]
    for piece in plain(workspace.models().chat(chat, messages)):
        yield {"text": piece}
    return True, ""


MATH = re.compile(r"\$\s*([A-Za-z\\][^$\n]{0,38}?)\s*\$")  # $r = +0.75$, not "$540 million and $461"


def plain(pieces):
    """The model's text with math markup such as $r = +0.75$ written plainly, as it streams: a piece ending inside
    an open $...$ is held back until it closes (or is clearly a dollar amount)."""
    held = ""
    for piece in pieces:
        held += piece
        cut = held.rfind("$")
        if cut == -1 or held.count("$") % 2 == 0 or len(held) - cut > 45:
            out, held = held, ""
        else:
            out, held = held[:cut], held[cut:]
        out = MATH.sub(lambda m: m.group(1).replace("\\", ""), out)
        if out:
            yield out
    if held:
        yield MATH.sub(lambda m: m.group(1).replace("\\", ""), held)
