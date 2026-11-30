# application/utils/document_generator/v3/context.py
#
# Build the docxtpl context for the v3 feasibility template: one lookup table from the template's
# bracket-tag text to a rendered value, plus the loop lists the converter wired in.
#
# Sources, in priority order per tag:
#   1. `user_input`  -- request payload, keyed by the exact text inside `[User input: ...]`
#                       (or any full tag text, which lets the frontend override anything)
#   2. `form`        -- the F03 socio-economic form (`se*` keys, see the frontend's SOCIO spec)
#   3. DataAnalyzer  -- the per-session v3 analysis results persisted by the feature endpoints
#                       (site_information_json / nature_json / climate_json / people_json /
#                        threat_json / intervention_eligibility_json)
#
# A tag with no value renders back as its literal bracket text, so the generated docx shows
# exactly what still needs manual fill -- the team's chosen workflow for user-input fields.
#
# Numbers are formatted here, not in the template: areas with thousands separators at 2 dp,
# percentages at 2 dp. Tag lookup is whitespace-normalised but otherwise exact, because the
# template's own spellings vary ("disturbed / degraded" vs "disturbed /degraded" both appear).

from __future__ import annotations

import html
import re

_WS = re.compile(r"\s+")


def _norm(tag: str) -> str:
    # unescape: the template hands `t()` its tags XML-escaped ("IP&amp;LC").
    return _WS.sub(" ", html.unescape(tag)).strip()


def _ha(value) -> str | None:
    return f"{value:,.2f}" if isinstance(value, (int, float)) else None


def _pct(value) -> str | None:
    return f"{value:.2f}" if isinstance(value, (int, float)) else None


def _label(dict_obj) -> str | None:
    """The `fallback` of a frontend label object like {'key': ..., 'fallback': 'Lowland'}."""
    return dict_obj.get("fallback") if isinstance(dict_obj, dict) else None


def _join(items, sep=", ") -> str | None:
    items = [str(i) for i in items if i]
    return sep.join(items) if items else None


