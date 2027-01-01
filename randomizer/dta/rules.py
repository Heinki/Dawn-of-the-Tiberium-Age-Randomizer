"""Live DTA Rules.ini catalogue and conservative unit collision audits."""

import re
from functools import lru_cache
from pathlib import Path

from randomizer.core.paths import GAME_ROOT
from randomizer.dta.aircraft import docked_reload_time


PLAYABLE_FACTIONS = ('GDI', 'Nod', 'Allies', 'Soviet')
REGISTERED_ROSTER_PREFIXES = {
    'A': 'GDI',
    'B': 'Nod',
    'C': 'Allies',
    'D': 'Soviet',
}
DEFENSE_BUILDING_IDS = frozenset({
    'TWR', 'ATWR',
    'GUN', 'SAM', 'OBLI',
    'RAPBOX', 'RAHBOX', 'RAGUN', 'RAAGUN', 'VMINE', 'RAGAP', 'ART',
    'RAFTUR', 'RASAM', 'RATSLA', 'RAPARTY', 'SGEN',
})
ALWAYS_AVAILABLE_MOBILE_IDS = frozenset({
    'ENGINEER',
    'TDHARV', 'RAHARV',
    'TRAN',
    'GMCV', 'NMCV', 'AMCV', 'SMCV',
    'GLST', 'NLST', 'ALST', 'SLST',
})
# DTA's three classic commandos are unique hero units, but their installed
# TechnoTypes omit BuildLimit. Randomizer production clones must supply the
# intended live-unit cap so access rewards cannot make them unlimited and so
# Command Capacity rewards can increase that cap consistently.
CURATED_HERO_BUILD_LIMITS = {
    'RMBO': 1,
    'TANYA': 1,
    'VOLKOV': 1,
}
# Installed campaign identities made buildable by mission progression or used
# as reviewed human reward units despite a global TechLevel of -1.
CAMPAIGN_SPECIAL_MOBILE_IDS = frozenset({
    'BFRT', 'BRIG', 'COASTARTY', 'MGI', 'MSA', 'SHILKA',
    # Reviewed hidden DTA skirmish identities. These are registered in the
    # installed faction rosters and have native DTA art, but use TechLevel=-1
    # until a map or the randomizer explicitly unlocks them.
    'GRENL', 'HIJACK', 'CYBORG', 'CYP',
    'RAIDER', 'MRV', 'STAPC', 'MFLAK', 'TNKD',
    'SCARAB', 'TORPCAT', 'FLAKCORV',
})
HIDDEN_DTA_DEFENSE_IDS = frozenset({
    # DTA registers these defenses globally with TechLevel=-1. ART becomes an
    # Allied buildable Artillery Emplacement in CR Route C #15; DTA tutorial
    # text identifies RAPARTY as neo-Soviet Shore Artillery. VMINE and RAGAP
    # retain explicit Allied owners and native build prerequisites. SGEN is
    # Nod's hidden Stealth Generator, enabled by Enhance.ini.
    'ART', 'RAPARTY', 'VMINE', 'RAGAP', 'SGEN',
})
NORMAL_REWARD_MOBILE_IDS = frozenset({
    # These normal roster units are hidden behind campaign progression in
    # Rules.ini, but belong in the ordinary randomizer roster.
    'SHILKA', 'MFLAK',
})
RANDOMIZER_UNIT_LABELS = {
    # Enhance.ini turns the Soviet APC identity into the Heavy APC. Keep its
    # separate reward even though base Rules.ini inherits the Allied APC.
    'APC2': 'Heavy APC',
    'ART': 'Allied Artillery Emplacement',
    'RAPARTY': 'Soviet Shore Artillery',
}
EXCLUDED_MOBILE_IDS = frozenset({
    # Installed Rules.ini says Thief=yes does not work; this unarmed unit
    # cannot perform its intended credit-stealing role.
    'THIEF',
    # Registered TS leftovers without native DTA cameo assets or DTA roster use.
    'HTNKMSAM', 'SMECH', 'UTNK', 'JUMPJET',
    # Older Missile Tank identity. TTNKMSL is the canonical DTA reward unit.
    '2TNKMSL',
    # Campaign prop without useful player behavior.
    'MHQ',
    # Vinifera production clones cannot retain this unit's native drilling
    # behavior, leaving rewarded copies unable to move normally.
    'SAPC',
})
SPECIAL_MOBILE_FACTION_OVERRIDES = {
    # Campaign-only units use broad Rules.ini owners so any mission can place
    # them. Reward ownership follows their actual DTA design and map use.
    'GTNK': ('Soviet',),
    'HVR': ('GDI',),
    'HVC': ('Nod',),
    'HVCSAM': ('GDI',),
    'HTNKARTY': ('Nod',),
    'JEEPPTNK': ('GDI',),
    'LTNKCRUS': ('Nod',),
    'MWAVEMSAM': ('Nod',),
    'BRIG': ('Allies',),
    'MSA': ('GDI',),
    # MRV is listed in DTA's Nod vehicle block despite broad placement owners.
    'MRV': ('Nod',),
    # Global rules keep campaign emplacements Civilian-owned. Their DTA map
    # rules and tutorial text provide the playable production identities.
    'ART': ('Allies',),
    'RAPARTY': ('Soviet',),
}
TYPE_LISTS = {
    'InfantryTypes': 'infantry',
    'VehicleTypes': 'vehicles',
    'AircraftTypes': 'aircraft',
    'BuildingTypes': 'buildings',
    'SuperWeaponTypes': 'superweapons',
}


