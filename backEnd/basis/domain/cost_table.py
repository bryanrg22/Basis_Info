"""Unit costs per component label, loaded from a file (EVAL_REPORT section 27, item 6).

Cost segregation prices each component with a published unit cost (the IRS Cost
Segregation Audit Techniques Guide, chapter 4, describes the detailed engineering
approach: quantity takeoffs priced from a cost source such as RSMeans), adjusted to the
placed-in-service year and the location. The static table in :mod:`basis.domain.costs`
had rows for six components; on the live client study 106 of 203 assets were flagged
only because their component had no row.

The engineer's cost source is licensed data (RSMeans line items), so it is not in the
repository: :data:`COST_TABLE_PATH <basis.config.Settings.cost_table_path>` names a JSON
file the deployment provides (a mounted secret or a private bucket object copied to the
worker). Its schema (``schema_version`` 1)::

    {"schema_version": 1, "name": "rsmeans_2020", "base_year": 2020,
     "basis": "...", "rows": {"<component label>": {
        "unit": "EA" | "SF" | "LF" | "SY",   # the takeoff unit the product measures
        "factor": 1,                          # source unit -> takeoff unit (e.g. 0.01 for
                                              # a per-square roofing line priced per SF)
        "material": 247, "labor": 32, "equipment": 0,   # bare costs per source unit
        "total_incl_op": 325,                 # Total Incl O&P per source unit (reference)
        "source_unit": "Ea.", "source": "<book, line, page>",
        "description": "...", "assumption": "..." | null,
        "materials": ["concrete"],            # optional: the materials the line is for
        "variants": [{<a row>, "materials": ["asphalt"]}, ...]}}}   # optional

A row prices the takeoff of its label in its unit: the bare material + labor +
equipment per source unit times ``factor`` (the same basis as the legacy rows), with the
year and location factors of :func:`basis.domain.costs.estimate_cost` applied after.
``total_incl_op`` is kept for the reviewer and is not used. A file that does not parse
or breaks the schema raises :class:`CostTableError` at load, so a worker never starts on
a broken table.

Material (EVAL_REPORT 117). The book prints many items once per material (a driveway in
asphaltic concrete or in 4-inch concrete, siding in vinyl, cedar, aluminum or fibre cement),
and the lines differ by a factor of up to six. A row therefore says which materials its line
is for (``materials``: values of the component vocabulary, :class:`basis.vision.schemas.Material`)
and a label may carry more rows, one per other material (``variants``: each a row with its own
line, source and ``materials``, in the label's takeoff unit). A row with no ``materials`` prices
the label whatever it is made of (an outlet, a refrigerator: the book does not price it by a
material of the vocabulary). :meth:`CostTable.choose` picks the row for a component's label and
material and says how it matched (:data:`MaterialMatch`); what a caller does with a material
the table has no row for is the caller's (:func:`basis.domain.costs.estimate_cost`). No material
is listed twice under one label, and ``unknown`` and ``other`` are never listed: they name no
material.

The vocabulary bounds both sides (:data:`MATERIALS`). A row that lists a word outside it (a
misspelling, ``asphalt shingle``) would match no component and leave every component of the
material it meant unpriced, so the table is refused at load. And a component whose stored
material is outside it (free text an engineer typed before corrections were checked, an older
revision's value) is a material that was **not identified**: it takes the label's row with the
flag, never the "identified, no row" case, which is kept for a material the vocabulary names
and the table does not price.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Any, Final, Literal

from basis.vision.schemas import Material

SCHEMA_VERSION: Final = 1
UNITS: Final = frozenset({"EA", "SF", "LF", "SY"})
# Values of the material vocabulary that name no material: a row never lists them, and a
# component carrying one (or none) is of a material that was not identified.
UNIDENTIFIED: Final = frozenset({"", "unknown", "other"})
# The materials a row may list and a component may be compared by: the component
# vocabulary's values that name a material (module doc, "The vocabulary bounds both sides").
MATERIALS: Final = frozenset(m.value for m in Material) - UNIDENTIFIED
# Between a label and the material of one of its other rows in a row's key: ``driveway@asphalt``.
VARIANT_SEPARATOR: Final = "@"
# How a row was chosen for a component (:meth:`CostTable.choose`):
# ``label``     the label's row is for any material (it lists none);
# ``material``  a row that lists the component's material;
# ``assumed``   the component's material was not identified, so the label's row is offered
#               with the material it assumes;
# ``other``     the component's material is identified and no row of the label lists it: the
#               label's row is offered only so the caller can name what it would have assumed.
MaterialMatch = Literal["label", "material", "assumed", "other"]


class CostTableError(ValueError):
    """The cost table file is missing, unreadable, or breaks the schema."""


@dataclass(frozen=True, slots=True)
class CostRow:
    label: str
    unit: str
    material: Decimal  # per takeoff unit (source cost x factor)
    labor: Decimal
    equipment: Decimal
    total_incl_op: Decimal | None
    source: str
    factor: Decimal = Decimal(1)
    source_unit: str = ""
    description: str = ""
    assumption: str | None = None
    # The materials the row's line is for, as listed (lower case); empty: any material.
    materials: tuple[str, ...] = ()
    # The row's name in the table: the label, or ``<label>@<material>`` for a variant.
    key: str = ""

    @property
    def total(self) -> Decimal:
        return self.material + self.labor + self.equipment


@dataclass(frozen=True, slots=True)
class RowChoice:
    """The row :meth:`CostTable.choose` offers for a component, how it matched, and the
    component's material as compared (None when it was not identified)."""

    row: CostRow
    match: MaterialMatch
    material: str | None