def _sum_numeric_leaves(value) -> float:
    """Total of every numeric leaf in a nested structure -- the form's matrix widgets."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return sum(_sum_numeric_leaves(v) for v in value.values())
    if isinstance(value, list):
        return sum(_sum_numeric_leaves(v) for v in value)
    try:
        return float(str(value).replace(",", "").replace(".", "", str(value).count(".") - 1))
    except (TypeError, ValueError):
        return 0.0


def wildlife_actions(pathway, selections) -> list[dict]:
    """The site's wildlife conservation actions (4.4, stored with the pathway document), each
    with `selected`: whether the user ticked it on the pathway screen.

    The picks are saved with the other pathway choices as `selections.wildlife.activities`, a
    list of IUCN action codes. Unlike an ecosystem's list, an empty one means NONE chosen: the
    card has no pathway toggle that could stand for "all"."""
    stored = (pathway.get("conservation_actions") if isinstance(pathway, dict) else None) or {}
    picked = (selections.get("wildlife") if isinstance(selections, dict) else None) or {}
    codes = {str(c) for c in (picked.get("activities") if isinstance(picked, dict) else None) or []}
    return [
        {"code": str(a.get("code")),
         "conservation_action": a.get("conservation_action"),
         "conservation_activity": a.get("conservation_activity"),
         "selected": str(a.get("code")) in codes}
        for a in stored.get("actions") or [] if isinstance(a, dict)
    ]


def _sentences(items) -> str | None:
    """Activity sentences as one list: distinct, trailing full stops dropped, "; " between."""
    distinct = list(dict.fromkeys(str(i).strip().rstrip(".") for i in items if i))
    return "; ".join(distinct) if distinct else None


def _site_characterisation_tags(si: dict, pathway: dict) -> dict:
    tags: dict[str, str] = {}

    # Administrative location (1.2). Level 0..4 = country..village.
    tags["Site Characterisation: Level 0"] = si.get("country")
    tags["Site Characterisation: Level 1"] = si.get("province")
    tags["Site Characterisation: Level 2"] = si.get("district")
    tags["Site Characterisation: Level 3"] = si.get("subdistrict")
    tags["Site Characterisation: Level 4"] = si.get("village")
    tags["Site Characterisation: Country"] = si.get("country")
    tags["Site Characterisation: Province"] = si.get("province")
    tags["Site Characterisation: District"] = si.get("district")
    location = _join([si.get("village"), si.get("subdistrict"), si.get("district"),
                      si.get("province")])
    tags["Site Characterisation: Villages, Sub-District, District, Province"] = location
    # The 2026-11-30 cover page drops the category from these two.
    tags["Villages, Sub-District, District, Province"] = location
    tags["Country"] = si.get("country")
    tags["Site Characterisation: Administrative Location"] = _join(
        [si.get("district"), si.get("province"), si.get("country")])

    # Areas. The AOI total comes from the pathway result; ecosystems (1.1) carry the shares.
    project_area = pathway.get("project_area_ha")
    tags["Site Characterisation: number of"] = _ha(project_area)
    tags["Site Characterisation: total AOI (ha)"] = _ha(project_area)
    tags["Site Characterisation: Total Project Area in Hectares"] = _ha(project_area)
    tags["Site Characterisation: Total Project Area (ha)"] = _ha(project_area)
    tags["Site Characterisation: total project area"] = (
        f"{_ha(project_area)} ha" if _ha(project_area) else None)

    by_eco = {e.get("name"): e for e in si.get("ecosystems", []) if isinstance(e, dict)}
    tags["Site Characterisation: percentage of peatland number area"] = _pct(
        by_eco.get("Peatland", {}).get("percentage"))
    tags["Site Characterisation: percentage of mangrove number area"] = _pct(
        by_eco.get("Mangrove", {}).get("percentage"))
    dominant_eco = max(
        (e for e in si.get("ecosystems", []) if isinstance(e, dict) and e.get("name") != "Other/Unclassified"),
        key=lambda e: e.get("area") or 0, default=None)
    tags["Site Characterisation: dominant ecosystem type(s)"] = (
        dominant_eco.get("name") if dominant_eco else None)
    tags["Site Characterisation: dominant ecosystem type"] = (
        dominant_eco.get("name") if dominant_eco else None)
    tags["Site Characterisation: ecosystem type"] = (
        dominant_eco.get("name") if dominant_eco else None)
    natural_ha = sum(e.get("area") or 0 for e in si.get("ecosystems", [])
                     if isinstance(e, dict) and e.get("name") != "Other/Unclassified")
    tags["Nature: area of natural habitat ha"] = _ha(natural_ha) if natural_ha else None

    # Terrain (1.4).
    tags["Site Characterisation: elevation class"] = _label(si.get("predominant_elevation_dict"))
    tags["Site Characterisation: percentage of slope number average"] = _pct(
        si.get("average_slope_percentage"))
    slopes = si.get("slopes") or []
    dominant_slope = max(slopes, key=lambda s: s.get("area") or 0, default=None)
    tags["Site Characterisation: slope categories"] = (
        _label(dominant_slope.get("dict")) if dominant_slope else None)
    tags["Site Characterisation: dominant slope class"] = (
        tags["Site Characterisation: slope categories"])
    tags["Site Characterisation: slope class distribution (% of AOI)"] = _join(
        f"{_label(s.get('dict'))} {_pct(s.get('percentage'))}%" for s in slopes
        if isinstance(s, dict) and _label(s.get("dict")) and (s.get("percentage") or 0) > 0)
    for bound in ("min", "max"):
        metres = si.get(f"{bound}_elevation")
        tags[f"Site Characterisation: {bound}imum elevation (m asl)"] = (
            f"{metres:,.0f}" if isinstance(metres, (int, float)) else None)

    # Land cover (1.8). The list arrives area-sorted; class 0 is "No data / other".
    classes = [c for c in si.get("land_cover_class", []) if isinstance(c, dict)]
    named = [c for c in classes if c.get("id") != "0"]
    tags["Site Characterisation: top 3 land cover class"] = _join(
        [c.get("name") for c in named[:3]])
    tags["Site Characterisation: Land cover class"] = (
        named[0].get("name") if named else None)
    tags["Site Characterisation: top 3 land cover categories"] = (
        tags["Site Characterisation: top 3 land cover class"])
    # the draft's own typo, in the Summary
    tags["Site Characterisation: top 3 land cover classbasel"] = (
        tags["Site Characterisation: top 3 land cover class"])
    for position, ordinal in enumerate(("1st", "2nd", "3rd")):
        row = named[position] if position < len(named) else {}
        tags[f"Site Characterisation: {ordinal} land cover class"] = row.get("name")
        tags[f"Site Characterisation: {ordinal} land cover class area (ha)"] = _ha(row.get("area"))
        tags[f"Site Characterisation: {ordinal} land cover class area (% of AOI)"] = _pct(
            row.get("percentage"))
    forest_pct = sum(c.get("percentage") or 0 for c in classes if "forest" in
                     str(c.get("name", "")).lower())
    tags["Site Characterisation: percentage of forest coverage number area"] = (
        _pct(forest_pct) if classes else None)
    forest_ha = sum(c.get("area") or 0 for c in classes if "forest" in
                    str(c.get("name", "")).lower())
    tags["Site Characterisation: Forest Area Directly Involved (ha)"] = (
        _ha(forest_ha) if classes else None)

    # Change and risk (1.5, 1.7, burned area).
    tags["Site Characterisation: historical deforestation rate"] = _pct(
        si.get("historical_deforestation_percentage"))
    tags["Site Characterisation: rate_pct"] = _pct(si.get("historical_deforestation_percentage"))
    start = si.get("historical_deforestation_year_start")
    end = si.get("historical_deforestation_year_end")
    tags["Site Characterisation: time period"] = f"{start}–{end}" if start and end else None
    risks = _join([
        f"{name} ({_label(si.get(key))})"
        for name, key in (("Flood", "flood_risk_dict"), ("Tropical typhoon", "typhoon_risk_dict"),
                          ("Landslide", "landslide_risk_dict"), ("Drought", "drought_risk_dict"),
                          ("Fire", "fire_risk_dict"))
        if _label(si.get(key))
    ])
    tags["Site Characterisation: Flood/Tropical typhoon/Landslide/Drought/Fire risk"] = risks
    tags["Site Characterisation: Flood / Tropical typhoon / Landslide / Drought / Fire risk"] = risks
    # Listed as "pressures", so a hazard rated "No risk" is left out of this one.
    tags["Threat: natural disaster risk (flooding / forest fire / drought / typhoon / landslide "
         "/ extreme climate)"] = _join(
        f"{name} ({_label(si.get(key))})"
        for name, key in (("Flood", "flood_risk_dict"), ("Tropical typhoon", "typhoon_risk_dict"),
                          ("Landslide", "landslide_risk_dict"), ("Drought", "drought_risk_dict"),
                          ("Fire", "fire_risk_dict"))
        if _label(si.get(key)) and _label(si.get(key)) != "No risk")
    # "exposed to [deforestation risk] and [fire risk]": each names the pressure and its level.
    at_risk = si.get("deforestation_risk_share_percentage")
    if isinstance(at_risk, (int, float)):
        # 1.6's figure is a RANK: where the site's forest sits among the country's by risk.
        tags["Threat: deforestation risk"] = (
            f"deforestation risk (within the top {_pct(at_risk)}% of the country's forest)")
    if _label(si.get("fire_risk_dict")):
        tags["Threat: fire risk"] = f"fire risk ({_label(si.get('fire_risk_dict'))})"
    # Tags that stand for a VARIABLE NAME in a list ("pressures may result in continued
    # [habitat degradation], [forest loss]"; "monitoring variables ... includes [forest cover],
    # ..."), not for a measured value: they read as their own wording.
    for label in ("Site Characterisation: forest loss", "Site Characterisation: land-use change",
                  "Site Characterisation: fire occurrence", "Threat: habitat degradation",
                  "Nature: forest cover", "Nature: habitat extent and condition",
                  "Nature: Forest Landscape Integrity Index (FLII)", "Nature: species richness",
                  "Nature: occurrence and abundance of threatened/protected species",
                  "Nature: habitat connectivity", "Nature: ecosystem condition"):
        tags[label] = label.split(": ", 1)[1]
    tags["Site Characterisation: fire occurrence/fire frequency"] = "fire occurrence and frequency"

    # The boundary map is always drawn as Figure 2 (convert.FIGURE_VARIABLES).
    tags["Site Characterisation: Project Boundary Map"] = "Figure 2"

    return tags


def _burned_area_tags(climate: dict) -> dict:
    return {
        "Site Characterisation: Historical Burned Area": _ha(climate.get("total_burned_area")),
        "Threat: cumulative burned area (ha)": _ha(climate.get("total_burned_area")),
    }


def _one_dp(value) -> str | None:
    return f"{value:,.1f}" if isinstance(value, (int, float)) else None


def _climate_tags(climate: dict) -> dict:
    """3.1-3.4 as the cards show them. Temperature is the annual mean across the area; the
    precipitation figures are MONTHLY (driest month, wettest month, monthly mean), which is
    what the endpoint publishes -- the template's "annual precipitation ranges" wording is the
    doc team's."""
    tags = {}
    for label, key in (("minimum", "min"), ("maximum", "max"), ("average", "avg")):
        tags[f"Climate: annual mean temperature \u2013 {label} (\u00b0C)"] = _one_dp(
            climate.get(f"temperature_{key}_number"))
        tags[f"Climate: annual precipitation \u2013 {label} (mm)"] = _one_dp(
            climate.get(f"precipitation_{key}_number"))
    tags["Climate: current carbon storage (tC)"] = _ha(climate.get("total_carbon_storage"))
    tags["Climate: above-ground biomass carbon (tC)"] = _ha(
        climate.get("above_ground_biomass_number"))
    tags["Climate: below-ground biomass carbon (tC)"] = _ha(
        climate.get("below_ground_biomass_number"))
    tags["Climate: soil organic carbon (tC)"] = _ha(climate.get("soil_organic_carbon_number"))
    return tags


