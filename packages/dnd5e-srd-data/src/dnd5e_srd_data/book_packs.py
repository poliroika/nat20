"""Typed SRD 5.2 content supplied by the host, without filesystem access."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from dnd5e_srd_data.loader import (
    AssetLoader,
    Category,
    MemoryAssetLoader,
    OverlayAssetLoader,
    parse_item,
)
from dnd5e_srd_data.schema.background import Background
from dnd5e_srd_data.schema.class_ import Class, Subclass
from dnd5e_srd_data.schema.feat import Feat
from dnd5e_srd_data.schema.feature import Feature
from dnd5e_srd_data.schema.monster import Monster
from dnd5e_srd_data.schema.species import Species
from dnd5e_srd_data.schema.spell import Spell

_SLUG = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
_PARSERS = {
    "backgrounds": Background.model_validate,
    "classes": Class.model_validate,
    "feats": Feat.model_validate,
    "features": Feature.model_validate,
    "items": parse_item,
    "monsters": Monster.model_validate,
    "species": Species.model_validate,
    "spells": Spell.model_validate,
    "subclasses": Subclass.model_validate,
}


class BookPack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assets: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    spell_lists: dict[str, list[str]] = Field(default_factory=dict, alias="spellLists")


def _parse_rows(
    base: AssetLoader, book: str, category: str, rows: list[dict[str, Any]]
) -> Iterator[Any]:
    parser = _PARSERS.get(category)
    if parser is None:
        raise ValueError(f"{book}: unknown book asset category {category!r}")
    canonical = set(base.list_slugs(cast(Category, category)))
    for row in rows:
        if category == "items" and row.get("item_kind", "item") not in (
            "item",
            "armor",
            "weapon",
            "magic_item",
        ):
            raise ValueError(f"{book}: unknown item kind for {row.get('slug')!r}")
        entry = parser(row)
        if not _SLUG.fullmatch(entry.slug) or entry.slug in canonical:
            raise ValueError(f"{book}: invalid or reserved {category} slug {entry.slug!r}")
        yield entry


def load_book_packs(
    base: AssetLoader, packs: Mapping[str, BookPack]
) -> tuple[AssetLoader, dict[tuple[str, str], str]]:
    """Return an asset overlay and the book that owns each supplemental record."""
    assets: dict[str, list[Any]] = {}
    sources: dict[tuple[str, str], str] = {}
    spells_by_owner: dict[str, set[str]] = {}
    for book, pack in packs.items():
        for category, rows in pack.assets.items():
            for entry in _parse_rows(base, book, category, rows):
                key = (category, entry.slug)
                if key in sources:
                    raise ValueError(f"{book}: duplicate {category} slug {entry.slug!r}")
                sources[key] = book
                assets.setdefault(category, []).append(entry)
        for owner, spells in pack.spell_lists.items():
            spells_by_owner.setdefault(owner, set()).update(spells)

    loader = OverlayAssetLoader(base=base, overlay=MemoryAssetLoader(**assets))
    _validate_references(loader, assets.get("subclasses", []), spells_by_owner)
    return loader, sources


def _validate_references(
    loader: AssetLoader, subclasses: list[Subclass], spells_by_owner: Mapping[str, set[str]]
) -> None:
    for subclass in subclasses:
        if loader.get_class(subclass.class_identifier) is None:
            raise ValueError(f"{subclass.slug}: unknown class {subclass.class_identifier!r}")
    for owner, spells in spells_by_owner.items():
        if not (loader.get_class(owner) or loader.get_subclass(owner)):
            raise ValueError(f"Unknown spell-list owner {owner!r}")
        if missing := sorted(slug for slug in spells if loader.get_spell(slug) is None):
            raise ValueError(f"{owner}: unknown spells {missing}")