def normalize_material(material: object) -> str | None:
    """A component's material as the table compares it: the vocabulary's value, lower case,
    or None when it is not identified: none given, ``unknown``, ``other``, or a word outside
    the vocabulary (:data:`MATERIALS`; module doc)."""
    if not isinstance(material, str):
        return None
    name = material.strip().lower()
    return name if name in MATERIALS else None


def outside_vocabulary(material: object) -> str | None:
    """The material as written when it is a word the vocabulary does not have (so it was
    compared as not identified), else None: for the text that tells the engineer why."""
    if not isinstance(material, str):
        return None
    written = material.strip()
    name = written.lower()
    return written if name and name not in UNIDENTIFIED and name not in MATERIALS else None


@dataclass(frozen=True, slots=True)
class CostTable:
    name: str
    base_year: int
    rows: dict[str, CostRow] = field(default_factory=dict)
    # The label's other rows, one per other material (module doc, "Material").
    variants: dict[str, tuple[CostRow, ...]] = field(default_factory=dict)

    def row(self, label: str | None) -> CostRow | None:
        """The label's own row, whatever its material."""
        return None if label is None else self.rows.get(label)

    def priced_materials(self, label: str) -> tuple[str, ...]:
        """Every material some row of ``label`` lists, the label's own row first."""
        found = self.rows.get(label)
        if found is None:
            return ()
        return (*found.materials, *(m for v in self.variants.get(label, ()) for m in v.materials))

    def choose(self, label: str | None, material: object = None) -> RowChoice | None:
        """The row that prices ``label`` in ``material`` (module doc, "Material"); None when the
        table has no row for the label at all."""
        found = self.row(label)
        if found is None or label is None:
            return None
        name = normalize_material(material)
        if name is not None:
            for variant in self.variants.get(label, ()):
                if name in variant.materials:
                    return RowChoice(variant, "material", name)
            if name in found.materials:
                return RowChoice(found, "material", name)
        if not found.materials:
            return RowChoice(found, "label", name)
        return RowChoice(found, "assumed" if name is None else "other", name)


