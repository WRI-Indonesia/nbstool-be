# application/utils/document_generator/v3/convert.py
#
# Turn the doc team's bracket-tagged draft into a docxtpl (jinja) template.
#
# The doc team authors and iterates the template in Word using human-readable placeholders:
#     [Site Characterisation: elevation class]   [User input: Project Proponent]
# Jinja tags do not survive Word editing (run splitting, smart quotes), so the bracket file stays
# the AUTHORING format and this converter is re-run per template revision:
#
#     python -m application.utils.document_generator.v3.convert \
#         "assets/Feasibility Study_Template Draft.docx" assets/feasibility_v3_template.docx
#
# What it does:
#   1. Every `[...]` placeholder becomes `{{ t("...") }}` -- one lookup function, no per-tag
#      variable names. The context's `t()` returns the mapped value or the literal bracket text,
#      so an unmapped or unfilled tag stays visible in the output for manual fill.
#   2. The land-cover "rows repeat for each remaining class" row and the species annex row become
#      `{%tr for %}` loops (see LOOP_ROWS).
#   3. `[only if X] ... [/only if X]` spans become `{% if %} ... {% endif %}`.
#
# Conversion is RUN-AWARE: only the runs a bracket actually spans are merged, so colored or
# otherwise formatted text around a placeholder keeps its own runs and formatting, and the
# replacement inherits the placeholder run's formatting (the first cut collapsed each bracketed
# paragraph into its first run, which flattened every colour in it to run 1's -- doc team
# noticed).
#
# The draft's own "Data Tag Reference" table (an authoring aid listing every tag) is DROPPED
# from the generated template (team decision 2026-08-31), together with its heading paragraph.
# It is removed BEFORE conversion, so occurrence numbering never sees its rows.

from __future__ import annotations

import re
import sys
from copy import deepcopy

from docx import Document
from docx.oxml.ns import qn

BRACKET = re.compile(r"\[([^\[\]]+)\]")
ONLY_IF = re.compile(r"\[only if ([^\[\]]+?)\]")
END_ONLY_IF = re.compile(r"\[/only if[^\[\]]*\]")   # the 2026-11-30 draft closes with a bare one

# Conditions used by [only if ...] spans -> context flag names.
CONDITIONS = {
    "keystone species present": "keystone_present",
    "charismatic species recorded": "charismatic_present",
    "any species has >90% habitat overlap": "over_90_present",
    "carbon project option = Yes": "carbon_project",
}

# Repeating table rows. A row whose text contains `marker` is turned into a loop over `var`:
# a `{%tr for %}` row above, `{%tr endfor %}` below, and each `[tag]` cell replaced by the
# matching jinja expression. Sibling paragraphs saying "(rows repeat...)" are dropped.
LOOP_ROWS = [
    {
        "marker": "n land cover class",
        "var": "land_cover_rest",
        "cells": {
            "n land cover class": "{{ r.name }}",
            "n land cover class area (ha)": "{{ r.area }}",
            "n land cover class area (% of AOI)": "{{ r.pct }}",
        },
        # The "No" column of the repeated row counts on from the three fixed rows.
        "literal": {"..": "{{ loop.index + 3 }}"},
    },
    {
        "marker": "Species taxonomic class",
        "var": "species_rows",
        "cells": {
            "Species taxonomic class": "{{ r.taxon_class }}",
            "Scientific name": "{{ r.scientific_name }}",
            "Species IUCN Red List Category": "{{ r.redlist_category }}",
            "AoH Threshold": "{{ r.aoh }}",
        },
        "literal": {"[n]": "{{ loop.index }}"},
    },
]

REPEAT_NOTE = "(rows repeat"


_WS = re.compile(r"\s+")


def _norm(tag: str) -> str:
    return _WS.sub(" ", tag).strip()


def _to_jinja(text: str, counters: dict | None = None, occurrences: dict | None = None) -> str:
    """Bracket placeholders in one text blob -> jinja, conditionals first.

    `occurrences` maps a normalised tag to `fn(n) -> jinja expression or None`, where `n` is the
    tag's 1-based occurrence number in DOCUMENT ORDER (tracked in `counters`, shared across the
    whole document). The Monitoring Plan repeats the same tag text once per ecosystem block, so
    only the position can say which ecosystem a given occurrence belongs to. None falls back to
    the generic `t()` lookup.
    """

    def _cond(match):
        flag = CONDITIONS.get(match.group(1).strip())
        # An unknown condition stays literal, visible in the output rather than silently eaten.
        # `-%}` eats the one space the author typed after the marker.
        return "{%% if %s -%%}" % flag if flag else match.group(0)

    def _tag(match):
        tag = match.group(1)
        key = _norm(tag)
        if occurrences is not None and key in occurrences:
            counters[key] = counters.get(key, 0) + 1
            expr = occurrences[key](counters[key])
            if expr is not None:
                return "{{ %s }}" % expr
        # Escape quotes inside the tag text so the jinja string literal survives.
        return '{{ t("%s") }}' % tag.replace('"', '\\"')

    text = ONLY_IF.sub(_cond, text)
    text = END_ONLY_IF.sub("{% endif -%}", text)
    return BRACKET.sub(_tag, text)