def _threat_tags(threat: dict) -> dict:
    tags: dict[str, str] = {}
    overview = threat.get("all ecosystems", {})
    dryland = threat.get("dryland forest", {})
    mangrove = threat.get("mangrove", {})
    peatland = threat.get("peatland", {})

    ecosystems = overview.get("ecosystems") or []
    # "Other" (class 0, a real overview card since notebook a0c3b14) is never the template's
    # ecosystem: the tags and the tab mapping below name one of the three real ecosystems.
    dominant = max((e for e in ecosystems
                    if isinstance(e, dict) and e.get("label") != "Other"),
                   key=lambda e: e.get("area_ha") or 0, default=None)
    eco_label = dominant.get("label") if dominant else None
    tags["Threat: Forest / Mangrove / Peatland"] = eco_label
    tags["Threat: Forest / Mangrove  / Peatland"] = eco_label
    tags["Threat: ecosystem (forest / mangrove / peatland)"] = eco_label
    tags["Threat: total ecosystem area (ha)"] = _ha(overview.get("total_ecosystem_area_ha"))

    # Per-ecosystem figures are quoted for the DOMINANT ecosystem's tab.
    tab = {"Dryland forest": dryland, "Mangrove": mangrove, "Peatland": peatland}.get(
        eco_label or "", dryland) or {}
    tags["Threat: remaining intact cover (ha)"] = _ha(tab.get("remaining_forest_ha"))
    tags["Threat: disturbed / degraded area (ha)"] = _ha(tab.get("disturbed_area_ha"))
    tags["Threat: disturbed /degraded area (ha)"] = _ha(tab.get("disturbed_area_ha"))
    tags["Threat: percentage of disturbed area"] = _pct(tab.get("disturbed_percentage"))
    tags["Threat: X ha"] = (f"{_ha(tab.get('disturbed_area_ha'))} ha"
                            if _ha(tab.get("disturbed_area_ha")) else None)
    # "the selected <ecosystem> area lost [X] ha ... / experienced [X] ha of disturbance": both
    # from the SAME tab as the ecosystem named (routed by convert.FEASIBILITY_OCCURRENCES).
    tags["Threat: X (loss)"] = _ha(tab.get("forest_loss_ha", tab.get("converted_loss_ha")))
    tags["Threat: X (disturbed)"] = _ha(tab.get("disturbed_area_ha"))
    if tab is peatland and peatland.get("fire_risk") not in (None, "", "-"):
        # One fire rating per document: a peat site quotes the peat tab's, as its own paragraph does.
        tags["Threat: fire risk"] = f"fire risk ({peatland.get('fire_risk')})"
    loss = dryland.get("forest_loss_ha")
    if loss is None:
        loss = peatland.get("converted_loss_ha")
    tags["Threat: forest disturbed and converted/loss (ha)"] = _ha(loss)
    tags["Site Characterisation: forest loss area"] = _ha(loss)

    # The peatland tab carries no driver lists; a peat-dominated site quotes the forest tab's.
    drivers = tab.get("drivers") or dryland.get("drivers") or mangrove.get("drivers") or {}
    # The mangrove tab writes "None detected" into an empty list; that is not a driver.
    non_natural = [d for d in drivers.get("non_natural") or [] if d != "None detected"]
    tags["Threat: Main pressure (Logging / Road access / Agriculture Expansion / Settlement / "
         "Mining / Coastal conversion / Drainage / risk)"] = (
        mangrove.get("main_pressure") if tab is mangrove else _join(non_natural))
    natural = [d for d in drivers.get("natural") or [] if d != "None detected"]
    tags["Threat: main threats"] = _join(non_natural)
    tags["Threat: other spatially detected threats"] = _join(natural)
    for position, threat_name in enumerate((non_natural + natural)[:3], start=1):
        tags[f"Threat: threat {position}"] = threat_name
    ratings = [peatland.get(key) for key in ("canal_proximity", "drainage_pressure", "fire_risk")]
    if all(r and r != "-" for r in ratings):
        tags["Threat: High / Moderate / Low"] = (
            f"{ratings[0]}, {ratings[1]} and {ratings[2]} respectively")
    tags["Threat: driver 1"] = non_natural[0] if len(non_natural) > 0 else None
    tags["Threat: driver 2"] = non_natural[1] if len(non_natural) > 1 else None
    tags["Threat: natural drivers (flooding / forest fire / drought / typhoon / landslide / "
         "extreme climate)"] = _join(drivers.get("natural") or [])

    # 7.3 land degradation. The share is of the area the layer assessed (its three classes).
    degradation = threat.get("land degradation", {})
    tags["Threat: degraded area (ha)"] = _ha(degradation.get("degraded_ha"))
    # The annex copy of the same sentence pairs this name with "percentage of degraded land".
    tags["Threat: hectare of total disturbed area"] = _ha(degradation.get("degraded_ha"))
    tags["Threat:degraded area (ha)"] = _ha(degradation.get("degraded_ha"))   # the draft's spacing
    tags["Threat: remaining stable"] = _ha(degradation.get("stable_ha"))
    assessed = sum(degradation.get(key) or 0 for key in ("degraded_ha", "stable_ha", "improved_ha"))
    if assessed:
        tags["Threat: percentage of degraded land"] = _pct(
            (degradation.get("degraded_ha") or 0) / assessed * 100)

    tags["Threat: canal proximity (High / Moderate / Low)"] = peatland.get("canal_proximity")
    tags["Threat: drainage pressure (High / Moderate / Low)"] = peatland.get("drainage_pressure")
    tags["Threat: fire risk (High / Moderate / Low)"] = peatland.get("fire_risk")
    return tags


def _pathway_tags(pathway: dict, threat: dict) -> dict:
    tags: dict[str, str] = {}
    dryland = threat.get("dryland forest", {})
    tags["NbS Pathway: hectare of remaining forest"] = _ha(dryland.get("remaining_forest_ha"))
    tags["NbS Pathway: percentage of remaining forest"] = _pct(
        dryland.get("remaining_forest_percentage"))

    # Aggregate protect/manage/restore over every ecosystem card.
    totals: dict[str, float] = {}
    activities: list[str] = []
    for eco in pathway.get("ecosystems", []):
        for intervention in eco.get("interventions", []):
            name = intervention.get("intervention")
            totals[name] = totals.get(name, 0.0) + (intervention.get("area_ha") or 0.0)
            for activity in intervention.get("activities", []):
                label = activity.get("activity")
                if label and label not in activities:
                    activities.append(label)
    project_area = pathway.get("project_area_ha") or 0
    for name in ("Protect", "Manage", "Restore"):
        tags[f"NbS Pathway: hectare area eligible to {name.lower()}"] = _ha(totals.get(name))
        if project_area:
            tags[f"NbS Pathway: percent area eligible to {name.lower()}"] = _pct(
                (totals.get(name) or 0) / project_area * 100)
    tags["NbS Pathway: List of NbS Activities"] = _join(activities)
    return tags