def _decimal(value: Any, what: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise CostTableError(f"{what}: {value!r} is not a number")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise CostTableError(f"{what}: {value!r} is not a number") from None
    if not number.is_finite() or number < 0:
        raise CostTableError(f"{what}: {value!r} must be a finite non-negative number")
    return number


def _materials(raw: Any, what: str) -> tuple[str, ...]:
    """A row's ``materials`` as listed: lower-case names, none of them twice, none of them a
    value that names no material."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(m, str) for m in raw):
        raise CostTableError(f"{what}: materials must be a list of material names")
    names = tuple(m.strip().lower() for m in raw)
    for name in names:
        if name in UNIDENTIFIED:
            raise CostTableError(f"{what}: {name!r} names no material")
        if name not in MATERIALS:
            # It would match no component: every component of the material it meant would
            # go unpriced under COST_MATERIALS=strict.
            raise CostTableError(
                f"{what}: {name!r} is not a material of the component vocabulary "
                f"({', '.join(sorted(MATERIALS))})"
            )
    if len(set(names)) != len(names):
        raise CostTableError(f"{what}: a material is listed twice")
    return names


def _row(label: str, raw: Any, what: str, *, variant: bool = False) -> CostRow:
    if not isinstance(raw, dict):
        raise CostTableError(f"{what} is not an object")
    unit = raw.get("unit")
    if unit not in UNITS:
        raise CostTableError(f"{what}: unit {unit!r} is not one of {sorted(UNITS)}")
    factor = _decimal(raw.get("factor", 1), f"{what} factor")
    if factor == 0:
        raise CostTableError(f"{what}: factor must be positive")
    source = raw.get("source")
    if not isinstance(source, str) or not source:
        raise CostTableError(f"{what} needs a source")
    op = raw.get("total_incl_op")
    materials = _materials(raw.get("materials"), what)
    if variant and not materials:
        raise CostTableError(f"{what}: a variant lists the materials it prices")
    if variant and "variants" in raw:
        raise CostTableError(f"{what}: a variant has no variants of its own")
    return CostRow(
        label=label,
        unit=unit,
        material=_decimal(raw.get("material"), f"{what} material") * factor,
        labor=_decimal(raw.get("labor"), f"{what} labor") * factor,
        equipment=_decimal(raw.get("equipment", 0), f"{what} equipment") * factor,
        total_incl_op=None if op is None else _decimal(op, f"{what} O&P") * factor,
        source=source,
        factor=factor,
        source_unit=str(raw.get("source_unit") or ""),
        description=str(raw.get("description") or ""),
        assumption=raw.get("assumption") if isinstance(raw.get("assumption"), str) else None,
        materials=materials,
        key=f"{label}{VARIANT_SEPARATOR}{materials[0]}" if variant else label,
    )


def parse_cost_table(data: Any) -> CostTable:
    """A :class:`CostTable` from the parsed JSON document (schema in the module doc)."""
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise CostTableError(f"a cost table needs schema_version {SCHEMA_VERSION}")
    name, base_year, raw_rows = data.get("name"), data.get("base_year"), data.get("rows")
    if not isinstance(name, str) or not name:
        raise CostTableError("a cost table needs a name")
    if not isinstance(base_year, int) or isinstance(base_year, bool):
        raise CostTableError("a cost table needs an integer base_year")
    if not isinstance(raw_rows, dict) or not raw_rows:
        raise CostTableError("a cost table needs rows")
    rows: dict[str, CostRow] = {}
    variants: dict[str, tuple[CostRow, ...]] = {}
    for label, raw in raw_rows.items():
        found = _row(label, raw, f"row {label!r}")
        rows[label] = found
        raw_variants = raw.get("variants")
        if raw_variants is None:
            continue
        if not isinstance(raw_variants, list) or not raw_variants:
            raise CostTableError(f"row {label!r}: variants must be a non-empty list of rows")
        if not found.materials:
            # A label's own row with no materials would price every material, the variants'
            # too: which row is for which material must be written, not implied.
            raise CostTableError(
                f"row {label!r}: a row with variants lists the materials its own line is for"
            )
        seen = set(found.materials)
        others = []
        for position, raw_variant in enumerate(raw_variants, 1):
            what = f"row {label!r} variant {position}"
            variant = _row(label, raw_variant, what, variant=True)
            if variant.unit != found.unit:
                raise CostTableError(
                    f"{what}: unit {variant.unit} is not the label's takeoff unit {found.unit}"
                )
            if seen & set(variant.materials):
                listed = sorted(seen & set(variant.materials))
                raise CostTableError(f"{what}: {listed} already has a row under {label!r}")
            seen |= set(variant.materials)
            others.append(variant)
        variants[label] = tuple(others)
    return CostTable(name=name, base_year=base_year, rows=rows, variants=variants)


@cache
def load_cost_table(path: str) -> CostTable:
    """The table in ``path`` (read once per process)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CostTableError(f"cost table {path} does not exist") from None
    except (OSError, ValueError) as exc:
        raise CostTableError(f"cost table {path} cannot be read: {exc}") from None
    return parse_cost_table(data)


def cost_table_for(path: str | None) -> CostTable | None:
    """The configured table (``COST_TABLE_PATH``), or ``None`` when none is configured."""
    return None if not path else load_cost_table(path)


__all__ = [
    "MATERIALS",
    "UNIDENTIFIED",
    "VARIANT_SEPARATOR",
    "CostRow",
    "CostTable",
    "CostTableError",
    "MaterialMatch",
    "RowChoice",
    "cost_table_for",
    "load_cost_table",
    "normalize_material",
    "outside_vocabulary",
    "parse_cost_table",
]
