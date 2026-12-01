"""Translate a local Foundry corpus and book index into a Nat20 edition pack."""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from copy import deepcopy
from datetime import date
from pathlib import Path

from tools.translators import foundry as src


def slug(value):
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def input_files(packs, directory):
    return (p for p in sorted((packs / directory).rglob("*.yml")) if not p.name.startswith("_"))


def grant(identifier, level=0, kind="feature"):
    return {"ref_type": kind, "slug": identifier, "level": level}


def choice(pool, count=1, level=0, kind="feature"):
    return {
        "pool": [grant(identifier, kind=kind) for identifier in pool],
        "schedule": [{"level": level, "count": count}],
    }


def trait(grants=(), choices=()):
    return {
        "_id": "book-" + "-".join(grants).replace(":", "-"),
        "type": "Trait",
        "level": 0,
        "title": "",
        "configuration": {"grants": grants, "choices": choices},
    }


def feature(p, doc, keywords):
    system = doc["system"]
    return src.Feature(
        slug=p.stem,
        name=doc["name"],
        description=src._description(doc),
        feature_type="species_trait" if "races" in p.parts else "class_feature",
        foundry_id=doc["_id"],
        activities=src._translate_activities(system),
        passive_effects=src._passive_effects(doc),
        uses=src._feature_uses(system),
        advancement=src._advancement(system),
        provenance=src._provenance(p, **keywords),
    )


def resolve_advancement(owner, identifiers):
    for adv in owner["advancement"]:
        config = adv["configuration"]
        if adv["type"] == "ItemGrant":
            for item in config.get("items", ()):
                ref = identifiers.get(str(item.get("uuid", "")).split(".")[-1])
                if ref:
                    owner["granted_features"].append(
                        grant(ref[1], adv["level"], ref[0])
                        | {"optional": bool(item.get("optional"))}
                    )
        elif adv["type"] == "ItemChoice":
            pool = [
                identifiers.get(str(item.get("uuid", "")).split(".")[-1])
                for item in config.get("pool", ())
            ]
            pool = [grant(ref[1], kind=ref[0]) for ref in pool if ref]
            if pool:
                owner["feature_choices"].append(
                    {
                        "pool": pool,
                        "schedule": [
                            {
                                "level": int(level),
                                "count": step.get("count") or 0,
                                "replacement": bool(step.get("replacement")),
                            }
                            for level, step in (config.get("choices") or {}).items()
                        ],
                    }
                )


def race_increases(row):
    groups = [
        adv["configuration"]
        for adv in row["advancement"]
        if adv["type"] == "AbilityScoreImprovement"
    ]
    for group in groups:
        fixed = {ability: amount for ability, amount in group.get("fixed", {}).items() if amount}
        row["ability_increases"] = fixed
        if group.get("points", 0):
            options = (
                set(("str", "dex", "con", "int", "wis", "cha"))
                - set(group.get("locked", ()))
                - set(fixed)
            )
            row["ability_options"] = {
                "options": sorted(options),
                "cap": group["cap"],
                "points": group["points"],
            }


def spell_lists(options, assets):
    owners = defaultdict(set)
    for spell in options:
        identity = spell["index"]
        if identity not in assets["spells"]:
            continue
        for owner in spell.get("classes", ()):
            owners[owner["index"]].add(identity)
    return {owner: sorted(spells) for owner, spells in owners.items()}


def line_description(text, name):
    pattern = re.compile(r"(?im)(?:^|\n)[ \t]*" + re.escape(name) + r"[ \t]*[.:]?[ \t]*(?:\n|  +)")
    match = pattern.search(text)
    if not match:
        return ""
    tail = text[match.end() :].split("\n\n", 1)[0].strip()
    return " ".join(tail.split())[:800]