def _nature_tags(nature: dict) -> dict:
    tags: dict[str, str] = {}
    tags["Nature: FLII score"] = _pct(nature.get("flii_score"))
    tags["Nature: Mean FLII/10"] = _pct(nature.get("flii_score"))
    tags["Nature: average of Forest Landscape Integrity Index score"] = _pct(
        nature.get("flii_score"))
    tags["Nature: % High FLII"] = _pct(nature.get("high_integrity_percentage"))
    tags["Nature: % Medium FLII"] = _pct(nature.get("medium_integrity_percentage"))
    tags["Nature: % Low FLII"] = _pct(nature.get("low_integrity_percentage"))
    integrity = nature.get("dominant_integrity_class")
    tags["Nature: Integrity Category"] = integrity
    tags["Nature: Integrity Category (High/Medium/Low/No forest cover)"] = integrity
    tags["Nature: forest integrity class (high / medium / low / no forest)"] = integrity

    tags["Nature: total wildlife species"] = nature.get("total_wildlife_species")
    tags["Nature: total wildlife species (Area of Habitat)"] = nature.get("total_wildlife_species")
    tags["Nature: number of species with >90% habitat in project area"] = (
        nature.get("over_90_species") or {}).get("count")
    tags["Nature: plant species occurrence count (GBIF, 2000\u20132026)"] = nature.get(
        "plant_number_of_species")
    for numeral, key in (("I", "i"), ("II", "ii"), ("III", "iii")):
        tags[f"Nature: CITES Appendix {numeral} species count"] = nature.get(
            f"plant_cites_appendix_{key}")
    tags["Nature: amphibian species count"] = nature.get("amphibian_number_of_species")
    tags["Nature: [amphibian species count"] = nature.get("amphibian_number_of_species")
    tags["Nature: bird species count"] = nature.get("bird_number_of_species")
    tags["Nature: mammal species count"] = nature.get("mammal_number_of_species")
    tags["Nature: reptile species count"] = nature.get("reptile_number_of_species")
    tags["Nature: endangered tree species"] = nature.get("endangered_tree_number_of_species")
    tags["Nature: number of endangered tree species"] = nature.get(
        "endangered_tree_number_of_species")

    key_species = [s.get("species_id") for s in nature.get("key_species", [])
                   if isinstance(s, dict)]
    tags["Nature: keystone species"] = _join(key_species)
    if len(key_species) > 1:
        tags["Nature: keystone species names (comma-separated, with \"and\" before the final "
             "species)"] = _join(key_species[:-1]) + " and " + key_species[-1]
    else:
        tags["Nature: keystone species names (comma-separated, with \"and\" before the final "
             "species)"] = _join(key_species)

    summary = nature.get("iucn_summary") or {}
    endangered = sum(summary.get(code, 0) for code in ("CR", "EN", "VU"))
    tags["Nature: number of endangered species"] = endangered if summary else None
    tags["Nature: number of threatened species"] = endangered if summary else None
    tags["Nature: number of species"] = nature.get("total_wildlife_species")
    over_90 = nature.get("over_90_species") or {}
    for code in ("CR", "EN", "VU"):
        tags[f"Nature: number of {code} species"] = summary.get(code, 0) if summary else None
        tags[f"Nature: number of {code} species (>90% habitat)"] = over_90.get(code.lower())
    if summary and nature.get("total_wildlife_species") is not None:
        tags["Nature: species richness / threatened species"] = (
            f"{nature.get('total_wildlife_species')} wildlife species, {endangered} of them "
            "threatened")
    if integrity:
        tags["Nature: forest integrity condition"] = f"{str(integrity).lower()} forest integrity"
    # Charismatic species: the recorded (GBIF) key species, called keystone in earlier drafts.
    tags["Nature: number of charismatic species (GBIF)"] = len(key_species) or None
    tags["Nature: charismatic species"] = _join(key_species)
    tags["Nature: key species/habitat types"] = _join(key_species)
    tags["Nature: charismatic species names (comma-separated, with \"and\" before the final "
         "species)"] = tags["Nature: keystone species names (comma-separated, with \"and\" "
                            "before the final species)"]
    tags["Nature: plant species occurrence count (GBIF, 2000\u20132025)"] = nature.get(
        "plant_number_of_species")
    tags["Nature: plant species occurence"] = nature.get("plant_number_of_species")

    kba_names = [k.get("overlapping_key_biodiversity_name")
                 for k in nature.get("overlapping_key_biodiversity_areas", [])
                 if isinstance(k, dict)]
    tags["Nature: KBA name(s) / count"] = _join(kba_names) or (
        "none (0 KBAs)" if "overlapping_key_biodiversity_areas" in nature else None)
    tags["Nature: KBA overlap area"] = _ha(
        nature.get("overlapping_key_biodiversity_area_total_size"))
    tags["Nature: KBA overlap %"] = _pct(
        nature.get("overlapping_key_biodiversity_area_percentage"))
    tags["Nature: in percent of total AOI area"] = _pct(
        nature.get("overlapping_key_biodiversity_area_percentage"))
    tags["Nature: overlap percentage"] = _pct(
        nature.get("overlapping_key_biodiversity_area_percentage"))
    tags["Nature: Key Biodiversity Area (KBA)/Protected Area/HCV area"] = _join(kba_names)

    # Endangered species by NAME (CR/EN/VU out of the 2.3 inventory list; the counts above come
    # from iucn_summary).
    # `iucn_status` holds the code (`redlist_category` is the full text, which never matched).
    # Most threatened first, and five at most: the tag sits in a sentence ("such as ...").
    threatened = sorted(
        (s for s in nature.get("species_list", [])
         if isinstance(s, dict) and s.get("iucn_status") in ("CR", "EN", "VU")),
        key=lambda s: ("CR", "EN", "VU").index(s.get("iucn_status")))
    tags["Nature: name of endangered species"] = _join(
        s.get("scientific_name") for s in threatened[:5])
    # "biodiversity values, including [...], may become increasingly vulnerable"
    for tag in ("Nature: threatened species / important habitats", "Nature: species names"):
        tags[tag] = tags["Nature: name of endangered species"] or _join(key_species)

    # Bare variants the template also uses.
    tags["Nature: keystone species names"] = tags["Nature: keystone species"]
    tags["amphibian species count"] = nature.get("amphibian_number_of_species")

    # 2.6 Conservation significance. `conservation_priority_rank` is a global PERCENTILE (lower
    # is better), not a 0-10 score -- the template's "scored ... out of 10" wording predates the
    # data shape (flagged to the doc team). Axis shares are read at each scenario's tightest
    # budget, dominant first.
    sig_rows = [r for r in nature.get("conservation_significances", []) if isinstance(r, dict)]
    if sig_rows:
        def _budget(row):
            try:
                return float(row.get("budget_id"))
            except (TypeError, ValueError):
                return float("inf")
        best: dict = {}
        for row in sig_rows:
            scenario = str(row.get("scenario_id") or "")
            if scenario and (scenario not in best or _budget(row) < _budget(best[scenario])):
                best[scenario] = row
        ordered = sorted(best.values(), key=lambda r: -(r.get("percentage") or 0))
        tags["Nature: biodiversity / water / carbon"] = ordered[0].get("scenario_id")
        tags["Nature: Conservation Significance (biodiversity/water/carbon)"] = _join(
            f"{r.get('scenario_id')} {_pct(r.get('percentage'))}%" for r in ordered)
    rank = nature.get("conservation_priority_rank")
    if isinstance(rank, (int, float)):
        tags["Nature: conservation significance score"] = f"global top {rank:,.0f}%"
    return tags


# F03 form key -> template tag(s). Scalars only; compound widgets are handled in _form_tags.
_FORM_SCALARS = {
    "seYearSource": ["People: Year of Data Source"],
    "seHouseholds": ["People: Household population and number of households in The Project Area"],
    "seDisabilities": ["People: Disabilities"],
    "seSchools": ["People: Number of Schools within project area"],
    "seHealthFac": ["People: Health Facility within project area"],
    "seDiseases": ["People: Endemic Infectious Diseases"],
    "seSocialForestry": ["People: Social Forestry Beneficiaries"],
    "seIncome": ["People: Average Household income"],
    "seExpenditure": ["People: Average Household expenditure"],
    "sePoverty": ["People: Number of Household in poverty"],
    "seUndernourished": ["People: Number of undernourished Household"],
    "seElectricity": ["People: Number of Households with Access to electricity"],
    "seWash": ["People: Number of Households with Access to WASH"],
    "seLegal": ["People: Forestry Legal Framework", "People: forestry legal framework"],
    "seBenefit": ["People: Benefit Sharing Mechanism", "People: benefit sharing mechanism"],
    "seTenure": ["People: Indigenous Land Tenure"],
    "seMrv": ["People: MRV Institutional Capacity", "People: MRV institutional capacity level"],
    "seSafeguard": ["People: Safeguard Information System"],
    "seGrievance": ["People: Grievance Redress Mechanism"],
    "seAdaptive": ["People: Adaptive Management Response Time"],
}

# Display labels for the form's livelihood slugs (frontend SOCIO spec); unknown slugs fall back
# to the slug with dashes as spaces.
_LIVELIHOOD_LABELS = {
    "formal-sectors": "formal sectors",
    "informal-sectors": "informal sectors",
    "entrepreneur": "entrepreneur",
    "fishery-aquaculture": "fishery/aquaculture",
    "nbs-agroforestry": "NbS agroforestry",
    "nbs-reforestation": "NbS reforestation",
    "nbs-mangrove-restoration": "NbS mangrove restoration",
    "nbs-ntfp": "NbS NTFP",
    "nbs-forest-patrol": "NbS forest patrol and protection",
    "nbs-seedling-nursery": "NbS seedling nursery",
    "agriculture-agroforestry": "agriculture/agroforestry",
    "forestry-nbs": "forestry/NbS",
    "other": "other",
}
_IPLC_TAGS = ("People: IP&LC or Ethnicity Identification",
              "People: identified IP&LC or ethnicity name",
              "People: identified IP&LC community")
_AGE_BANDS = ("0–14", "15–44", "45+")