def ini_sections(path):
    sections = {}
    current = None
    for raw in Path(path).read_text(encoding='cp1252', errors='ignore').splitlines():
        line = raw.split(';', 1)[0].strip()
        if line.startswith('[') and line.endswith(']'):
            current = line[1:-1].strip()
            sections.setdefault(current, {})
        elif current and '=' in line:
            key, value = line.split('=', 1)
            sections[current][key.strip()] = value.strip()
    return sections


def comma_items(value):
    return tuple(item.strip() for item in str(value or '').split(',') if item.strip())


def numeric_value(values, key, default=0):
    try:
        return int(float(values.get(key, default)))
    except (TypeError, ValueError):
        return default


def decimal_value(values, key, default=0.0):
    try:
        return float(values.get(key, default))
    except (TypeError, ValueError):
        return default


def effective_section(sections, section_id, _seen=None):
    """Resolve DTA ``BaseSection`` or ``$Inherits`` INI inheritance."""
    actual_name = str(section_id or '')
    values = sections.get(actual_name)
    if values is None:
        marker = actual_name.casefold()
        actual_name = next((name for name in sections if name.casefold() == marker), '')
        values = sections.get(actual_name)
        if values is None:
            return {}
    seen = set(_seen or ())
    marker = actual_name.casefold()
    if marker in seen:
        return dict(values)
    seen.add(marker)
    # DTA 16.0 moved many TechnoTypes from Vinifera's ``BaseSection`` key to
    # the newer ``$Inherits`` syntax.  Both express the same single-parent
    # inheritance contract for catalogue and clone generation purposes.
    base_name = values.get('BaseSection') or values.get('$Inherits', '')
    merged = effective_section(sections, base_name, seen) if base_name else {}
    merged.update(values)
    return merged


def _merge_sections(base, overlay):
    merged = {name: dict(values) for name, values in base.items()}
    lookup = {name.casefold(): name for name in merged}
    for name, values in overlay.items():
        actual_name = lookup.get(name.casefold(), name)
        merged.setdefault(actual_name, {}).update(values)
        lookup[name.casefold()] = actual_name
    return merged


@lru_cache(maxsize=1)
def player_unit_rule_overlays():
    """Use DTA's authored Heavy APC for its distinct randomizer reward.

    Base Rules.ini still inherits the Allied APC's gun and art. Enhance.ini
    defines the Heavy APC advertised by the reward: an unarmed six-passenger
    transport that gains M60mg at Elite rank. Apply only this unit's section
    to the catalogue and player clones, leaving native mission types intact.
    """
    enhanced = ini_sections(GAME_ROOT / 'INI' / 'Enhance.ini')
    return {'APC2': dict(enhanced['APC2'])}


@lru_cache(maxsize=2)
def installed_effective_sections(enhanced=False):
    """Return flattened installed runtime rules for map-local cloning."""
    sections = ini_sections(GAME_ROOT / 'INI' / 'Rules.ini')
    if enhanced:
        enhance_path = GAME_ROOT / 'INI' / 'Enhance.ini'
        if not enhance_path.is_file():
            raise FileNotFoundError(
                f'DTA enhanced rules are missing: {enhance_path}'
            )
        sections = _merge_sections(sections, ini_sections(enhance_path))
    return {
        name: effective_section(sections, name)
        for name in sections
    }