def apply_subclasses(assets, classes, pages, provenance, source):
    art = defaultdict(dict)
    for owner, options in classes.items():
        cls = assets["classes"][owner]
        cls["name"] = options["name"]
        primary = options["primary"]
        cls["primary_ability"] = {"all": "/" not in primary, "value": re.split(r"[/+]", primary)}
        image = {"book": source, "image": f"{owner}.jpg"}
        art["classes"][owner] = image
        chapter = pages.get(owner, "")
        cls["subclass_identifiers"] = []
        for option in options["subclasses"]:
            identity = option["id"]
            subclass = assets["subclasses"].setdefault(
                identity,
                {
                    "slug": identity,
                    "identifier": identity,
                    "class_identifier": owner,
                    "description": "",
                    "spellcasting": {},
                    "advancement": [],
                    "granted_features": [],
                    "feature_choices": [],
                    "review": {},
                    "provenance": provenance,
                },
            )
            subclass["name"] = option["name"]
            cls["subclass_identifiers"].append(identity)
            art["subclasses"][identity] = image
            known = {row["slug"] for row in subclass["granted_features"]}
            for entry in option["features"]:
                feature_id, level = entry["id"], entry["level"]
                if feature_id not in assets["features"]:
                    assets["features"][feature_id] = {
                        "slug": feature_id,
                        "name": entry["name"],
                        "description": line_description(chapter, entry["name"]),
                        "feature_type": "subclass_feature",
                        "source_slug": identity,
                        "provenance": provenance,
                    }
                if feature_id not in known:
                    subclass["granted_features"].append(grant(feature_id, level))
    return art


def apply_variants(assets, options, lists, art, source):
    extras = options["species"]
    imported = assets["species"]
    for row in imported.values():
        race_increases(row)
    for identity, config in extras.items():
        row = deepcopy(imported[config["base"]]) if "base" in config else imported[identity]
        row["slug"], row["name"] = identity, config["name"]
        art["species"][identity] = {"book": source, "image": config["art"] + ".jpg"}
        for key in ("ability_increases", "ability_options", "spell_ability", "senses", "movement"):
            if key in config:
                row[key] = config[key]
        exclusions = set(config.get("exclude", []))
        if exclusions:
            row["granted_features"] = [
                ref for ref in row["granted_features"] if ref["slug"] not in exclusions
            ]
        if excluded_traits := set(config.get("excludeTraits", [])):
            row["advancement"] = [
                step for step in row["advancement"] if step["title"] not in excluded_traits
            ]
        if config.get("clearChoices"):
            row["feature_choices"] = []
        for step in config.get("traits", []):
            row["advancement"].append(trait(step.get("grants", []), step.get("choices", [])))
            row["trait_grants"].extend(step.get("grants", []))
        row["granted_features"].extend(config.get("grants", []))
        for pick in config.get("choices", []):
            pool = pick.get("pool", [])
            if owner := pick.get("cantrips"):
                pool = [s for s in lists.get(owner, []) if assets["spells"][s]["level"] == 0]
            if pick.get("feats"):
                pool = list(assets["feats"])
            row["feature_choices"].append(
                choice(pool, pick.get("count", 1), kind=pick.get("kind", "feature"))
            )
        imported[identity] = row
    assets["species"] = {key: imported[key] for key in extras}


def translate_corpus(packs, stamp):
    keywords = {"ingest_date": stamp, "ingest_version": "edition-import"}
    assets = defaultdict(dict)
    ids, failures = {}, []
    translators = {
        "classes": ("classes", src.translate_class_yaml),
        "subclasses": ("subclasses", src.translate_subclass_yaml),
        "spells": ("spells", src.translate_spell_yaml),
        "monsters": ("monsters", src.translate_monster_yaml),
        "backgrounds": ("backgrounds", src.translate_background_yaml),
    }
    work = [
        (kind, p, translate)
        for kind, (folder, translate) in translators.items()
        for p in input_files(packs, folder)
    ]
    work += [("races", p, None) for p in input_files(packs, "races")]
    work += [("features", p, None) for p in input_files(packs, "classfeatures")]
    work += [("items", p, None) for p in input_files(packs, "items")]
    for category, path, translate in work:
        doc = src._load_yaml(path)
        item_type = doc.get("type")
        kind = category
        if category == "races":
            kind = "species" if item_type == "race" else "features"
            translate = src.translate_species_yaml if kind == "species" else None
        if category == "backgrounds" and item_type != "background":
            continue
        if category == "features" and path.stem == "grappler":
            kind, translate = "feats", src.translate_feat_yaml
        if category == "items":
            translate = (
                src.translate_weapon_yaml
                if item_type == "weapon"
                else src.translate_armor_yaml
                if path.parent.name in {"heavy", "medium", "light", "shield", "shields"}
                or (
                    doc.get("system", {}).get("type", {}).get("value")
                    in {"heavy", "medium", "light", "shield"}
                )
                else src.translate_generic_item_yaml
            )
        try:
            item = translate(path, **keywords) if translate else feature(path, doc, keywords)
        except (ValueError, KeyError) as error:
            failures.append((kind, path.stem, str(error).splitlines()[0]))
            continue
        row = item.model_dump(mode="json", by_alias=True)
        row["provenance"]["srd_version"] = ["5.1"]
        existing = assets[kind].get(item.slug)
        if existing and kind == "features":
            identity = slug(doc["_id"])
            row["slug"] = item.slug + "-" + identity
        assets[kind][row["slug"]] = row
        ref_kind = {
            "items": "equipment",
            "features": "feature",
            "spells": "spell",
            "feats": "feat",
        }.get(kind)
        if ref_kind:
            ids[doc["_id"]] = ref_kind, row["slug"]
    for kind in ("classes", "subclasses", "species"):
        for row in assets[kind].values():
            resolve_advancement(row, ids)
    return assets, failures