def _num(value) -> float | None:
    """A form number (int, float or numeric string) -> float; anything else -> None."""
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _counts_by_label(counts) -> str | None:
    """{slug: households} -> 'label (n households), ...', largest first, zeros dropped."""
    if not isinstance(counts, dict):
        return None
    rows = sorted(((_num(v) or 0, k) for k, v in counts.items()), key=lambda r: -r[0])
    return _join(f"{_LIVELIHOOD_LABELS.get(k, k.replace('-', ' '))} ({n:,.0f} households)"
                 for n, k in rows if n > 0)


def _age_band(label) -> str | None:
    """'0-4' / '15-19' / '65+' / '45-beyond' -> one of _AGE_BANDS, by the label's lower bound."""
    match = re.match(r"\s*(\d+)", str(label))
    if not match:
        return None
    low = int(match.group(1))
    return _AGE_BANDS[0] if low < 15 else _AGE_BANDS[1] if low < 45 else _AGE_BANDS[2]


def _age_structure(by_band: dict) -> str | None:
    total = sum(by_band.values())
    if not total:
        return None
    return _join(f"{band}: {by_band.get(band, 0):,.0f} ({by_band.get(band, 0) / total * 100:.1f}%)"
                 for band in _AGE_BANDS)


def _matrix_totals(matrix) -> dict:
    """seMatrix {age: {education: {gender: n}}} -> totals per gender, age band and education."""
    totals = {"gender": {}, "age": {}, "education": {}}
    if not isinstance(matrix, dict):
        return totals
    for age, by_edu in matrix.items():
        for edu, by_gender in (by_edu or {}).items() if isinstance(by_edu, dict) else ():
            for gender, n in (by_gender or {}).items() if isinstance(by_gender, dict) else ():
                n = _num(n) or 0
                band = _age_band(age)
                for group, key in (("gender", gender), ("age", band), ("education", edu)):
                    if key:
                        totals[group][key] = totals[group].get(key, 0) + n
    return totals


def _form_tags(form: dict) -> dict:
    tags: dict[str, str] = {}
    for key, tag_names in _FORM_SCALARS.items():
        value = form.get(key)
        if value in (None, "", [], {}):
            continue
        if isinstance(value, (list, dict)):
            value = _join(value) if isinstance(value, list) and all(
                isinstance(v, str) for v in value) else None
        if value is None:
            continue
        for tag in tag_names:
            tags[tag] = value

    # The 2026-11-30 draft's wording for the same form answers.
    for key, tag in (("seHouseholds", "People: Number of Households"),
                     ("seIncome", "People: Average Household Income"),
                     ("seExpenditure", "People: Average Household Expenditure")):
        if form.get(key) not in (None, "", [], {}) and not isinstance(form.get(key), (list, dict)):
            tags[tag] = form.get(key)

    matrix = form.get("seMatrix")
    if matrix:
        total = _sum_numeric_leaves(matrix)
        if total:
            tags["People: Total Population in The Project Area"] = f"{total:,.0f}"
            tags["People: Total Number of Population"] = f"{total:,.0f}"
            tags["People: number of people"] = f"{total:,.0f} people"

    villages = form.get("seVillages")
    if isinstance(villages, list) and villages:
        names = [v.get("name") if isinstance(v, dict) else str(v) for v in villages]
        tags["People: Number of Villages"] = len([n for n in names if n])
    elif villages not in (None, "", []):
        tags["People: Number of Villages"] = villages

    totals = _matrix_totals(matrix)
    gender = totals["gender"]
    population = sum(gender.values())
    if population:
        tags["People: Gender disaggregation within Project Area (% Male / % Female / % Other)"] = (
            " / ".join(f"{gender.get(g, 0) / population * 100:.1f}% {g.title()}"
                       for g in ("male", "female", "other")))
    tags["People: Age Group Within Project Area"] = _age_structure(totals["age"])
    for sex, plural in (("male", "men"), ("female", "women")):
        if sex in gender:
            tags[f"People: {sex.title()} Population"] = f"{gender[sex]:,.0f}"
            tags[f"People: number of {plural}"] = f"{gender[sex]:,.0f}"
    # The form has three age bands; only the first lines up with the draft's four groups
    # (children / youth / adults / older persons), so the other three stay for manual fill.
    if population and _AGE_BANDS[0] in totals["age"]:
        tags["People: Children Percentage"] = f"{totals['age'][_AGE_BANDS[0]] / population * 100:.2f}"
    disabled = _num(form.get("seDisabilities"))
    if population and disabled is not None and disabled <= population:
        tags["People: Percentage of Persons with Disabilities"] = f"{disabled / population * 100:.2f}"

    iplc = form.get("seIplc")
    if isinstance(iplc, list):
        names = _join(g.get("name") if isinstance(g, dict) else g for g in iplc)
        for tag in _IPLC_TAGS + ("People: Name of IP&LC or Ethnic Group",):
            tags[tag] = names
        # "majority": the group with the most individuals, the first one when none is counted.
        groups = [g for g in iplc if isinstance(g, dict) and g.get("name")]
        if groups:
            tags["People: ethnic group majority name"] = max(
                groups, key=lambda g: _num(g.get("individuals")) or 0)["name"]

    employment = form.get("seEmployment")
    if isinstance(employment, dict):
        employed = _num(employment.get("employed"))
        tags["People: Employment Status"] = f"{employed:,.0f}" if employed is not None else None
        # Employment-to-population ratio: the three answers cover the working-age population.
        working_age = sum(_num(v) or 0 for v in employment.values())
        if employed is not None and working_age:
            tags["People: employment%"] = f"{employed / working_age * 100:.2f}%"

    livelihood = form.get("seLivelihood")
    if isinstance(livelihood, dict):
        # "the main livelihoods being [X]": the three largest.
        top = dict(sorted(livelihood.items(), key=lambda kv: -(_num(kv[1]) or 0))[:3])
        tags["People: Type of livelihood (Agriculture, Forestry, Fishery)"] = _counts_by_label(top)
    tags["People: Household based on livelihood"] = _counts_by_label(form.get("seHhLivelihood"))
    hh_livelihood = form.get("seHhLivelihood")
    if isinstance(hh_livelihood, dict) and any(_num(v) for v in hh_livelihood.values()):
        top_slug = max(hh_livelihood, key=lambda k: _num(hh_livelihood[k]) or 0)
        tags["People: Dominant Livelihood"] = _LIVELIHOOD_LABELS.get(
            top_slug, top_slug.replace("-", " "))

    # Shares of the households answer. Bare numbers: the template writes "percent" after them.
    households = _num(form.get("seHouseholds"))
    for key, tag, alias in (
            ("seElectricity", "People: electricity%",
             "People: Percentage of Households with Electricity Access"),
            ("seWash", "People: WASH%", "People: Percentage of Households with WASH Access"),
            # The form counts HOUSEHOLDS in poverty / undernourished; the draft's "% of the
            # population" is filled with the household share.
            # `poverty%` / `undernourished%` themselves are the project's TARGETS ("decrease
            # poverty by ..."), not this baseline, so they have no tag here.
            ("sePoverty", None, "People: Percentage of Population in Poverty"),
            ("seUndernourished", None, "People: Percentage of Undernourished Population")):
        count = _num(form.get(key))
        if households and count is not None and count <= households:
            tags[alias] = f"{count / households * 100:.2f}"
            if tag:
                tags[tag] = tags[alias]
    return {k: v for k, v in tags.items() if v is not None}


def _education_totals(form: dict) -> dict:
    """Occurrence-routed by the feasibility converter: primary, secondary, higher education."""
    education = _matrix_totals((form or {}).get("seMatrix"))["education"]
    return {f"education_{level}": (f"{education[level]:,.0f}" if level in education
                                   else "[People: Education Level]")
            for level in ("primary", "secondary", "higher")}