@lru_cache(maxsize=2)
def techno_catalogue(enhanced=False):
    """Build the DTA catalogue from the installed rules for a game mode."""
    sections = ini_sections(GAME_ROOT / 'INI' / 'Rules.ini')
    overlay = (
        ini_sections(GAME_ROOT / 'INI' / 'Enhance.ini')
        if enhanced else player_unit_rule_overlays()
    )
    sections = _merge_sections(sections, overlay)
    records = []
    for list_name, category in TYPE_LISTS.items():
        for roster_key, type_id in sections.get(list_name, {}).items():
            values = effective_section(sections, type_id)
            owners = comma_items(values.get('Owner'))
            required = comma_items(values.get('RequiredHouses'))
            forbidden = comma_items(values.get('ForbiddenHouses'))
            try:
                tech_level = int(values.get('TechLevel', -1))
            except ValueError:
                tech_level = -1
            cost = numeric_value(values, 'Cost')
            speed = numeric_value(values, 'Speed')
            strength = numeric_value(values, 'Strength')
            playable_owners = tuple(
                faction for faction in PLAYABLE_FACTIONS
                if faction in owners
                and (not required or faction in required)
                and faction not in forbidden
            )
            # DTA's VehicleTypes A_/B_/C_/D_ blocks are its explicit faction
            # rosters. Owner is sometimes broader for scenario placement or
            # captured production (for example MSAM and DTRK), so Owner alone
            # can expose a foreign unit in Randomizer Arsenal.
            registered_faction = (
                REGISTERED_ROSTER_PREFIXES.get(
                    str(roster_key).split('_', 1)[0].upper()
                )
                if list_name == 'VehicleTypes'
                else None
            )
            if registered_faction:
                playable_owners = (registered_faction,)
            playable_owners = SPECIAL_MOBILE_FACTION_OVERRIDES.get(
                type_id.upper(), playable_owners
            )
            editor_name = values.get('EditorName', '')
            editor_category = values.get('EditorCategory', '')
            buildability = values.get('Buildability', '')
            obsolete = editor_name.casefold().startswith('obsolete')
            ai_only = buildability.casefold() == 'aionly'
            campaign_special = (
                type_id.upper() in CAMPAIGN_SPECIAL_MOBILE_IDS
                or type_id.upper() in HIDDEN_DTA_DEFENSE_IDS
                or editor_category.casefold() == 'special units'
                or buildability.casefold() == 'humanonly'
            )
            rewardable = bool(
                playable_owners
                and cost > 0
                and not obsolete
                and not ai_only
                and type_id.upper() not in EXCLUDED_MOBILE_IDS
                and (
                    tech_level >= 0
                    or campaign_special
                )
            )
            weapon_ids = tuple(dict.fromkeys(
                weapon_id
                for key in (
                    'Primary', 'Secondary', 'Elite', 'ElitePrimary',
                    'EliteSecondary',
                )
                if (weapon_id := values.get(key, '')).casefold() not in {'', 'none'}
            ))
            weapons = {}
            for weapon_id in weapon_ids:
                weapon_values = effective_section(sections, weapon_id)
                warhead_id = str(weapon_values.get('Warhead') or '').strip()
                warhead_values = effective_section(sections, warhead_id)
                try:
                    area_spread = float(warhead_values.get('CellSpread', -1))
                    if area_spread < 0:
                        area_spread = float(
                            warhead_values.get('Spread', 0)
                        ) / 128.0
                except (TypeError, ValueError):
                    area_spread = 0.0
                weapon_buff_safe = weapon_values.get(
                    'Spawner', ''
                ).casefold() not in {'yes', 'true', '1'}
                weapons[weapon_id] = {
                    'id': weapon_id,
                    'damage': numeric_value(weapon_values, 'Damage'),
                    'rof': numeric_value(weapon_values, 'ROF'),
                    'burst': max(1, numeric_value(weapon_values, 'Burst', 1)),
                    'range': decimal_value(weapon_values, 'Range'),
                    'warhead': warhead_id,
                    'area_spread': area_spread,
                    'buff_safe': weapon_buff_safe,
                }
            special_reward = (
                campaign_special
                and type_id.upper() not in NORMAL_REWARD_MOBILE_IDS
            )
            records.append({
                'id': type_id.upper(),
                'label': RANDOMIZER_UNIT_LABELS.get(
                    type_id.upper(),
                    values.get('Name') or values.get('UIName') or type_id,
                ),
                'editor_name': editor_name,
                'editor_category': editor_category,
                'buildability': buildability,
                'category': (
                    'defenses'
                    if category == 'buildings'
                    and type_id.upper() in DEFENSE_BUILDING_IDS
                    else category
                ),
                'owners': owners,
                'playable_owners': playable_owners,
                'registered_faction': registered_faction or '',
                'prerequisites': comma_items(values.get('Prerequisite')),
                'tech_level': tech_level,
                'cost': cost,
                'speed': speed,
                'strength': strength,
                'armor': values.get('Armor', ''),
                'sight': numeric_value(values, 'Sight'),
                'ammo': numeric_value(values, 'Ammo'),
                'rearm_rate': docked_reload_time(sections, category, values),
                'is_dropship': values.get('IsDropship', '').casefold() in {
                    'yes', 'true', '1',
                },
                'passengers': numeric_value(values, 'Passengers'),
                'build_limit': max(
                    0,
                    numeric_value(values, 'BuildLimit'),
                    CURATED_HERO_BUILD_LIMITS.get(type_id.upper(), 0),
                ),
                'cloakable': values.get('Cloakable', '').casefold() in {
                    'yes', 'true', '1',
                },
                'sensors': values.get('Sensors', '').casefold() in {
                    'yes', 'true', '1',
                },
                'self_healing': values.get('SelfHealing', '').casefold() in {
                    'yes', 'true', '1',
                },
                'tiberium_heal': values.get('TiberiumHeal', '').casefold() in {
                    'yes', 'true', '1',
                },
                'tiberium_proof': values.get('TiberiumProof', '').casefold() in {
                    'yes', 'true', '1',
                },
                'immune_to_veins': values.get('ImmuneToVeins', '').casefold() in {
                    'yes', 'true', '1',
                },
                'trainable': values.get(
                    'Trainable', 'no' if category == 'buildings' else 'yes'
                ).casefold() not in {'no', 'false', '0'},
                'veteran_abilities': comma_items(
                    values.get('VeteranAbilities')
                ),
                'elite_abilities': comma_items(values.get('EliteAbilities')),
                'self_healing_cap': values.get('SelfHealingCap', ''),
                'self_healing_rate': values.get('SelfHealingRate', ''),
                'opportunity_fire': values.get(
                    'OpportunityFire', ''
                ).casefold() in {'yes', 'true', '1'},
                'no_moving_fire': values.get(
                    'NoMovingFire', ''
                ).casefold() in {'yes', 'true', '1'},
                'movement_zone': values.get('MovementZone', ''),
                'speed_type': values.get('SpeedType', ''),
                'crusher': values.get('Crusher', '').casefold() in {
                    'yes', 'true', '1',
                },
                'image': values.get('Image', type_id).upper(),
                'primary_weapon': values.get('Primary', ''),
                'secondary_weapon': values.get('Secondary', ''),
                'weapons': weapons,
                'deploys_into': values.get('DeploysInto', ''),
                'undeploys_into': values.get('UndeploysInto', ''),
                'naval': values.get('Naval', '').casefold() in {
                    'yes', 'true', '1',
                },
                'special': special_reward,
                'obsolete': obsolete,
                'ai_only': ai_only,
                'rewardable': rewardable,
                'buildable': bool(playable_owners and tech_level >= 0 and cost > 0),
                'duplicate_of': '',
            })

    # Mission-only country aliases sometimes duplicate a normal skirmish unit
    # byte-for-byte while changing only Owner/Prerequisite (E1N, E3N, APCN).
    # Keep one reward identity when an earlier canonical type covers every
    # playable owner of the alias.
    canonical_by_signature = {}
    for record in records:
        if record['category'] not in {'infantry', 'vehicles', 'aircraft'}:
            continue
        if record['obsolete'] or record['ai_only'] or record['id'].startswith('AI'):
            continue
        signature = (
            record['category'], record['label'].casefold(), record['image'],
            record['primary_weapon'].casefold(),
            record['secondary_weapon'].casefold(),
            record['cost'], record['speed'], record['strength'],
            str(record['deploys_into']).casefold(),
            str(record['undeploys_into']).casefold(),
        )
        prior = canonical_by_signature.get(signature)
        if prior and set(record['owners']).issubset(prior['owners']):
            # Hidden faction aliases such as APCN share one public reward
            # identity. Preserve every explicit roster membership on that
            # canonical identity while keeping the alias out of the UI.
            prior['playable_owners'] = tuple(
                faction for faction in PLAYABLE_FACTIONS
                if faction in {
                    *prior['playable_owners'],
                    *record['playable_owners'],
                }
            )
            record['duplicate_of'] = prior['id']
            continue
        canonical_by_signature[signature] = record
    return tuple(records)