def _rewrite_paragraph(paragraph, new_text: str) -> None:
    """Put `new_text` into the paragraph's first run and drop the rest.

    Used where the WHOLE cell content is replaced (loop rows, injected control rows), so there
    is no surrounding formatting to keep.
    """
    if not paragraph.runs:
        if new_text:
            paragraph.add_run(new_text)
        return
    paragraph.runs[0].text = new_text
    for run in paragraph.runs[1:]:
        run._element.getparent().remove(run._element)


# One bracket token, [only if ...] and [/only if ...] included -- they are brackets too.
_TOKEN = re.compile(r"\[[^\[\]]+\]")


def _convert_paragraph(paragraph, counters=None, occurrences=None) -> None:
    """Convert one paragraph's brackets RUN-AWARE.

    Word splits a placeholder across runs at will, so each bracket's span of runs is merged into
    the run where it starts -- which guarantees the jinja tag is never split AND that the
    replacement keeps the placeholder run's own formatting. Runs outside a bracket are left
    untouched, so surrounding coloured or styled text survives conversion. Left-to-right order
    keeps the occurrence counters in document order.
    """
    scan_from = 0
    while True:
        runs = paragraph.runs
        text = "".join(run.text or "" for run in runs)
        match = _TOKEN.search(text, scan_from)
        if not match:
            return
        replacement = _to_jinja(match.group(0), counters, occurrences)
        start, end = match.span()
        if replacement == match.group(0):
            # An unknown [only if ...] condition stays literal by design; step past it.
            scan_from = end
            continue
        scan_from = start + len(replacement)

        bounds = []
        position = 0
        for run in runs:
            length = len(run.text or "")
            bounds.append((position, position + length))
            position += length
        first = next(i for i, (a, b) in enumerate(bounds) if a <= start < b)
        last = next(i for i, (a, b) in enumerate(bounds) if a < end <= b)

        prefix = (runs[first].text or "")[:start - bounds[first][0]]
        suffix = (runs[last].text or "")[end - bounds[last][0]:]
        if first == last:
            runs[first].text = prefix + replacement + suffix
        else:
            runs[first].text = prefix + replacement
            runs[last].text = suffix
            for run in runs[first + 1:last]:
                run.text = ""


def _convert_paragraphs(paragraphs, counters=None, occurrences=None) -> None:
    for paragraph in paragraphs:
        if "[" in paragraph.text or "]" in paragraph.text:
            _convert_paragraph(paragraph, counters, occurrences)


def _iter_cell_paragraphs(table):
    """Cell paragraphs in reading order: rows top to bottom, cells left to right.

    A merged cell appears once per grid slot, so its paragraphs can be yielded more than once.
    That is safe -- including for the occurrence counters -- because conversion strips every
    bracket on the first visit and `_convert_paragraphs` skips bracket-free text.
    """
    for row in table.rows:
        for cell in row.cells:
            yield from cell.paragraphs
            for nested in cell.tables:
                yield from _iter_cell_paragraphs(nested)


_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

REFERENCE_TABLE_HEADER = "DATA TAG"
REFERENCE_HEADING = "Data Tag Reference"
LEGEND_START = "Placeholder key"


def _accept_revisions(doc) -> int:
    """Accept every tracked change in the body, as Word's "Accept All" does.

    python-docx does not see text inside a tracked insertion and still sees tracked deletions'
    leftovers around them, so a draft saved with unaccepted changes converts the OLD wording and
    leaves the new brackets unconverted (the 2026-11-30 draft had seven of each). Insertions are
    unwrapped, deletions removed. Returns how many were handled."""
    body = doc.element.body
    handled = 0
    for tag in ("ins", "moveTo"):
        for el in list(body.iter(f"{_NS}{tag}")):
            parent = el.getparent()
            for child in list(el):
                el.addprevious(child)
            parent.remove(el)
            handled += 1
    for tag in ("del", "moveFrom"):
        for el in list(body.iter(f"{_NS}{tag}")):
            el.getparent().remove(el)
            handled += 1
    return handled