def _people_tags(people: dict) -> dict:
    """Regional analyser figures (6.1-6.3), read from the persisted People sections."""
    demo = people.get("social_demography", {})
    tags = {
        "People: Total Population": (
            f"{demo['total_population']:,.0f}" if isinstance(
                demo.get("total_population"), (int, float)) and demo.get("total_population")
            else None),
        "People: Household population and number of households": demo.get("household_number"),
        "People: Physical Vulnerability": demo.get("physical_vulnerability_level_id"),
        "People: Environmental Vulnerability": demo.get("environmental_vulnerability_level_id"),
        "People: Economic Vulnerability": demo.get("economic_vulnerability_level_id"),
        "People: Social Vulnerability": demo.get("social_vulnerability_level_id"),
    }
    for kind in ("Physical", "Environmental", "Economic", "Social"):
        tags[f"People: {kind} Vulnerability Class"] = tags[f"People: {kind} Vulnerability"]
    male = demo.get("male_population_percentage")
    female = demo.get("female_population_percentage")
    if male is not None and female is not None:
        tags["People: Gender disaggregation (% Male / % Female)"] = (
            f"{male:.1f}% Male / {female:.1f}% Female")
    if demo.get("total_population") and demo.get("household_number") is None:
        # 6.3 ran but has no household count (some countries publish none, e.g. Indonesia).
        tags["People: Household population and number of households"] = (
            "no published household figure")

    by_band: dict = {}
    for row in (demo.get("age_distributions_male") or []) + (
            demo.get("age_distributions_female") or []):
        band = _age_band(row.get("age_group_id")) if isinstance(row, dict) else None
        if band:
            by_band[band] = by_band.get(band, 0) + (_num(row.get("population")) or 0)
    tags["People: Age Group"] = _age_structure(by_band)
    return tags


def _benefit_pillar_counts(benefit: dict) -> dict:
    """Distinct 5.1 benefits per Triple Win pillar, across every pathway -- the template's
    "x Nature / x People / x Climate sub-components scored". Unfilled -> literal bracket text."""
    gb = benefit.get("general_benefit") or {}
    rows = gb.get("benefits") or []  # [{pathway, pillar, benefit}], the 5.1 card's row list
    counts = {}
    for pillar in ("nature", "people", "climate"):
        distinct = {row.get("benefit") for row in rows if row.get("pillar") == pillar}
        counts[f"benefit_{pillar}_count"] = (
            str(len(distinct)) if gb.get("applicable") else "[Potential Benefit: x]")
    return counts