def catalogue_by_id():
    return {record['id']: record for record in techno_catalogue()}


def _player_houses(sections):
    """Return the exact player, not scripted human-controllable staging houses."""
    player = sections.get('Basic', {}).get('Player')
    if player:
        return {player.strip().casefold()}
    for section, values in sections.items():
        if values.get('PlayerControl', '').casefold() in {'yes', 'true', '1'}:
            return {section.casefold()}
    return set()


def _token_occurs(value, wanted):
    return wanted in {
        token.upper()
        for token in re.split(r'[^A-Za-z0-9_]+', str(value or ''))
        if token
    }


def unit_collision_report(map_path, unit_id):
    """Return every reason an original type is unsafe for a map-local buff.

    The scan is intentionally conservative. Any authored TaskForce or generic
    script reference keeps the original type unchanged; a later production
    adapter may route only newly built human units to a clone.
    """
    unit_id = str(unit_id or '').upper()
    sections = ini_sections(map_path)
    player_houses = _player_houses(sections)
    nonplayer_placements = []
    player_placements = []
    for section_name in ('Infantry', 'Units', 'Aircraft', 'Structures'):
        for key, value in sections.get(section_name, {}).items():
            fields = comma_items(value)
            if len(fields) < 2 or fields[1].upper() != unit_id:
                continue
            entry = {'section': section_name, 'key': key, 'house': fields[0]}
            if fields[0].casefold() in player_houses:
                player_placements.append(entry)
            else:
                nonplayer_placements.append(entry)

    taskforce_refs = []
    scripted_refs = []
    taskforce_sections = {
        section_id.casefold()
        for section_id in sections.get('TaskForces', {}).values()
    }
    ignored_sections = {
        'Infantry', 'Units', 'Aircraft', 'Structures',
        'InfantryTypes', 'VehicleTypes', 'AircraftTypes', 'BuildingTypes',
    }
    for section_name, values in sections.items():
        for key, value in values.items():
            if not _token_occurs(value, unit_id):
                continue
            reference = {'section': section_name, 'key': key}
            if section_name.casefold() in taskforce_sections:
                taskforce_refs.append(reference)
            elif section_name not in ignored_sections and section_name.upper() != unit_id:
                scripted_refs.append(reference)

    catalogue = catalogue_by_id()
    target = catalogue.get(unit_id, {})
    weapons = {weapon.upper() for weapon in target.get('weapons', {})}
    shared_weapon_users = sorted(
        record['id'] for record in catalogue.values()
        if record['id'] != unit_id
        and weapons.intersection(
            weapon.upper() for weapon in record.get('weapons', {})
        )
    )
    reasons = []
    if nonplayer_placements:
        reasons.append('nonplayer_map_placement')
    if taskforce_refs:
        reasons.append('authored_taskforce_reference')
    if scripted_refs:
        reasons.append('authored_script_reference')
    if shared_weapon_users:
        reasons.append('shared_weapon_dependency')
    return {
        'unit_id': unit_id,
        'player_placements': player_placements,
        'nonplayer_placements': nonplayer_placements,
        'taskforce_references': taskforce_refs,
        'scripted_references': scripted_refs,
        'shared_weapon_users': shared_weapon_users,
        'original_type_buff_safe': not reasons,
        'requires_production_clone': bool(reasons),
        'reasons': reasons,
        'map_objects_must_remain_original': True,
    }