def _drop_reference_table(doc) -> bool:
    """Delete the draft's authoring page: placeholder legend, Data Tag Reference heading + table.

    The page is the doc team's authoring aid (tag key, sources, every tag and where it appears),
    not document content -- team decision 2026-08-31 (table), 2026-10-06 (legend + its page
    break; the section break after it already starts Summary on a new page). Must run BEFORE
    conversion: with it gone, occurrence numbering starts at the first REAL use of a tag, which
    is what the FEASIBILITY_OCCURRENCES rules assume.
    """
    for paragraph in list(doc.paragraphs):
        if paragraph.text.strip().startswith(LEGEND_START):
            el = paragraph._element
            prev = el.getprevious()
            if prev is not None and any(br.get(qn("w:type")) == "page" for br in prev.iter(f"{_NS}br")) \
                    and not "".join(prev.itertext()).strip():
                prev.getparent().remove(prev)
            # legend paragraphs run up to the reference heading (removed below) or the section break
            while el is not None and REFERENCE_HEADING.lower() not in "".join(el.itertext()).lower() \
                    and el.find(f".//{_NS}sectPr") is None:
                nxt = el.getnext()
                el.getparent().remove(el)
                el = nxt
    dropped = False
    for table in list(doc.tables):
        if table.rows and REFERENCE_TABLE_HEADER in table.rows[0].cells[0].text.upper():
            table._tbl.getparent().remove(table._tbl)
            dropped = True
    for paragraph in list(doc.paragraphs):
        if REFERENCE_HEADING.lower() in paragraph.text.lower():
            paragraph._element.getparent().remove(paragraph._element)
    return dropped


def _control_row(template_row):
    """A copy of `template_row` with every run removed, ready to hold one control tag."""
    tr = deepcopy(template_row._tr)
    for p in tr.findall(f".//{_NS}p"):
        for r in p.findall(f"{_NS}r"):
            p.remove(r)
    return tr


def _set_row_cell_texts(row, mapping: dict[str, str], literal: dict[str, str]) -> None:
    for cell in row.cells:
        for paragraph in cell.paragraphs:
            text = paragraph.text
            stripped = text.strip()
            if stripped in literal:
                _rewrite_paragraph(paragraph, literal[stripped])
                continue
            if REPEAT_NOTE in text:
                _rewrite_paragraph(paragraph, "")
                continue
            match = BRACKET.search(text)
            if match:
                tag = match.group(1)
                for key, expr in mapping.items():
                    if tag.endswith(key):
                        _rewrite_paragraph(paragraph, expr)
                        break


def _convert_loop_rows(table) -> bool:
    """Wrap this table's marker row in a {%tr%} loop, if it has one. True when converted."""
    converted = False
    for spec in LOOP_ROWS:
        for row in table.rows:
            if spec["marker"] in row.cells[0].text or any(
                    spec["marker"] in cell.text for cell in row.cells):
                _set_row_cell_texts(row, spec["cells"], spec.get("literal", {}))

                open_tr = _control_row(row)
                row._tr.addprevious(open_tr)
                _first_paragraph_text(open_tr, "{%%tr for r in %s %%}" % spec["var"])

                close_tr = _control_row(row)
                row._tr.addnext(close_tr)
                _first_paragraph_text(close_tr, "{%tr endfor %}")

                converted = True
                break
    return converted


def _first_paragraph_text(tr, text: str) -> None:
    p = tr.find(f".//{_NS}p")
    r = p.makeelement(f"{_NS}r", {})
    t = p.makeelement(f"{_NS}t", {})
    t.text = text
    r.append(t)
    p.append(r)


# The Monitoring Plan's ecosystem tables repeat identical tags once per ecosystem block, so
# each occurrence is routed by position into the `ecos` context list (3 entries, pathway card
# order: Forest, Mangrove, Peatland). Occurrence numbers are DOCUMENT ORDER, template-wide:
# occurrence 1 of each tag sits in the "Project Activity Type & Land Area" paragraph and stays
# generic; the tables follow. Re-derive these rules if the doc team restructures the template.
# Expressions must stay BRACKET-FREE (`eco0.label`, never `ecos[0].label`): a merged table cell
# is visited once per grid slot, and a revisit re-converts any text still containing `[`, which
# would wrap the index of a subscripted expression in a nested tag.
# RE-DERIVED FOR THE 2026-11-28 DRAFT: the Summary now quotes the eligible areas and the chosen
# activities too, so those tags have TWO prose occurrences before the tables, and the ecosystem
# label is no longer in the prose at all.
def _eco_field(field, prose=2):
    #  n <= prose: prose paragraphs -> generic. Then two tables x 3 blocks -> (n-prose-1) % 3.
    return lambda n: None if n <= prose else "eco%d.%s" % ((n - prose - 1) % 3, field)