def build_context(analyzer, form: dict | None, user_input: dict | None,
                  extra_tags: dict | None = None, wildlife_catalog: dict | None = None) -> dict:
    """The docxtpl context: `t` lookup, loop lists and condition flags.

    `analyzer` is the session's DataAnalyzer row (may be None); `form` the F03 socio-economic
    payload; `user_input` free overrides keyed by tag text, with or without the `User input: `
    prefix. `extra_tags` is generate-time metadata keyed by EXACT tag text (project title,
    organisation, date -- the route knows these, the analyzer does not); user_input still wins
    where both name the same tag. `wildlife_catalog` is `common.load_wildlife_table`'s dict
    (code -> indicator rows); without it the wildlife indicator table fills only from a saved
    plan.
    """
    si = (analyzer.site_information_json if analyzer else None) or {}
    nature = (analyzer.nature_json if analyzer else None) or {}
    climate = (analyzer.climate_json if analyzer else None) or {}
    people = (analyzer.people_json if analyzer else None) or {}
    threat = (analyzer.threat_json if analyzer else None) or {}
    pathway = ((analyzer.intervention_eligibility_json if analyzer else None) or {})
    benefit = (getattr(analyzer, "benefit_json", None) if analyzer else None) or {}

    # F02-P5 carbon figures. Net (after carbon-risk deductions) when the project ran as an NbS
    # carbon project, else the gross component totals. Missing entirely -> tags stay unfilled.
    def _carbon(net_key, gross_key):
        net = (benefit.get(net_key) or {}).get("net_tco2e")
        if net is not None:
            return net
        gross = benefit.get(gross_key) or {}
        return gross.get("total_tco2e") if gross.get("applicable") else None

    benefit_avoided = _carbon("net_emission_reduction", "avoided_emissions")
    benefit_sequestered = _carbon("net_carbon_removal", "arr_sequestration")
    # 5.6's combined Net ERRs is the headline total when present (buffer taken on the adjusted
    # figure there, so it is NOT the sum of the 5.4/5.5 nets).
    net_errs_total = (benefit.get("net_errs") or {}).get("net_tco2e")

    tags: dict[str, object] = {}
    if net_errs_total is not None:
        tags["Potential Benefit: total carbon stock stored"] = _ha(net_errs_total)
    elif benefit_avoided is not None or benefit_sequestered is not None:
        tags["Potential Benefit: total carbon stock stored"] = _ha(
            (benefit_avoided or 0.0) + (benefit_sequestered or 0.0))
    tags.update(_site_characterisation_tags(si, pathway))
    tags.update(_burned_area_tags(climate))
    tags.update(_climate_tags(climate))
    tags.update(_threat_tags(threat))
    tags.update(_pathway_tags(pathway, threat))
    # "[forest loss area] ha ([rate]% per year) ... lost between 2014-2024": the same 1.5 record
    # as the rate and the period beside it, when the site has one.
    if isinstance(si.get("historical_deforestation_total_area"), (int, float)):
        tags["Site Characterisation: forest loss area"] = _ha(
            si.get("historical_deforestation_total_area"))
    tags.update(_nature_tags(nature))
    tags.update(_people_tags(people))
    tags.update(_form_tags(form or {}))

    # Generate-time metadata, keyed by exact tag text. Before user_input so a typed value wins.
    for key, value in (extra_tags or {}).items():
        if value not in (None, ""):
            tags[str(key)] = value

    for key, value in (user_input or {}).items():
        if value in (None, ""):
            continue
        key = _norm(str(key))
        # Bare keys fill `[User input: <key>]`; a full "Category: name" key overrides any tag.
        tags[key if ": " in key else f"User input: {key}"] = value

    named = [c for c in si.get("land_cover_class", [])
             if isinstance(c, dict) and c.get("id") != "0"]
    land_cover_rest = [
        {"name": c.get("name"), "area": _ha(c.get("area")), "pct": _pct(c.get("percentage"))}
        for c in named[3:]
    ]

    # Per-ecosystem blocks for the Monitoring Plan tables (see convert.MONITORING_OCCURRENCES):
    # always exactly 3 entries in the pathway card order Forest, Mangrove, Peatland.
    #
    # Activities and indicator rows come from the F05 monitoring form when it was saved
    # (`form.mpPlan`, the frontend's collectPlan shape: ecos[].activities[].{name, pw, groups[]
    # .{benefit, cat, items[].{label, source, freq, unit?}}}). Without a plan, the pathway's
    # AVAILABLE activity list per intervention stands in and the indicator tables stay empty;
    # a missing pathway run leaves literal bracket text, same as any unfilled tag.
    plan_ecos = {}
    for eco in ((form or {}).get("mpPlan") or {}).get("ecos") or []:
        if isinstance(eco, dict):
            plan_ecos[str(eco.get("id") or eco.get("name") or "").lower()] = eco

    # Pathway-screen choices, persisted with the benefit run: {forest|mangrove|peatland:
    # {protect|manage|restore: bool, activities: [activity ids]}}. Used when the F05 plan has
    # not been saved yet -- the plan is the richer, later source and wins. The streaming
    # endpoint persists them under its `assumptions` line; the flat key is the older shape.
    selections = ((benefit.get("assumptions") or {}).get("selections")
                  or benefit.get("selections") or {})

    ecos = []
    all_chosen: list = []   # distinct chosen activities across every ecosystem, template order
    cards = {e.get("label"): e for e in pathway.get("ecosystems", []) if isinstance(e, dict)}
    for label, plan_key in (("Forest", "forest"), ("Mangrove", "mangrove"),
                            ("Peatland", "peatland")):
        card = cards.get(label) or {}
        interventions = {i.get("intervention"): i for i in card.get("interventions", [])}
        plan = plan_ecos.get(plan_key) or {}
        plan_activities = [a for a in plan.get("activities", []) if isinstance(a, dict)]

        entry = {"label": label}
        names: list = []
        for name in ("Protect", "Manage", "Restore"):
            intervention = interventions.get(name) or {}
            entry[f"{name.lower()}_ha"] = (
                _ha(intervention.get("area_ha"))
                or "[NbS Pathway: hectare area eligible to " + name.lower() + "]")
            chosen = [a.get("name") for a in plan_activities
                      if str(a.get("pw", "")).upper() == name.upper() and a.get("name")]
            available_entries = [a for a in intervention.get("activities", [])
                                 if a.get("activity")]
            available = [a.get("activity") for a in available_entries]
            if not chosen:
                selection = selections.get(plan_key) or {}
                if selection.get(name.lower()):
                    ids = {str(i) for i in (selection.get("activities") or [])}
                    chosen = [a["activity"] for a in available_entries
                              if not ids or str(a.get("activity_id")) in ids]
            # Available list only for runs that saved no choices at all; otherwise an untoggled
            # pathway would list its activities as chosen.
            acts = chosen or ([] if (plan_ecos or selections) else available)
            entry[f"activities_{name.lower()}"] = _join(acts) or "[NbS Pathway: Chosen NbS Activities]"
            names.extend(a for a in acts if a not in names)
        entry["activities_all"] = _join(names) or "[NbS Pathway: Chosen NbS Activities]"
        all_chosen.extend(n for n in names if n not in all_chosen)

        entry["indicator_rows"] = [
            {
                "category": group.get("cat") or "",
                "benefit": group.get("benefit") or "",
                "indicator": item.get("label") or "",
                "unit": item.get("unit") or "",
                "freq": item.get("freq") or "",
                "source": item.get("source") or "",
            }
            for activity in plan_activities
            for group in activity.get("groups", []) if isinstance(group, dict)
            for item in group.get("items", []) if isinstance(item, dict)
        ]
        ecos.append(entry)

    # Wildlife conservation block (4.4). Activities: the saved F05 plan's (`mpPlan.wildlife
    # .activities[]`, same shape as an ecosystem's) when it has any, else the pathway-screen
    # picks. Indicator rows: the plan's, else every catalogue indicator of the picked codes --
    # codes share activities, so rows are de-duplicated on (benefit, indicator).
    site_wildlife = wildlife_actions(pathway, selections)
    picked_wildlife = [a for a in site_wildlife if a["selected"]]
    plan_wildlife = [a for a in ((((form or {}).get("mpPlan") or {}).get("wildlife") or {})
                                 .get("activities") or []) if isinstance(a, dict)]
    if plan_wildlife:
        wildlife_names = [a.get("name") for a in plan_wildlife]
        wildlife_rows = [
            {"benefit": group.get("benefit") or "", "indicator": item.get("label") or "",
             "unit": item.get("unit") or "", "freq": item.get("freq") or "",
             "source": item.get("source") or ""}
            for a in plan_wildlife
            for group in a.get("groups", []) if isinstance(group, dict)
            for item in group.get("items", []) if isinstance(item, dict)]
    else:
        # Runs stored before 4.4 carried the sentence only have the action name.
        wildlife_names = [a["conservation_activity"] or a["conservation_action"]
                          for a in picked_wildlife]
        wildlife_rows = [
            {"benefit": row["benefit"], "indicator": row["indicator"], "unit": row["unit"],
             "freq": row["frequency"], "source": row["method"]}
            for a in picked_wildlife
            for row in ((wildlife_catalog or {}).get(a["code"]) or {}).get("indicators", ())]
    seen_rows: set = set()
    wildlife_rows = [r for r in wildlife_rows
                     if (r["benefit"], r["indicator"]) not in seen_rows
                     and not seen_rows.add((r["benefit"], r["indicator"]))]
    tags["NbS Pathway: Chosen Wildlife Conservation Activities"] = _sentences(wildlife_names)
    tags["NbS Pathway: List of Wildlife Conservation Activities"] = _sentences(
        a["conservation_activity"] or a["conservation_action"] for a in site_wildlife)
    tags["NbS Pathway: Wildlife Conservation Activities"] = _sentences(wildlife_names)

    species_rows = [
        {"taxon_class": s.get("taxon_class"), "scientific_name": s.get("scientific_name"),
         "redlist_category": s.get("redlist_category"),
         "aoh": (f"{_pct(s.get('percentage_aoi'))}%" if _pct(s.get("percentage_aoi")) else "")}
        for s in nature.get("species_list", []) if isinstance(s, dict)
    ]

    # Flat pathway/benefit tags that need the resolved ecosystem blocks or the run's inputs --
    # which is why `t`'s lookup is built down here, after everything that writes a tag.
    if all_chosen:
        tags["NbS Pathway: Chosen NbS Activities"] = _join(all_chosen)
        tags["NbS Pathway: x NbS Activities"] = f"{len(all_chosen)} NbS activities"
        tags["Potential Benefit: number of NbS activities"] = len(all_chosen)
    chosen_pathways = [pw for pw in ("Protect", "Manage", "Restore")
                       if any((selections.get(key) or {}).get(pw.lower())
                              for key in ("forest", "mangrove", "peatland"))]
    if not chosen_pathways:
        chosen_pathways = [pw for pw in ("Protect", "Manage", "Restore") if pw in (
            (benefit.get("general_benefit") or {}).get("pathways_present") or [])]
    tags["NbS Pathway: Protect / Manage / Restore"] = _join(chosen_pathways, " + ")
    # The ecosystems the user toggled a pathway on; before any choice, the dominant one.
    chosen_ecosystems = [name for key, name in (("forest", "Dryland forest"),
                                                ("mangrove", "Mangrove"), ("peatland", "Peatland"))
                         if any((selections.get(key) or {}).get(pw) for pw in
                                ("protect", "manage", "restore"))]
    tags["NbS Pathway: selected ecosystem(s) (Dryland forest / Mangrove / Peatland)"] = (
        _join(chosen_ecosystems, " / ") or tags.get("Threat: Forest / Mangrove / Peatland"))
    run_duration = ((benefit.get("assumptions") or {}).get("duration_years")
                    or (pathway.get("duration_years") or {}).get("default"))
    if run_duration:
        tags["NbS Pathway: x duration"] = f"{run_duration} years"
        # Same figure as "x duration", so the document never quotes two durations.
        tags["NbS Pathway: Duration of protection (10–40 years, default 30)"] = (
            f"{run_duration} years")
        tags["NbS Pathway: Duration of intervention (10–70 years, default 30)"] = (
            f"{run_duration} years")

    # Benefit figures the monitoring summary quotes. Gross = before carbon-risk deductions.
    gross = [(benefit.get(key) or {}).get("total_tco2e") for key in
             ("avoided_emissions", "arr_sequestration") if (benefit.get(key) or {}).get("applicable")]
    if any(g is not None for g in gross):
        gross_total = sum(g or 0.0 for g in gross)
        tags["Potential Benefit: gross ERR (tCO₂e)"] = _ha(gross_total)
        leakage = ((benefit.get("assumptions") or {}).get("carbon_risk")
                   or pathway.get("carbon_risk") or {}).get("leakage_percentage")
        if isinstance(leakage, (int, float)):
            tags["NbS Pathway: leakage deduction (%)"] = f"{leakage:g}"
            tags["Potential Benefit: leakage deduction (tCO₂e)"] = _ha(
                gross_total * leakage / 100)
    for key, tag in (("avoided_emissions", "Potential Benefit: avoided emissions (tCO₂e)"),
                     ("arr_sequestration", "Potential Benefit: carbon sequestration (tCO₂e)")):
        if (benefit.get(key) or {}).get("applicable"):
            tags[tag] = _ha((benefit.get(key) or {}).get("total_tco2e"))
    connectivity = benefit.get("ecological_connectivity") or {}
    if connectivity.get("applicable"):
        tags["Potential Benefit: Maintenance of Ecological Connectivity (hectare)"] = _ha(
            connectivity.get("habitat_ha_total"))
    habitat_loss = benefit.get("habitat_loss_avoided") or {}
    if habitat_loss.get("applicable"):
        tags["Potential Benefit: avoided_loss_ha"] = _ha(habitat_loss.get("habitat_loss_avoided_ha"))

    # The 2026-11-30 cover page writes these without their "User input: " category.
    for bare in ("DD-Month-Year", "Name of Organisation/Institution/Entitiy", "Physical Address",
                 "Telephone", "Email", "Website"):
        if tags.get(f"User input: {bare}") not in (None, ""):
            tags.setdefault(bare, tags[f"User input: {bare}"])

    lookup = {_norm(k): v for k, v in tags.items() if v is not None}

    def t(tag_text: str) -> str:
        value = lookup.get(_norm(tag_text))
        # Unescaped: the render autoescapes, and tag_text arrives XML-escaped ("IP&amp;LC").
        return str(value) if value is not None else f"[{html.unescape(tag_text)}]"

    return {
        "t": t,
        # Every filled tag -> value, for flat exports (GET /documents/csv).
        "tags": lookup,
        "land_cover_rest": land_cover_rest,
        "species_rows": species_rows,
        "keystone_present": bool(nature.get("key_species")),
        "charismatic_present": bool(nature.get("key_species")),
        "over_90_present": bool((nature.get("over_90_species") or {}).get("count")),
        "carbon_project": bool((benefit.get("assumptions") or {}).get("carbon_project")),
        # Occurrence-routed by the feasibility converter (see convert.FEASIBILITY_OCCURRENCES).
        **{f"eco_type{i + 1}": (name or "[Site Characterisation: ecosystem type]")
           for i, name in enumerate(([e.get("name") for e in sorted(
               (e for e in si.get("ecosystems", []) if isinstance(e, dict)
                and e.get("name") != "Other/Unclassified" and (e.get("area") or 0) > 0),
               key=lambda e: -(e.get("area") or 0))] + [None] * 3)[:3])},
        "threat_loss_ha": lookup.get("Threat: X (loss)", "[Threat: X]"),
        "threat_disturbed_ha": lookup.get("Threat: X (disturbed)", "[Threat: X]"),
        # Flat names, not a subscripted list: the converter's expressions must stay bracket-free
        # (see convert._eco_field).
        "eco0": ecos[0],
        "eco1": ecos[1],
        "eco2": ecos[2],
        "wild": {"indicator_rows": wildlife_rows},
        # "Over [duration] years": the bare number, where the tag itself reads "30 years".
        "duration_number": (str(run_duration) if run_duration else
                            "[NbS Pathway: Duration of intervention (10–70 years, default 30)]"),
        # Occurrence-routed by the feasibility converter: odd `X tonnes` = avoided, even =
        # sequestered. Unfilled -> the literal bracket text, same as any other tag.
        "benefit_avoided_tco2e": (
            _ha(benefit_avoided) if benefit_avoided is not None
            else "[Potential Benefit: X tonnes]"),
        "benefit_sequestered_tco2e": (
            _ha(benefit_sequestered) if benefit_sequestered is not None
            else "[Potential Benefit: X tonnes]"),
        **_benefit_pillar_counts(benefit),
        **_education_totals(form),
    }


