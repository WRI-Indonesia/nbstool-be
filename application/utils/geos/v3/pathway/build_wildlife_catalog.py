"""Build `wildlife_conservation_longform_v3.csv`, the wildlife monitoring-indicator catalogue.

    python application/utils/geos/v3/pathway/build_wildlife_catalog.py "<Activities Deep Dive_v2.xlsx>" [output.csv]

One row per IUCN conservation action code x indicator, keyed by the `code` that 4.4
(`conservation actions`) emits and the pathway screen saves:

    code, conservation_action, activity, benefit_category, benefit, indicator,
    unit, frequency, method, reference, definition

Sources:
  - the workbook's `Wildlife Conservation Longform` sheet (activity -> benefit -> indicator);
  - its `FINAL indicators` sheet (definition, unit, frequency, method, reference);
  - 4.4's `Charismatic_conservation_v3.xlsx` in the bucket (code -> action name -> activity).

Upload the result beside the other catalogues (V3_BUCKET root). Re-run whenever either workbook
changes; the script stops on any activity or indicator it cannot place instead of guessing.
"""
import io
import sys
import urllib.request

import pandas as pd

CONSERVATION_URL = ("https://storage.googleapis.com/assets-geo/v3/"
                    "habitat_area_v3/Charismatic_conservation_v3.xlsx")

# 4.4 workbook wording -> wildlife sheet wording, where the two files disagree (2026-11-28).
# Everything else must match exactly once case, spacing and a trailing full stop are ignored.
ALIASES = {
    "protect wildlife species core habitat by establishing protected area through legal protection":
        "protect wildlife species core habitat by establishing or expanding protected area "
        "through legal protection",
}
FREQUENCY_FIXES = {"Anually": "Annually"}   # the sheet's own typo, as fixed for the main catalogue


def norm(value) -> str:
    return " ".join(str(value).split()).strip().lower().rstrip(".")


def build(workbook: str) -> pd.DataFrame:
    book = pd.ExcelFile(workbook)
    wildlife = book.parse("Wildlife Conservation Longform")
    wildlife.columns = [str(c).strip() for c in wildlife.columns]
    indicators = book.parse("FINAL indicators").iloc[:, :6]
    indicators.columns = ["indicator", "definition", "unit", "frequency", "method", "reference"]
    indicators = indicators.dropna(subset=["indicator"])
    indicators["key"] = indicators["indicator"].map(norm)
    if indicators["key"].duplicated().any():
        raise SystemExit("FINAL indicators lists an indicator twice")

    with urllib.request.urlopen(CONSERVATION_URL, timeout=120) as response:
        actions = pd.read_excel(io.BytesIO(response.read()))
    actions = actions[["code", "Conservation Action", "Conservation Activities"]].drop_duplicates()
    actions["code"] = actions["code"].astype(str)
    if actions["code"].duplicated().any():
        raise SystemExit("a code maps to more than one action/activity in the 4.4 workbook")

    by_activity = {norm(name): rows for name, rows in wildlife.groupby("Activity Name", sort=False)}
    out = []
    for action in actions.sort_values("code").to_dict("records"):
        key = norm(action["Conservation Activities"])
        rows = by_activity.get(ALIASES.get(key, key))
        if rows is None:
            raise SystemExit(f"no wildlife-sheet activity for code {action['code']}: "
                             f"{action['Conservation Activities']!r}")
        for row in rows.to_dict("records"):
            detail = indicators[indicators["key"] == norm(row["Indicator Name"])]
            if len(detail) != 1:
                raise SystemExit(f"indicator not defined in FINAL indicators: "
                                 f"{row['Indicator Name']!r}")
            detail = detail.iloc[0]
            frequency = " ".join(str(detail["frequency"]).split())
            out.append({
                "code": action["code"],
                "conservation_action": " ".join(str(action["Conservation Action"]).split()),
                "activity": " ".join(str(action["Conservation Activities"]).split()),
                "benefit_category": str(row["Benefit Category"]).strip().capitalize(),
                "benefit": " ".join(str(row["Benefit"]).split()),
                "indicator": " ".join(str(row["Indicator Name"]).split()),
                "unit": " ".join(str(detail["unit"]).split()),
                "frequency": FREQUENCY_FIXES.get(frequency, frequency),
                "method": " ".join(str(detail["method"]).split()),
                "reference": " ".join(str(detail["reference"]).split()),
                "definition": " ".join(str(detail["definition"]).split()),
            })
    return pd.DataFrame(out)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    table = build(sys.argv[1])
    target = sys.argv[2] if len(sys.argv) > 2 else "wildlife_conservation_longform_v3.csv"
    table.to_csv(target, index=False, encoding="utf-8")
    print(f"{target}: {len(table)} rows, {table['code'].nunique()} codes, "
          f"{table['activity'].nunique()} activities, {table['indicator'].nunique()} indicators")
