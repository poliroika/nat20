"""Rules that vary between the edition catalogs supported by a host."""

from pydantic import BaseModel, ConfigDict, PositiveInt


class EditionRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    require_subclass: bool = False
    half_round_up: bool = True
    combine_spellcasters: bool = False
    grant_catalog_spells: bool = False
    hit_dice_rest_divisor: PositiveInt = 1


DEFAULT_RULES = EditionRules()