def write_pack(packs, spell_index, metadata, phb, output):
    local = json.loads(metadata.read_text(encoding="utf-8-sig"))
    assets, failures = translate_corpus(packs, date.fromisoformat(local["ingestDate"]))
    source = local["artBook"]
    provenance = {
        "source": "homebrew",
        "source_url": "",
        "ingest_date": local["ingestDate"],
        "ingest_version": "player-book-local",
        "srd_version": ["5.1"],
    }
    spells = spell_lists(json.loads(spell_index.read_text(encoding="utf-8-sig")), assets)
    for kind, rows in local.get("overrides", {}).items():
        for key, row in rows.items():
            assets[kind].setdefault(
                key, {"slug": key, "provenance": provenance, "review": {}}
            ).update(row)
    for row in assets["backgrounds"].values():
        row["ability_options"] = {"options": [], "points": 0, "cap": 0}
    classes = local["classes"]
    chapters = {}
    for index, (identity, cls) in enumerate(classes.items()):
        page = cls["page"]
        last = (
            list(classes.values())[index + 1]["page"]
            if index + 1 < len(classes)
            else local["endClasses"]
        )
        chapters[identity] = "\n\n".join(
            (phb / f"page-{n}.txt").read_text(encoding="utf-8") for n in range(page, last)
        )
    art = apply_subclasses(assets, classes, chapters, provenance, source)
    apply_variants(assets, local, spells, art, source)
    for kind, tables in local["slotTables"].items():
        for owner, table in tables.items():
            assets[kind][owner]["spell_slots_by_level"] = {i: row for i, row in enumerate(table, 1)}
    for owner, settings in local.get("subclassCasting", {}).items():
        assets["subclasses"][owner]["spellcasting"] = settings["casting"]
        spells[owner] = spells[settings["spellList"]]
    for kind, rows in local.get("grants", {}).items():
        for owner, records in rows.items():
            assets[kind][owner]["granted_features"].extend(
                record
                for record in records
                if record["ref_type"] != "spell" or record["slug"] in assets["spells"]
            )
    for kind, rows in local.get("featureChoices", {}).items():
        for owner, records in rows.items():
            assets[kind][owner]["feature_choices"].extend(records)
    output.mkdir(parents=True, exist_ok=True)
    body = {
        "edition": local["edition"],
        "title": local["title"],
        "rules": local["rules"],
        "coverArt": art,
        "unavailableIntents": local["unavailableIntents"],
        "assets": {kind: list(rows.values()) for kind, rows in assets.items()},
        "spellLists": spells,
    }
    manifest = {
        "schema": 1,
        "id": output.name,
        "title": local["title"],
        "kind": "edition",
        "edition": local["edition"],
    }
    (output / "mechanics.json").write_text(
        json.dumps(body, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    print({kind: len(rows) for kind, rows in assets.items()})
    for error in failures:
        print(*error)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for parameter in ("packs", "spell_index", "metadata", "phb", "output"):
        cli.add_argument(parameter, type=Path)
    write_pack(**vars(cli.parse_args()))