if __name__ == "__main__":
    # Self-check of the form mappings, no app needed:
    #     python application/utils/document_generator/v3/context.py
    _matrix = {a: {e: {"male": 100, "female": 80, "other": 2}
                   for e in ("primary", "secondary", "higher")}
               for a in ("0-14", "15-44", "45-beyond")}
    _ctx = build_context(None, {
        "seMatrix": _matrix, "seHouseholds": "777", "seElectricity": "701", "seWash": "900",
        "seEmployment": {"employed": 611, "unemployed": 122, "economically-inactive": 233},
        "seIplc": [{"name": "Sundanese", "individuals": 555}],
        "seHhLivelihood": {"other": 44, "forestry-nbs": 42, "fishery-aquaculture": 0},
    }, None)
    t = _ctx["t"]
    assert t("People: Gender disaggregation within Project Area (% Male / % Female / % Other)") \
        == "54.9% Male / 44.0% Female / 1.1% Other"
    assert t("People: Age Group Within Project Area") \
        == "0–14: 546 (33.3%), 15–44: 546 (33.3%), 45+: 546 (33.3%)"
    assert t("People: employment%") == "63.25%" and t("People: Employment Status") == "611"
    assert t("People: IP&amp;LC or Ethnicity Identification") == "Sundanese"
    assert t("People: Household based on livelihood") \
        == "other (44 households), forestry/NbS (42 households)"
    assert t("People: electricity%") == "90.22"
    assert t("People: WASH%") == "[People: WASH%]"  # more WASH households than households
    assert _ctx["education_primary"] == "546"
    assert build_context(None, None, None)["education_higher"] == "[People: Education Level]"
    # Manage-only run: untoggled Protect must not be listed as chosen.
    _card = {"label": "Forest", "interventions": [
        {"intervention": "Protect", "area_ha": 1.0, "activities": [{"activity_id": "1", "activity": "P1"}]},
        {"intervention": "Manage", "area_ha": 1.0, "activities": [{"activity_id": "2", "activity": "M1"}]}]}
    _an = type("A", (), {"site_information_json": {}, "nature_json": {}, "climate_json": {},
                         "people_json": {}, "threat_json": {},
                         "intervention_eligibility_json": {"ecosystems": [_card]},
                         "benefit_json": {"assumptions": {"selections": {"forest": {
                             "protect": False, "manage": True, "restore": False,
                             "activities": []}}}}})()
    _c = build_context(_an, None, None)
    assert _c["eco0"]["activities_all"] == "M1", _c["eco0"]["activities_all"]
    assert _c["t"]("NbS Pathway: Protect / Manage / Restore") == "Manage"
    assert _c["t"]("NbS Pathway: selected ecosystem(s) (Dryland forest / Mangrove / Peatland)") \
        == "Dryland forest"
    # Wildlife: only the ticked code is "chosen"; its indicators come from the catalogue.
    _an.intervention_eligibility_json["conservation_actions"] = {"actions": [
        {"code": "1.1", "conservation_action": "Site/area protection",
         "conservation_activity": "Protect habitat."},
        {"code": "2.1", "conservation_action": "Site/area management",
         "conservation_activity": "Manage the area."}]}
    _an.benefit_json["assumptions"]["selections"]["wildlife"] = {"activities": ["2.1"]}
    _row = {"benefit": "B", "indicator": "I", "unit": "ha", "frequency": "Annually", "method": "M"}
    _c = build_context(_an, None, None, wildlife_catalog={"2.1": {"indicators": (_row, _row)}})
    assert _c["t"]("NbS Pathway: Chosen Wildlife Conservation Activities") == "Manage the area"
    assert _c["t"]("NbS Pathway: List of Wildlife Conservation Activities") \
        == "Protect habitat; Manage the area"
    assert _c["wild"]["indicator_rows"] == [
        {"benefit": "B", "indicator": "I", "unit": "ha", "freq": "Annually", "source": "M"}]
    assert [a["selected"] for a in wildlife_actions(
        _an.intervention_eligibility_json, _an.benefit_json["assumptions"]["selections"])] \
        == [False, True]
    assert _c["eco0"]["activities_all"] == "M1"   # a wildlife entry never reads as an ecosystem
    print("context self-check ok")