def _chosen_activities(n):
    # n in 1..2: prose (Summary, Project Activity Type). n in 3..11: Selected Activities table,
    # 3 blocks x Protect/Manage/Restore. n in 12..14: Monitoring Indicators, one per ecosystem,
    # all interventions merged.
    if n <= 2:
        return None
    if n <= 11:
        intervention = ("protect", "manage", "restore")[(n - 3) % 3]
        return "eco%d.activities_%s" % ((n - 3) // 3, intervention)
    return "eco%d.activities_all" % (n - 12)


# The feasibility template repeats `[Potential Benefit: X tonnes]` in avoided/sequestered pairs
# ("X tonnes avoided ... X tonnes sequestered", twice: Net Carbon Removal Estimates and Technical
# Feasibility). The Data Tag Reference table -- whose row used to be occurrence 1 -- is dropped
# before conversion, so numbering starts at the first real pair: odd occurrences are the avoided
# figure and even ones the sequestered figure.
FEASIBILITY_OCCURRENCES = {
    "Potential Benefit: X tonnes": lambda n: (
        "benefit_avoided_tco2e" if n % 2 == 1 else "benefit_sequestered_tco2e"),
    # "x Nature sub-components, x People sub-components and x Climate sub-components scored".
    "Potential Benefit: x": lambda n: (
        ("benefit_nature_count", "benefit_people_count",
         "benefit_climate_count")[(n - 1) % 3]),
    # "[X] individuals attending primary education, [X] ... secondary ... and [X] ... higher".
    "People: Education Level": lambda n: (
        ("education_primary", "education_secondary", "education_higher")[(n - 1) % 3]),
    # 2026-11-30 draft. "The project zone currently supports [ecosystem type]" (1st, generic),
    # then "consisting primarily of [..], [..], and [..]": the ecosystems by area.
    "Site Characterisation: ecosystem type": lambda n: (
        None if n == 1 else "eco_type%d" % (n - 1) if n <= 4 else None),
    # "area lost [X] ha of forest cover / experienced [X] ha of disturbance".
    "Threat: X": lambda n: ("threat_loss_ha", "threat_disturbed_ha")[(n - 1) % 2],
    # "Over [D] years" / "the [D]-year intervention period" want the bare number; only the 2nd
    # use ("over a protection duration of [D] .") reads the tag's own "30 years".
    "NbS Pathway: Duration of intervention (10\u201370 years, default 30)": (
        lambda n: None if n == 2 else "duration_number"),
}

MONITORING_OCCURRENCES = {
    "Threat: Forest / Mangrove / Peatland": _eco_field("label", prose=0),
    # "Over [duration] years" in the Summary wants the bare number; the second use ("over a
    # protection duration of [duration]") reads the tag's own "30 years".
    "NbS Pathway: Duration of intervention (10–70 years, default 30)": (
        lambda n: "duration_number" if n == 1 else None),
    "NbS Pathway: hectare area eligible to protect": _eco_field("protect_ha"),
    "NbS Pathway: hectare area eligible to manage": _eco_field("manage_ha"),
    "NbS Pathway: hectare area eligible to restore": _eco_field("restore_ha"),
    "NbS Pathway: Chosen NbS Activities": _chosen_activities,
}

# The "Monitoring Indicators, Methods and Frequency" tables are header-only in the draft -- no
# data row and no tags -- so a loop row is INJECTED per table. The three tables appear in
# ecosystem order (Dryland, Mangrove, Peatland), matching eco0..eco2. Column order mirrors the
# draft's header: Benefit Category | Benefit | Indicators | Unit | frequency | Methodology.
INDICATOR_HEADER = "Benefit Category"
INDICATOR_COLUMNS = ("category", "benefit", "indicator", "unit", "freq", "source")


# The "Wildlife Conservation Activities" indicator table (2026-11-28 draft) has no Benefit
# Category column: Benefit | Indicators | Unit | frequency | Methodology. It is found by its
# first header cell and fed from `wild.indicator_rows`.
WILDLIFE_HEADER = ("Benefit", "Indicators")
WILDLIFE_COLUMNS = ("benefit", "indicator", "unit", "freq", "source")


def _inject_indicator_rows(doc) -> int:
    """Append `{%tr for i in ecoN.indicator_rows %}` + data row + endfor to each indicator
    table, in document order (and the same over `wild.indicator_rows` for the wildlife table).
    Returns how many tables were wired."""
    count = 0
    wired = 0
    for table in doc.tables:
        # The header row that names the columns is the one containing INDICATOR_HEADER (it may
        # sit below a title row); clone it as the shape template so the injected row inherits
        # the table's grid and formatting.
        template_row = next((r for r in table.rows
                             if any(INDICATOR_HEADER in c.text for c in r.cells)), None)
        columns, source = INDICATOR_COLUMNS, "eco%d.indicator_rows" % count
        if template_row is None:
            template_row = next((r for r in table.rows if tuple(
                c.text.strip() for c in r.cells[:2]) == WILDLIFE_HEADER), None)
            columns, source = WILDLIFE_COLUMNS, "wild.indicator_rows"
        else:
            count += 1
        if template_row is None:
            continue
        wired += 1

        # The data row takes its SHAPE from the draft's own empty body rows under the header,
        # not from the header: a header clone carries the header's shading and bold into every
        # indicator row. Those empty rows are the placeholders the loop replaces, so they go.
        blanks = [r for r in table.rows
                  if r._tr is not template_row._tr and not "".join(r._tr.itertext()).strip()]
        data_tr = _control_row(blanks[0] if blanks else template_row)
        template_row._tr.getparent().append(data_tr)
        for blank in blanks:
            blank._tr.getparent().remove(blank._tr)
        for cell_tc, field in zip(data_tr.findall(f"{_NS}tc"), columns):
            p = cell_tc.find(f"{_NS}p")
            r = p.makeelement(f"{_NS}r", {})
            t = p.makeelement(f"{_NS}t", {})
            t.text = "{{ i.%s }}" % field
            r.append(t)
            p.append(r)

        open_tr = _control_row(template_row)
        data_tr.addprevious(open_tr)
        _first_paragraph_text(open_tr, "{%%tr for i in %s %%}" % source)

        close_tr = _control_row(template_row)
        data_tr.addnext(close_tr)
        _first_paragraph_text(close_tr, "{%tr endfor %}")
    return wired


# Figures: the drafts carry a stand-in picture in the paragraph right before each of these
# captions. The picture is swapped for an image variable the generator fills with an InlineImage
# (see __init__._generate); the paragraph keeps its centred alignment. Both drafts have Figure 1,
# only the feasibility one has Figure 2.
FIGURE_VARIABLES = {"Figure 1.": "disturbance_map", "Figure 2.": "boundary_map"}


def _convert_figures(doc) -> None:
    paragraphs = doc.paragraphs
    for i in range(1, len(paragraphs)):
        for caption, variable in FIGURE_VARIABLES.items():
            placeholder = paragraphs[i - 1]
            if (paragraphs[i].text.startswith(caption)
                    and placeholder._p.findall(".//" + qn("w:drawing"))):
                _rewrite_paragraph(placeholder, "{{ " + variable + " }}")


def convert(source_path: str, output_path: str, occurrences: dict | None = None) -> None:
    doc = Document(source_path)
    counters: dict = {}

    # Before anything counts occurrences: the authoring aid is not document content.
    _accept_revisions(doc)
    _drop_reference_table(doc)
    _convert_figures(doc)

    # Body content in DOCUMENT ORDER -- occurrence counting depends on it. Loop rows are wrapped
    # before a table's paragraphs are converted, so the loop cells get their own expressions.
    for block in doc.iter_inner_content():
        if hasattr(block, "rows"):          # a Table
            _convert_loop_rows(block)
            _convert_paragraphs(_iter_cell_paragraphs(block), counters, occurrences)
        else:                               # a Paragraph
            _convert_paragraphs([block], counters, occurrences)

    for section in doc.sections:
        _convert_paragraphs(section.header.paragraphs, counters, occurrences)
        _convert_paragraphs(section.footer.paragraphs, counters, occurrences)

    if occurrences is MONITORING_OCCURRENCES:
        _inject_indicator_rows(doc)

    doc.save(output_path)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "monitoring":
        convert("assets/Monitoring Plan_Template Draft.docx",
                "assets/monitoring_v3_template.docx", MONITORING_OCCURRENCES)
        print("converted: monitoring -> assets/monitoring_v3_template.docx")
    else:
        src = sys.argv[1] if len(sys.argv) > 1 else "assets/Feasibility Study_Template Draft.docx"
        out = sys.argv[2] if len(sys.argv) > 2 else "assets/feasibility_v3_template.docx"
        convert(src, out, FEASIBILITY_OCCURRENCES)
        print(f"converted: {src} -> {out}")
