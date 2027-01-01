"""Vinifera production clones for player-only unit-specific buffs."""

from collections import Counter
from hashlib import sha1

from randomizer.config.static import static_config_section
from randomizer.config.tuning import (
    BUFF_EFFECTS,
    capped_movement_speed,
    capped_sight_range,
    stacked_aircraft_reload_rate,
    mission_assistance_stack_count,
    movement_speed_ceiling,
    stacked_cost,
    stacked_self_heal_rate,
    stacked_weapon_damage,
    stacked_weapon_rof,
    stacking_amount,
    stacking_multiplier,
)
from randomizer.core.paths import GAME_ROOT
from randomizer.dta.aircraft import docked_reload_time
from randomizer.dta.demolition import (
    PLAYER_BLAST_ANIMATION,
    player_demolition_blast_art,
)
from randomizer.dta.maps import mission_source_path
from randomizer.dta.movement import (
    amphibious_drive_overrides,
    supports_movement_speed_buff,
)
from randomizer.dta.rules import (
    ALWAYS_AVAILABLE_MOBILE_IDS,
    catalogue_by_id,
    comma_items,
    effective_section,
    ini_sections,
    player_unit_rule_overlays,
    unit_collision_report,
)
from randomizer.missions.overrides import (
    MISSION_PLAYER_PRODUCTION_ISOLATION_HOUSE_TYPES,
    MISSION_SCRIPTED_NATIVE_DEPLOY_TASKFORCES,
)


TYPE_LIST_BY_CATEGORY = {
    'infantry': 'InfantryTypes',
    'vehicles': 'VehicleTypes',
    'aircraft': 'AircraftTypes',
    'buildings': 'BuildingTypes',
    'defenses': 'BuildingTypes',
}
WEAPON_KEYS = (
    'Primary', 'Secondary', 'Elite', 'ElitePrimary', 'EliteSecondary',
)
TYPE_TRANSITION_KEYS = ('DeploysInto', 'UndeploysInto', 'TransformsInto')
MAMMOTH_DUAL_WEAPON_IDS = {'HTNK', '4TNK'}
HOUSE_MASK_FIELDS = {
    'owner',
    'requiredhouses',
    'forbiddenhouses',
    'factoryowners',
    'factoryowners.forbidden',
    'sw.requiredhouses',
    'sw.forbiddenhouses',
}
MAX_TYPE_ID_LENGTH = 23
MISSION_ASSISTANCE_BUFF_TYPES = (
    'production', 'cost', 'speed', 'armor', 'health', 'damage', 'reload',
    'range',
)
PRODUCTION_BUILDINGS = static_config_section(
    'factions.json', 'production_buildings', dict
)
PRIMARY_PRODUCTION_BUILDINGS = static_config_section(
    'factions.json', 'chaos_primary_production', dict
)
PRODUCTION_TYPE_ORDER = ('infantry', 'vehicles', 'air', 'naval')
BASE_INFRASTRUCTURE = {
    'gdi': ('NUKE', 'TDPROC'),
    'nod': ('NUKE', 'TDPROC'),
    'allies': ('RAPOWR', 'RAPROC'),
    'soviet': ('RAPOWR', 'RAPROC'),
}


def _number(value):
    return f'{float(value):.6f}'.rstrip('0').rstrip('.') or '0'


def _scaled_integer(value, multiplier, minimum=1):
    try:
        original = int(float(value))
    except (TypeError, ValueError):
        return None
    if original == 0:
        return 0
    sign = -1 if original < 0 else 1
    return sign * max(minimum, int(round(abs(original) * multiplier)))


def _clone_id(source_id, suffix, occupied):
    source = str(source_id or '').upper()
    candidate = f'{source}_{suffix}'
    if len(candidate) > MAX_TYPE_ID_LENGTH:
        digest = sha1(candidate.encode('ascii', errors='ignore')).hexdigest()[:6].upper()
        tail = f'_{digest}_{suffix[:3]}'
        candidate = f'{source[:MAX_TYPE_ID_LENGTH-len(tail)]}{tail}'
    base = candidate
    counter = 2
    while candidate.casefold() in occupied:
        tail = str(counter)
        candidate = f'{base[:MAX_TYPE_ID_LENGTH-len(tail)]}{tail}'
        counter += 1
    occupied.add(candidate.casefold())
    return candidate


def _merged_sections(installed, authored):
    sections = {name: dict(values) for name, values in installed.items()}
    lookup = {name.casefold(): name for name in sections}
    for name, values in authored.items():
        existing = lookup.get(name.casefold(), name)
        sections.setdefault(existing, {}).update(values)
        lookup[name.casefold()] = existing
    return sections


def _next_list_key(installed, authored, list_name, offsets):
    if list_name not in offsets:
        keys = set(installed.get(list_name, {})) | set(authored.get(list_name, {}))
        numeric = [int(key) for key in keys if str(key).isdigit()]
        offsets[list_name] = max(numeric, default=0) + 1
    value = offsets[list_name]
    offsets[list_name] += 1
    return str(value)


def _techno_ids_in_registration_order(sections, unit_ids):
    """Return candidates in native type-list order, with stable fallbacks."""
    remaining = {
        str(unit_id).upper(): str(unit_id)
        for unit_id in unit_ids
        if str(unit_id).strip()
    }
    ordered = []
    for list_name in dict.fromkeys(TYPE_LIST_BY_CATEGORY.values()):
        for registered_id in sections.get(list_name, {}).values():
            unit_id = str(registered_id).upper()
            candidate = remaining.pop(unit_id, None)
            if candidate is not None:
                ordered.append(candidate)
    ordered.extend(remaining[unit_id] for unit_id in sorted(remaining))
    return ordered


def _player_house(authored):
    player = authored.get('Basic', {}).get('Player', '').strip()
    if player:
        return player
    for section, values in authored.items():
        if values.get('PlayerControl', '').casefold() in {'yes', 'true', '1'}:
            return section
    return ''


def _player_production_context(authored):
    """Resolve the HouseType bit used by Vinifera production checks.

    RequiredHouses and ForbiddenHouses are parsed as HouseType masks, but
    Vinifera tests those masks against a scenario house's ``ActsLike`` value.
    A campaign house such as TutorialGDI therefore produces as GDI (index 0),
    not as the TutorialGDI list entry.
    """
    player_house = _player_house(authored)
    context = {
        'player_house': player_house,
        'production_house': '',
        'acts_like': None,
        'shared_hostile_houses': [],
    }
    if not player_house:
        return context
    house_values = authored.get(player_house, {})
    houses = authored.get('Houses', {})
    try:
        acts_like = int(house_values.get('ActsLike', -1))
    except (TypeError, ValueError):
        acts_like = -1
    production_house = str(houses.get(str(acts_like), '')).strip()
    if not production_house:
        production_house = player_house
    context['production_house'] = production_house
    context['acts_like'] = acts_like if acts_like >= 0 else None

    player_allies = {
        item.casefold() for item in comma_items(house_values.get('Allies'))
    }
    player_allies.add(player_house.casefold())
    registered_house_names = {
        str(name).strip() for name in houses.values() if str(name).strip()
    }
    active_houses = {player_house.casefold()}
    for list_name in ('Infantry', 'Units', 'Aircraft', 'Structures'):
        for value in authored.get(list_name, {}).values():
            fields = comma_items(value)
            if fields and fields[0] in registered_house_names:
                active_houses.add(fields[0].casefold())
    for values in authored.values():
        team_house = str(values.get('House', '')).strip()
        if team_house in registered_house_names:
            active_houses.add(team_house.casefold())
    for house_name in registered_house_names:
        try:
            node_count = int(authored.get(house_name, {}).get('NodeCount', 0))
        except (TypeError, ValueError):
            node_count = 0
        if node_count > 0:
            active_houses.add(house_name.casefold())
    for house_name in houses.values():
        house_name = str(house_name).strip()
        if not house_name or house_name.casefold() == player_house.casefold():
            continue
        if house_name.casefold() not in active_houses:
            continue
        other = authored.get(house_name)
        if not other:
            continue
        try:
            other_acts_like = int(other.get('ActsLike', -2))
        except (TypeError, ValueError):
            continue
        if other_acts_like != acts_like:
            continue
        other_allies = {
            item.casefold() for item in comma_items(other.get('Allies'))
        }
        friendly = (
            house_name.casefold() in player_allies
            or player_house.casefold() in other_allies
            or other.get('PlayerControl', '').casefold() in {'yes', 'true', '1'}
            or other.get('MultiplayPassive', '').casefold() in {'yes', 'true', '1'}
        )
        if not friendly:
            context['shared_hostile_houses'].append(house_name)
    return context


def _production_house_types(authored, configured_houses):
    """Resolve scenario Houses to the HouseType masks used by factories."""
    houses = authored.get('Houses', {})
    house_names = {
        str(name).strip().casefold(): str(name).strip()
        for name in houses.values()
        if str(name).strip()
    }
    resolved = []
    for configured in configured_houses or ():
        configured = str(configured or '').strip()
        if not configured:
            continue
        scenario_house = house_names.get(configured.casefold(), configured)
        try:
            acts_like = int(authored.get(scenario_house, {}).get('ActsLike', -1))
        except (TypeError, ValueError):
            acts_like = -1
        production_house = str(houses.get(str(acts_like), '')).strip()
        if not production_house:
            production_house = house_names.get(configured.casefold(), '')
        if (
            production_house
            and production_house.casefold()
            not in {house.casefold() for house in resolved}
        ):
            resolved.append(production_house)
    return tuple(resolved)


def production_infrastructure_rewards(
    rewards,
    *,
    enabled,
    production_context,
    mission=None,
    source_sections=None,
):
    """Provide base essentials and factories needed by earned unit access.

    Power and refining never require rewards. Factories become buildable when
    their unit category is earned, including replacements for starting
    factories. Naval yards remain limited to missions that naturally enable
    them. A construction yard remains the physical gate for production.
    """
    if not enabled:
        return []
    catalogue = catalogue_by_id()
    production_types = set()
    for reward in rewards or ():
        if not reward.get('dta_production_access'):
            continue
        target = catalogue.get(str(reward.get('unit') or '').upper(), {})
        category = target.get('category')
        if category == 'infantry':
            production_types.add('infantry')
        elif category == 'aircraft':
            production_types.add('air')
        elif category == 'vehicles':
            production_types.add(
                'naval' if target.get('naval') else 'vehicles'
            )

    source_family = str(
        production_context.get('original_production_house')
        or production_context.get('production_house')
        or ''
    ).casefold()
    family_buildings = PRODUCTION_BUILDINGS.get(source_family, {})
    primary_buildings = PRIMARY_PRODUCTION_BUILDINGS.get(source_family, {})
    selected_buildings = list(zip(
        ('power', 'refinery'), BASE_INFRASTRUCTURE.get(source_family, ())
    ))
    for production_type in PRODUCTION_TYPE_ORDER:
        if production_type not in production_types:
            continue
        configured_ids = {
            str(building_id).upper()
            for building_id in family_buildings.get(production_type, ())
            if str(building_id).strip()
        }
        building_id = str(primary_buildings.get(production_type) or '').upper()
        if building_id not in configured_ids:
            building_id = min(configured_ids, default='')
        if (
            building_id
            and (
                production_type != 'naval'
                or mission is None
                or _naval_factory_naturally_available(
                    mission, building_id, production_context,
                    source_sections=source_sections,
                )
            )
        ):
            selected_buildings.append((production_type, building_id))
    return [
        {
            'name': f'Runtime access to {building_id}',
            'description': (
                'Makes exactly one matching current-faction production '
                'building available without authored technology prerequisites.'
            ),
            'rules': {building_id: {'TechLevel': '1'}},
            'factions': [],
            'kind': 'unit_access',
            'unit': building_id,
            'dta_production_access': True,
            'access_category': 'infrastructure',
            'production_family': source_family,
            'production_type': production_type,
            '_runtime_canonical': True,
        }
        for production_type, building_id in selected_buildings
    ]


def _naval_factory_naturally_available(
    mission,
    building_id,
    production_context,
    *,
    source_sections=None,
):
    """Return whether the authored mission enables this player's naval yard."""
    if mission.get('skirmish'):
        # Skirmish has no authored player House/TechLevel. Use the effective
        # lobby overlays and spawn tech level before personal masks are added.
        if source_sections is None:
            return False
        authored = {}
        combined = source_sections
    else:
        source = mission_source_path(mission.get('scenario'))
        installed = ini_sections(GAME_ROOT / 'INI' / 'Rules.ini')
        if mission.get('required_addon'):
            enhance_path = GAME_ROOT / 'INI' / 'Enhance.ini'
            if enhance_path.is_file():
                installed = _merged_sections(installed, ini_sections(enhance_path))
        authored = ini_sections(source)
        combined = _merged_sections(installed, authored)
    values = effective_section(combined, building_id)
    if str(values.get('Factory') or '').casefold() != 'unittype':
        return False

    player_house = str(production_context.get('player_house') or '')
    production_house = str(
        production_context.get('original_production_house')
        or production_context.get('production_house')
        or ''
    )
    try:
        player_tech_level = int(float(
            mission.get('skirmish_tech_level', -1) if mission.get('skirmish')
            else authored.get(player_house, {}).get('TechLevel', -1)
        ))
        factory_tech_level = int(float(values.get('TechLevel', -1)))
    except (TypeError, ValueError):
        return False
    return (
        _can_player_produce(values, production_house)
        and factory_tech_level <= player_tech_level
    )


def _active_house_names(authored):
    registered = {
        str(name).strip()
        for name in authored.get('Houses', {}).values()
        if str(name).strip()
    }
    active = set()
    for list_name in ('Infantry', 'Units', 'Aircraft', 'Structures'):
        for value in authored.get(list_name, {}).values():
            fields = comma_items(value)
            if fields and fields[0] in registered:
                active.add(fields[0])
    for values in authored.values():
        house = str(values.get('House', '')).strip()
        if house in registered:
            active.add(house)
    for house in registered:
        try:
            nodes = int(authored.get(house, {}).get('NodeCount', 0))
        except (TypeError, ValueError):
            nodes = 0
        if nodes > 0:
            active.add(house)
    player = _player_house(authored)
    if player:
        active.add(player)
    return active


def _house_index_by_name(authored):
    return {
        str(name).strip().casefold(): int(index)
        for index, name in authored.get('Houses', {}).items()
        if str(index).isdigit() and str(name).strip()
    }


def _house_name_by_index(authored):
    return {
        int(index): str(name).strip()
        for index, name in authored.get('Houses', {}).items()
        if str(index).isdigit() and str(name).strip()
    }


def _house_acts_like(authored, house_name):
    try:
        return int(authored.get(house_name, {}).get('ActsLike', -1))
    except (TypeError, ValueError):
        return -1


def _append_house_mask(value, source_house, isolated_house):
    houses = list(comma_items(value))
    if source_house.casefold() not in {
        house.casefold() for house in houses
    }:
        return None
    if isolated_house.casefold() not in {
        house.casefold() for house in houses
    }:
        houses.append(isolated_house)
    return ','.join(houses)


def player_production_isolation_rules(mission, rule_overlays=None):
    """Give shared campaign houses distinct Vinifera production masks.

    Vinifera evaluates TechnoType house masks through ``ActsLike``. When the
    player and a hostile scenario house share one bit, reward clones cannot be
    restricted to the player while both keep that bit. Rebase the smaller side
    of the collision onto an otherwise unique HouseType bit already registered
    by the mission, then copy its previous Owner/Required/Forbidden membership
    to the new bit. Exact scenario-house names, placed objects, teams, triggers,
    alliances, and scripts remain unchanged.
    """
    source = mission_source_path(mission.get('scenario'))
    installed = ini_sections(GAME_ROOT / 'INI' / 'Rules.ini')
    authored = ini_sections(source)
    original_context = _player_production_context(authored)
    report = {
        **original_context,
        'original_player_house': original_context['player_house'],
        'original_production_house': original_context['production_house'],
        'original_acts_like': original_context['acts_like'],
        'original_shared_hostile_houses': list(
            original_context['shared_hostile_houses']
        ),
        'isolation_applied': False,
        'isolated_houses': [],
        'isolation_error': '',
    }
    shared_houses = list(original_context['shared_hostile_houses'])
    if not shared_houses:
        return {}, report

    houses_by_index = _house_name_by_index(authored)
    indices_by_house = _house_index_by_name(authored)
    active_houses = _active_house_names(authored)
    active_house_keys = {house.casefold() for house in active_houses}
    player_house = original_context['player_house']
    source_index = original_context['acts_like']
    source_production_house = original_context['production_house']
    player_index = indices_by_house.get(player_house.casefold(), -1)
    shared_indices = {
        house: indices_by_house.get(house.casefold(), -1)
        for house in shared_houses
    }
    forced_player_house_type = str(
        MISSION_PLAYER_PRODUCTION_ISOLATION_HOUSE_TYPES.get(
            str(mission.get('code') or '').upper(), ''
        )
    ).strip()

    # A canonical hostile HouseType cannot move to its own bit because it is
    # already using that bit. In custom-player missions, moving the one player
    # house is both smaller and safer than moving every hostile house. Reviewed
    # exceptions also keep AI houses on canonical bits required by their logic.
    move_player = bool(forced_player_house_type) or (
        player_index >= 0
        and player_index != source_index
        and any(index == source_index for index in shared_indices.values())
    )
    targets = [player_house] if move_player else shared_houses
    reserved_indices = {
        _house_acts_like(authored, house)
        for house in active_houses
        if _house_acts_like(authored, house) >= 0
    }
    assigned_indices = set()
    assignments = []
    for target in targets:
        target_index = indices_by_house.get(target.casefold(), -1)
        other_active_indices = {
            _house_acts_like(authored, house)
            for house in active_houses
            if house.casefold() != target.casefold()
            and _house_acts_like(authored, house) >= 0
        }
        candidate = target_index
        if target == player_house and forced_player_house_type:
            candidate = indices_by_house.get(
                forced_player_house_type.casefold(), -1
            )
        if (
            candidate < 0
            or candidate >= 31
            or candidate == source_index
            or candidate in other_active_indices
            or candidate in assigned_indices
        ):
            candidate = -1 if forced_player_house_type else next((
                index
                for index, house in sorted(houses_by_index.items())
                if house.casefold() not in active_house_keys
                and 0 <= index < 31
                and index not in reserved_indices
                and index not in assigned_indices
                and index != source_index
            ), -1)
        if candidate < 0:
            report['isolation_error'] = (
                f'no unique HouseType bit is available for {target}'
                + (
                    f' through {forced_player_house_type}'
                    if forced_player_house_type else ''
                )
            )
            return {}, report
        assigned_indices.add(candidate)
        assignments.append({
            'house': target,
            'old_acts_like': _house_acts_like(authored, target),
            'new_acts_like': candidate,
            'old_production_house': source_production_house,
            'new_production_house': houses_by_index[candidate],
        })

    rules = {}
    combined = _merged_sections(installed, authored)
    if rule_overlays:
        # Translate the final essential-unit permissions as well as authored
        # rules. Applying essentials afterward would erase the isolated bit
        # from native Chinook and MCV ownership/requirements.
        combined = _merged_sections(combined, rule_overlays)
    for assignment in assignments:
        rules.setdefault(assignment['house'], {})['ActsLike'] = str(
            assignment['new_acts_like']
        )
        old_house = assignment['old_production_house']
        new_house = assignment['new_production_house']
        for section, values in combined.items():
            for key, value in values.items():
                if key.casefold() not in HOUSE_MASK_FIELDS:
                    continue
                current = rules.get(section, {}).get(key, value)
                translated = _append_house_mask(
                    current, old_house, new_house
                )
                if translated is not None and translated != current:
                    rules.setdefault(section, {})[key] = translated

    isolated_authored = _merged_sections(authored, rules)
    isolated_context = _player_production_context(isolated_authored)
    if isolated_context['shared_hostile_houses']:
        report['isolation_error'] = (
            'production mask collision remains after isolation'
        )
        return {}, report
    report.update(isolated_context)
    report['isolation_applied'] = True
    report['isolated_houses'] = assignments
    return rules, report


def _allied_helper_context(authored, player_context):
    """Return AI allies whose ActsLike family has no active hostile house."""
    player = player_context['player_house']
    houses = authored.get('Houses', {})
    if not player:
        return {'houses': {}, 'families': {}}
    active = _active_house_names(authored)
    player_allies = {
        item.casefold()
        for item in comma_items(authored.get(player, {}).get('Allies'))
    }
    player_allies.add(player.casefold())
    friendly = {player.casefold()}
    for house in active:
        other_allies = {
            item.casefold()
            for item in comma_items(authored.get(house, {}).get('Allies'))
        }
        if house.casefold() in player_allies or player.casefold() in other_allies:
            friendly.add(house.casefold())

    family_by_house = {}
    members_by_family = {}
    for house in active:
        try:
            acts_like = int(authored.get(house, {}).get('ActsLike', -1))
        except (TypeError, ValueError):
            continue
        family = str(houses.get(str(acts_like), '')).strip()
        if not family:
            continue
        family_by_house[house.casefold()] = family
        members_by_family.setdefault(family.casefold(), set()).add(house.casefold())

    safe_families = {
        family
        for family, members in members_by_family.items()
        if members.issubset(friendly)
    }
    helper_houses = {
        house.casefold(): family_by_house[house.casefold()]
        for house in active
        if (
            house.casefold() != player.casefold()
            and house.casefold() in friendly
            and family_by_house.get(house.casefold(), '').casefold()
            in safe_families
            and authored.get(house, {}).get('PlayerControl', '').casefold()
            not in {'yes', 'true', '1'}
            and authored.get(house, {}).get('MultiplayPassive', '').casefold()
            not in {'yes', 'true', '1'}
        )
    }
    canonical_names = {house.casefold(): house for house in active}
    families = {}
    for house, family in helper_houses.items():
        families.setdefault(family, set()).add(canonical_names[house])
    return {'houses': helper_houses, 'families': families}


def _derived_techno_ids(sections, unit_id):
    """Return the canonical type and its explicit AI-only aliases."""
    unit_id = str(unit_id or '').upper()
    lookup = {
        str(name).casefold(): (str(name), values)
        for name, values in sections.items()
    }
    registered = {
        str(value).strip()
        for list_name in ('InfantryTypes', 'VehicleTypes', 'AircraftTypes')
        for value in sections.get(list_name, {}).values()
        if str(value).strip()
    }
    matches = {unit_id}
    for candidate in registered:
        item = lookup.get(candidate.casefold())
        if item is None:
            continue
        base = str(
            item[1].get('BaseSection') or item[1].get('$Inherits') or ''
        ).strip()
        if base.casefold() != unit_id.casefold():
            continue
        candidate_values = effective_section(sections, candidate)
        if str(
            candidate_values.get('Buildability', '')
        ).casefold() == 'aionly':
            matches.add(candidate.upper())
    return matches


def _helper_unit_references(authored, sections, unit_id, helper_context):
    """Find helper placements and helper-exclusive TaskForce entries."""
    unit_id = str(unit_id or '').upper()
    # Gameplay subtypes remain distinct mission identities. Replacing surfaced
    # submarines (SSS/SMSUB) or cinematic variants with their parent's clone
    # destroys authored transitions and exact TaskForce composition. Only
    # explicit AI-only aliases are safe to collapse onto the canonical clone.
    reference_ids = _derived_techno_ids(sections, unit_id)
    house_families = helper_context['houses']
    by_family = {
        family: {'placements': [], 'taskforce_entries': []}
        for family in helper_context['families']
    }
    for section in ('Infantry', 'Units', 'Aircraft'):
        for key, value in authored.get(section, {}).items():
            fields = comma_items(value)
            if len(fields) < 2 or fields[1].upper() not in reference_ids:
                continue
            family = house_families.get(fields[0].casefold())
            if family:
                by_family[family]['placements'].append({
                    'section': section,
                    'key': key,
                    'house': fields[0],
                    'source_type': fields[1].upper(),
                })

    consumers = {}
    for section, values in authored.items():
        taskforce = str(values.get('TaskForce', '')).strip()
        house = str(values.get('House', '')).strip().casefold()
        if taskforce:
            consumers.setdefault(taskforce.casefold(), set()).add(house)
    for taskforce, team_houses in consumers.items():
        families = {
            house_families[house]
            for house in team_houses
            if house in house_families
        }
        if len(families) != 1 or any(
            house not in house_families for house in team_houses
        ):
            continue
        family = next(iter(families))
        section_name = next(
            (
                name for name in authored
                if name.casefold() == taskforce
            ),
            '',
        )
        for key, value in authored.get(section_name, {}).items():
            fields = comma_items(value)
            if len(fields) >= 2 and fields[1].upper() in reference_ids:
                by_family[family]['taskforce_entries'].append({
                    'section': section_name,
                    'key': key,
                    'source_type': fields[1].upper(),
                })
    return by_family


def _rewrite_player_taskforces(
    rules,
    report,
    installed,
    authored,
    output_by_source,
    player_house,
    occupied,
    list_offsets,
):
    """Route player reinforcement teams through player production clones.

    Campaign reinforcements are usually created from TaskForces rather than
    from the map's placement lists. Keep an exclusively player-owned
    TaskForce in place. If one is shared with another house, clone it and
    retarget only the player's TeamTypes.
    """
    player_key = str(player_house or '').casefold()
    replacements = {
        str(source).upper(): str(output)
        for source, output in output_by_source.items()
        if str(source).upper() != str(output).upper()
    }
    if not player_key or not replacements:
        report['player_taskforce_routes'] = []
        return

    section_names = {name.casefold(): name for name in authored}
    consumers = {}
    for team_section, values in authored.items():
        taskforce = str(values.get('TaskForce') or '').strip()
        if not taskforce:
            continue
        consumers.setdefault(taskforce.casefold(), []).append({
            'section': team_section,
            'house': str(values.get('House') or '').strip(),
        })

    routes = []
    for taskforce_key, team_consumers in consumers.items():
        player_consumers = [
            item for item in team_consumers
            if item['house'].casefold() == player_key
        ]
        if not player_consumers:
            continue
        taskforce_section = section_names.get(taskforce_key, '')
        if not taskforce_section:
            continue

        rewritten_values = dict(authored.get(taskforce_section, {}))
        rewritten_entries = []
        for key, value in authored.get(taskforce_section, {}).items():
            fields = list(comma_items(value))
            if len(fields) < 2:
                continue
            output_id = replacements.get(fields[1].upper())
            if not output_id:
                continue
            source_id = fields[1].upper()
            fields[1] = output_id
            rewritten_values[key] = ','.join(fields)
            rewritten_entries.append({
                'section': taskforce_section,
                'key': key,
                'source_type': source_id,
                'output_type': output_id,
            })
        if not rewritten_entries:
            continue

        player_exclusive = len(player_consumers) == len(team_consumers)
        output_taskforce = taskforce_section
        retargeted_teams = []
        if player_exclusive:
            for entry in rewritten_entries:
                rules.setdefault(taskforce_section, {})[entry['key']] = (
                    rewritten_values[entry['key']]
                )
        else:
            output_taskforce = _clone_id(
                taskforce_section, 'PLAYER_TF', occupied
            )
            rules[output_taskforce] = rewritten_values
            list_key = _next_list_key(
                installed, authored, 'TaskForces', list_offsets
            )
            rules.setdefault('TaskForces', {})[list_key] = output_taskforce
            for consumer in player_consumers:
                rules.setdefault(consumer['section'], {})['TaskForce'] = (
                    output_taskforce
                )
                retargeted_teams.append(consumer['section'])

        report['map_objects_rewritten'] += len(rewritten_entries)
        routes.append({
            'source_taskforce': taskforce_section,
            'output_taskforce': output_taskforce,
            'player_exclusive': player_exclusive,
            'teamtypes_retargeted': retargeted_teams,
            'entries_rewritten': rewritten_entries,
        })
    report['player_taskforce_routes'] = routes


def _preserve_scripted_deploy_identities(
    mission, rules, report, installed, authored, combined, occupied, list_offsets,
):
    """Keep reviewed cinematic deployment checks on their native yard type.

    The scripted mobile clone retains its buffs, including cloak. Its native
    yard lets the authored cutscene and ownership transfer run unchanged.
    Factory-produced MCVs retain their separate buffed deployment route.
    """
    routes = []
    configured = MISSION_SCRIPTED_NATIVE_DEPLOY_TASKFORCES.get(
        str(mission.get('code') or '').upper(), {}
    )
    for taskforce, unit_ids in configured.items():
        for key, value in authored.get(taskforce, {}).items():
            native_fields = list(comma_items(value))
            if len(native_fields) != 2 or native_fields[1].upper() not in unit_ids:
                continue
            current = rules.get(taskforce, {}).get(key, value)
            fields = list(comma_items(current))
            if len(fields) != 2 or fields[1] == native_fields[1]:
                continue
            source = native_fields[1].upper()
            native_deploy = effective_section(combined, source).get('DeploysInto')
            clone_values = rules.get(fields[1], {})
            if not native_deploy or clone_values.get('DeploysInto') == native_deploy:
                continue
            scripted_output = _clone_id(source, 'SCRIPTED', occupied)
            rules[scripted_output] = {
                **clone_values,
                'DeploysInto': native_deploy,
                'TechLevel': '-1',
                'CrateGoodie': 'no',
            }
            list_key = _next_list_key(
                installed, authored, 'VehicleTypes', list_offsets
            )
            rules.setdefault('VehicleTypes', {})[list_key] = scripted_output
            fields[1] = scripted_output
            rules.setdefault(taskforce, {})[key] = ','.join(fields)
            routes.append({
                'taskforce': taskforce,
                'key': key,
                'source_type': source,
                'output_type': scripted_output,
                'deploys_into': native_deploy,
            })
    report['scripted_native_deploy_routes'] = routes


def _add_forbidden_house(rules, unit_id, values, production_house):
    existing = list(comma_items(
        rules.get(unit_id, {}).get(
            'ForbiddenHouses', values.get('ForbiddenHouses')
        )
    ))
    if production_house.casefold() not in {
        item.casefold() for item in existing
    }:
        existing.append(production_house)
    rules.setdefault(unit_id, {})['ForbiddenHouses'] = ','.join(existing)


def _can_player_produce(values, production_house):
    player = production_house.casefold()
    owners = {item.casefold() for item in comma_items(values.get('Owner'))}
    required = {
        item.casefold() for item in comma_items(values.get('RequiredHouses'))
    }
    forbidden = {
        item.casefold() for item in comma_items(values.get('ForbiddenHouses'))
    }
    try:
        tech_level = int(values.get('TechLevel', -1))
    except (TypeError, ValueError):
        tech_level = -1
    return (
        player in owners
        and (not required or player in required)
        and player not in forbidden
        and tech_level >= 0
    )


def mission_assistance_rewards(
    mission,
    rewards,
    stacks,
    access_randomized=False,
    production_context=None,
    rule_overlays=None,
):
    """Build temporary retry buffs for player-accessible DTA mobile types."""
    stacks = mission_assistance_stack_count(stacks)
    if not stacks:
        return [], []

    source = mission_source_path(mission.get('scenario'))
    installed = ini_sections(GAME_ROOT / 'INI' / 'Rules.ini')
    authored = ini_sections(source)
    combined = _merged_sections(installed, authored)
    if rule_overlays:
        combined = _merged_sections(combined, rule_overlays)
    context = (
        dict(production_context)
        if production_context is not None
        else _player_production_context(authored)
    )
    player_house = str(context.get('player_house') or '').casefold()
    production_house = str(context.get('production_house') or '')
    catalogue = catalogue_by_id()
    unit_ids = {
        str(reward.get('unit') or '').upper()
        for reward in rewards or ()
        if reward.get('dta_production_access')
    }

    for unit_id, target in catalogue.items():
        if (
            not target.get('rewardable')
            or target.get('duplicate_of')
            or target.get('category') not in {'infantry', 'vehicles', 'aircraft'}
        ):
            continue
        producible = _can_player_produce(
            effective_section(combined, unit_id), production_house
        )
        if (
            (not access_randomized and producible)
            or (unit_id in ALWAYS_AVAILABLE_MOBILE_IDS and producible)
        ):
            unit_ids.add(unit_id)

    # Exact player-owned starting units receive placement-only clones when
    # they are not normally producible. Authored enemy and scripted identities
    # remain untouched.
    for section in ('Infantry', 'Units', 'Aircraft'):
        for value in authored.get(section, {}).values():
            fields = comma_items(value)
            if (
                len(fields) >= 2
                and fields[0].casefold() == player_house
                and fields[1].upper() in catalogue
            ):
                unit_ids.add(fields[1].upper())

    assistance = [
        {
            'kind': 'buff',
            'unit': unit_id,
            'buff_type': buff_type,
            'global_buff': False,
            'dta_production_clone': True,
            'mission_assistance': True,
        }
        for unit_id in sorted(unit_ids)
        for _ in range(stacks)
        for buff_type in MISSION_ASSISTANCE_BUFF_TYPES
    ]
    return assistance, sorted(unit_ids)


def _unit_overrides(values, counts, target):
    overrides = {}
    if counts['rapid_rearm'] and target.get('category') == 'aircraft' and target.get('rearm_rate', 0) > 0:
        rate = float(values.get('ReloadRate', target['rearm_rate']))
        if rate > 0 and float(values.get('Ammo', target.get('ammo', 0))) > 0:
            overrides['ReloadRate'] = _number(stacked_aircraft_reload_rate(rate, counts['rapid_rearm']))
    if counts['build_limit']:
        try:
            base_limit = int(float(values.get('BuildLimit', 0)))
        except (TypeError, ValueError):
            base_limit = 0
        if base_limit <= 0:
            base_limit = int(target.get('build_limit', 0))
        if base_limit > 0:
            overrides['BuildLimit'] = str(
                base_limit + int(counts['build_limit'])
            )
    if counts['production'] or counts['shop_production']:
        try:
            base = float(values.get('BuildTimeMultiplier', 1.0))
        except (TypeError, ValueError):
            base = 1.0
        final = (
            base * stacking_multiplier('production', counts['production'])
            / (1 + counts['shop_production'] / 10)
        )
        if final != base:
            overrides['BuildTimeMultiplier'] = _number(final)
    if counts['cost'] or counts['shop_cost']:
        try:
            base_cost = int(float(values.get('Cost')))
            final_cost = stacked_cost(values.get('Cost'), counts['cost'])
            if final_cost > 0:
                final_cost = max(1, int(round(
                    final_cost * (1 - counts['shop_cost'] / 10)
                )))
            if final_cost != base_cost:
                overrides['Cost'] = str(final_cost)
        except (TypeError, ValueError):
            pass
    if (counts['speed'] or counts['shop_speed']) and supports_movement_speed_buff(target):
        try:
            base_speed = int(round(float(target.get('speed', 0))))
            final_speed = capped_movement_speed(target, counts['speed'])
            if counts['shop_speed']:
                ceiling = movement_speed_ceiling(target)
                if ceiling is not None:
                    final_speed = min(
                        max(base_speed, ceiling),
                        int(round(final_speed * (1 + counts['shop_speed'] / 10))),
                    )
            if base_speed > 0 and final_speed > base_speed:
                overrides['Speed'] = str(final_speed)
        except (TypeError, ValueError):
            pass
    durability_multiplier = 1.0
    if counts['armor']:
        durability_multiplier /= stacking_multiplier('armor', counts['armor'])
    if counts['health']:
        durability_multiplier *= stacking_multiplier('health', counts['health'])
    if counts['shop_armor']:
        durability_multiplier *= 1 + counts['shop_armor'] / 10
    if durability_multiplier != 1.0:
        scaled = _scaled_integer(
            values.get('Strength'),
            durability_multiplier,
        )
        try:
            base_strength = int(float(values.get('Strength')))
        except (TypeError, ValueError):
            base_strength = None
        if scaled is not None and scaled != base_strength:
            overrides['Strength'] = str(scaled)
    if counts['sight']:
        scaled = _scaled_integer(values.get('Sight'), 1.0)
        if scaled is not None:
            final_sight = capped_sight_range(
                {'sight': scaled}, counts['sight']
            )
            if final_sight > scaled:
                overrides['Sight'] = str(final_sight)
    if counts['ammo']:
        scaled = _scaled_integer(values.get('Ammo'), 1.0)
        if scaled is not None and scaled > 0:
            overrides['Ammo'] = str(
                scaled + int(stacking_amount('ammo', counts['ammo']))
            )
    if counts['passenger_capacity']:
        scaled = _scaled_integer(values.get('Passengers'), 1.0)
        if scaled is not None and scaled > 0:
            overrides['Passengers'] = str(
                scaled + int(counts['passenger_capacity'])
            )
    if (
        counts['cloak']
        and values.get('Cloakable', '').casefold() not in {'yes', 'true', '1'}
    ):
        overrides['Cloakable'] = 'yes'
        overrides['CloakingSpeed'] = '1'
    if (
        counts['sensors']
        and values.get('Sensors', '').casefold() not in {'yes', 'true', '1'}
    ):
        overrides['Sensors'] = 'yes'
    if counts['self_healing']:
        if target.get('category') == 'defenses':
            overrides['SelfHealing'] = 'yes'
        else:
            veteran_key = next(
                (
                    key for key in values
                    if str(key).casefold() == 'veteranabilities'
                ),
                'VeteranAbilities',
            )
            abilities = list(comma_items(values.get(veteran_key)))
            if 'self_heal' not in {
                str(ability).casefold() for ability in abilities
            }:
                abilities.append('SELF_HEAL')
                overrides[veteran_key] = ','.join(abilities)
            if counts['self_healing'] >= int(
                target.get('self_healing_unlock_stacks', 2)
            ):
                overrides['SelfHealing'] = 'yes'
    if counts['self_healing_cap']:
        overrides['SelfHealingCap'] = '100%'
    if counts['self_healing_rate']:
        overrides['SelfHealingRate'] = _number(stacked_self_heal_rate(
            counts['self_healing_rate'],
            values.get('SelfHealingRate') or target.get('self_healing_rate'),
        ))
    ground_unit = target.get('category') == 'infantry' or (
        target.get('category') == 'vehicles' and not target.get('naval')
    )
    if (
        counts['tiberium_adaptation']
        and ground_unit
        and not target.get('tiberium_heal')
    ):
        overrides['TiberiumHeal'] = 'yes'
    if (
        counts['hazmat_equipment']
        and target.get('category') == 'infantry'
        and not target.get('tiberium_proof')
    ):
        overrides['TiberiumProof'] = 'yes'
    if (
        counts['veinproof_armor']
        and ground_unit
        and not target.get('immune_to_veins')
    ):
        overrides['ImmuneToVeins'] = 'yes'
    if counts['amphibious']:
        overrides.update(amphibious_drive_overrides(values, target))
    return overrides


def _target_with_effective_rules(target, values, *, source_sections=None):
    """Overlay clone-relevant catalogue metadata with active runtime rules."""
    effective = dict(target or {})
    if source_sections is not None:
        effective['rearm_rate'] = docked_reload_time(source_sections, effective.get('category'), values)
    for output_key, rule_key in (
        ('speed', 'Speed'),
        ('strength', 'Strength'),
        ('sight', 'Sight'),
        ('ammo', 'Ammo'),
        ('passengers', 'Passengers'),
    ):
        try:
            effective[output_key] = int(float(values.get(rule_key)))
        except (TypeError, ValueError):
            pass
    try:
        effective['build_limit'] = max(
            int(effective.get('build_limit', 0)),
            int(float(values.get('BuildLimit', 0))),
        )
    except (TypeError, ValueError):
        pass
    for output_key, rule_key in (
        ('armor', 'Armor'),
        ('movement_zone', 'MovementZone'),
        ('speed_type', 'SpeedType'),
        ('primary_weapon', 'Primary'),
        ('secondary_weapon', 'Secondary'),
        ('deploys_into', 'DeploysInto'),
        ('undeploys_into', 'UndeploysInto'),
    ):
        if rule_key in values:
            effective[output_key] = values[rule_key]
    flag_values = {key.casefold(): value for key, value in values.items()}
    for stat, rule in (
        ('naval', 'naval'),
        ('is_dropship', 'isdropship'),
        ('tiberium_heal', 'tiberiumheal'),
        ('tiberium_proof', 'tiberiumproof'),
        ('immune_to_veins', 'immunetoveins'),
    ):
        if rule in flag_values:
            effective[stat] = str(flag_values[rule]).strip().casefold() in {
                'yes', 'true', '1',
            }
    return effective


def _weapon_overrides(values, counts):
    overrides = {}
    if values.get('Spawner', '').casefold() in {'yes', 'true', '1'}:
        return overrides
    if counts['damage'] or counts['shop_damage']:
        try:
            base_damage = int(float(values.get('Damage')))
            if base_damage > 0:
                final_damage = stacked_weapon_damage(
                    values.get('Damage'), counts['damage']
                )
                final_damage = max(1, int(round(
                    final_damage * (1 + counts['shop_damage'] / 10)
                )))
                if final_damage != base_damage:
                    overrides['Damage'] = str(final_damage)
        except (TypeError, ValueError):
            pass
    if (
        counts['burst_fire']
        and values.get('Spawner', '').casefold() not in {'yes', 'true', '1'}
    ):
        try:
            base_burst = int(float(values.get('Burst', 1)))
        except (TypeError, ValueError):
            base_burst = 1
        if 2 <= base_burst <= 4:
            final_burst = base_burst + min(
                int(BUFF_EFFECTS['burst_fire']['stack_limit']),
                int(counts['burst_fire']),
            )
            if final_burst > base_burst:
                overrides['Burst'] = str(final_burst)
    if counts['reload'] or counts['shop_reload']:
        try:
            base_rof = int(float(values.get('ROF')))
            final_rof = stacked_weapon_rof(
                values.get('ROF'), counts['reload']
            )
            minimum = min(
                base_rof,
                max(1, int(BUFF_EFFECTS['reload'].get('minimum_value', 1))),
            )
            final_rof = max(minimum, int(round(
                final_rof / (1 + counts['shop_reload'] / 10)
            )))
            if final_rof != base_rof:
                overrides['ROF'] = str(final_rof)
        except (TypeError, ValueError):
            pass
    if counts['range']:
        try:
            base_range = float(values.get('Range', 0))
        except (TypeError, ValueError):
            base_range = 0
        if base_range > 0:
            extra_range = stacking_amount('range', counts['range'])
            overrides['Range'] = _number(
                base_range + extra_range
            )
            # Cannon projectiles (including Mammoth shells) expire at their
            # separate travel limit. Preserve its margin over weapon range.
            try:
                projectile_range = float(values.get('ProjectileRange', 0))
            except (TypeError, ValueError):
                projectile_range = 0
            if projectile_range > 0:
                overrides['ProjectileRange'] = _number(projectile_range + extra_range)
    return overrides


def _warhead_overrides(values, counts):
    """Return isolated Vinifera CellSpread changes for area-capable warheads."""
    if not counts['area']:
        return {}
    try:
        base_spread = float(values.get('CellSpread', -1))
        if base_spread < 0:
            base_spread = float(values.get('Spread', 0)) / 128.0
    except (TypeError, ValueError):
        return {}
    # Tiny legacy spreads are impact falloff, not a meaningful blast. Only
    # expand warheads whose native spread meets the configured AoE threshold.
    if base_spread < float(BUFF_EFFECTS['area']['minimum_native_spread']):
        return {}
    return {
        'CellSpread': _number(
            base_spread + stacking_amount('area', counts['area'])
        ),
    }


def _effective_buff_counts(values, target, counts, combined):
    """Discard legacy or inapplicable buffs before deciding to clone a type."""
    effective = Counter()
    for buff_type, count in counts.items():
        if count <= 0:
            continue
        if target.get('id') == 'DTRK' and buff_type in {'ammo', 'range'}:
            # Saved rewards and mission assistance must never move the
            # suicide trigger away from its target.
            continue
        if target.get('id') == 'DTRK' and buff_type in {'damage', 'area'}:
            if str(values.get('Explosion') or '').casefold() == 'demonuke':
                effective[buff_type] = count
            continue
        single = Counter({buff_type: count})
        if _unit_overrides(values, single, target):
            effective[buff_type] = count
            continue
        if buff_type == 'burst_fire' and any(
            _weapon_overrides(weapon_values, single)
            for weapon_key in WEAPON_KEYS
            if (weapon_id := str(values.get(weapon_key) or '').strip())
            and (weapon_values := effective_section(combined, weapon_id))
        ):
            effective[buff_type] = count
            continue
        if buff_type not in {
            'damage', 'range', 'reload', 'area', 'shop_damage', 'shop_reload',
        }:
            continue
        for weapon_key in WEAPON_KEYS:
            weapon_id = str(values.get(weapon_key) or '').strip()
            if not weapon_id:
                continue
            weapon_values = effective_section(combined, weapon_id)
            if _weapon_overrides(weapon_values, single):
                effective[buff_type] = count
                break
            if buff_type == 'area':
                try:
                    positive_damage = float(weapon_values.get('Damage', 0)) > 0
                except (TypeError, ValueError):
                    positive_damage = False
                warhead_id = str(weapon_values.get('Warhead') or '').strip()
                if (
                    positive_damage
                    and warhead_id
                    and _warhead_overrides(
                        effective_section(combined, warhead_id), single
                    )
                ):
                    effective[buff_type] = count
                    break
    return effective


def _rewrite_building_references(rules, report, catalogue, combined):
    """Make original and cloned structures equivalent for player tech checks."""
    report['ai_trigger_routes'] = []
    outputs_by_source = {}
    helper_outputs_by_source = {}
    for item in report['applied']:
        routes = [(item['unit'], item['output_type'])]
        linked = item.get('linked_deploy_route')
        if linked:
            routes.append((linked['source_type'], linked['output_type']))
        for helper_route in item.get('allied_helper_routes', ()):
            routes.append((item['unit'], helper_route['output_type']))
            helper_outputs_by_source.setdefault(
                item['unit'].upper(), []
            ).append(helper_route['output_type'])
            helper_linked = helper_route.get('linked_deploy_route')
            if helper_linked:
                routes.append((
                    helper_linked['source_type'],
                    helper_linked['output_type'],
                ))
                helper_outputs_by_source.setdefault(
                    helper_linked['source_type'].upper(), []
                ).append(helper_linked['output_type'])
        for source, output in routes:
            if source.upper() != output.upper():
                outputs_by_source.setdefault(source.upper(), []).append(output)

    # These lists also drive human production checks despite living in [AI].
    # In particular, an MCV's deployed clone must be in BuildConst or the
    # engine rejects every building even while the player owns that yard.
    for section, keys in (
        ('AI', ('BuildConst', 'BuildPower', 'BuildRefinery', 'BuildBarracks',
                'BuildWeapons', 'BuildHelipad', 'BuildNavalYard', 'BuildRadar',
                'BuildTech')),
        ('General', ('BaseUnit',)),
    ):
        for key in keys:
            items = comma_items(combined.get(section, {}).get(key))
            additions = [
                output for source in items
                for output in outputs_by_source.get(source.upper(), ())
            ]
            if additions:
                rules.setdefault(section, {})[key] = ','.join(
                    dict.fromkeys([*items, *additions])
                )

    clone_by_source = {
        source: list(dict.fromkeys(outputs))
        for source, outputs in outputs_by_source.items()
        if catalogue.get(source, {}).get('category') in {'buildings', 'defenses'}
    }
    if not clone_by_source:
        return

    # AITriggerTypes contains an exact TechnoType condition in field 6. DTA
    # missions use this to notice a deployed allied reinforcement MCV and
    # start its base-building teams. Keep the authored trigger and add an
    # equivalent entry for each helper structure clone. Player-only clones do
    # not need these triggers and must not duplicate unrelated AI attacks.
    ai_trigger_clone_by_source = {
        source: list(dict.fromkeys(outputs))
        for source, outputs in helper_outputs_by_source.items()
        if source in clone_by_source
    }
    ai_triggers = combined.get('AITriggerTypes', {})
    occupied_trigger_keys = {
        str(key)
        for key in (
            *ai_triggers.keys(),
            *rules.get('AITriggerTypes', {}).keys(),
        )
    }
    numeric_trigger_keys = [
        int(key) for key in occupied_trigger_keys if key.isdigit()
    ]
    next_trigger_key = max([0, *numeric_trigger_keys]) + 1
    trigger_key_width = max(
        [8, *(len(key) for key in occupied_trigger_keys if key.isdigit())]
    )
    for source_key, value in ai_triggers.items():
        fields = list(comma_items(value))
        if len(fields) < 6:
            continue
        source_type = fields[5].upper()
        for output_type in ai_trigger_clone_by_source.get(source_type, ()):
            while True:
                output_key = str(next_trigger_key).zfill(trigger_key_width)
                next_trigger_key += 1
                if output_key not in occupied_trigger_keys:
                    occupied_trigger_keys.add(output_key)
                    break
            cloned_fields = list(fields)
            cloned_fields[5] = output_type
            rules.setdefault('AITriggerTypes', {})[output_key] = ','.join(
                cloned_fields
            )
            report['ai_trigger_routes'].append({
                'source_key': str(source_key),
                'output_key': output_key,
                'source_type': source_type,
                'output_type': output_type,
            })
    group_by_source = {
        source: f'DTAP{sha1(source.encode("ascii")).hexdigest()[:8].upper()}'
        for source in clone_by_source
    }
    group_rules = rules.setdefault('PrerequisiteGroups', {})
    for source, outputs in clone_by_source.items():
        group_rules[group_by_source[source]] = ','.join([source, *outputs])


    for group_name, value in combined.get('PrerequisiteGroups', {}).items():
        items = comma_items(value)
        additions = [
            output
            for item in items
            for output in clone_by_source.get(item.upper(), ())
        ]
        if additions:
            rules.setdefault('PrerequisiteGroups', {})[group_name] = ','.join(
                dict.fromkeys([*items, *additions])
            )


    factory_clones = {}
    for source, outputs in outputs_by_source.items():
        factory_type = str(
            effective_section(combined, source).get('Factory') or ''
        ).casefold()
        if factory_type:
            factory_clones.setdefault(factory_type, []).extend(outputs)
    category_factory_types = {
        'infantry': 'infantrytype',
        'vehicles': 'unittype',
        'aircraft': 'aircrafttype',
        'buildings': 'buildingtype',
    }
    for item in report['applied']:
        output_ids = [item.get('output_type', '')]
        output_ids.extend(
            route.get('output_type', '')
            for route in item.get('allied_helper_routes', ())
        )
        factory_type = category_factory_types.get(
            catalogue.get(item.get('unit', '').upper(), {}).get('category')
        )
        if not factory_type:
            continue
        additions = factory_clones.get(factory_type, ())
        if not additions:
            continue
        for output_id in output_ids:
            values = rules.get(output_id, {})
            built_at_key = next(
                (key for key in values if key.casefold() == 'builtat'),
                None,
            )
            if not built_at_key:
                continue
            values[built_at_key] = ','.join(dict.fromkeys([
                *comma_items(values.get(built_at_key)),
                *additions,
            ]))

    # DTA's built-in POWER/BARRACKS/FACTORY/etc. groups live in [General].
    # Add cloned buildings without removing map-authored originals.
    general = combined.get('General', {})
    for key, value in general.items():
        if not key.casefold().startswith('prerequisite'):
            continue
        items = comma_items(value)
        additions = [
            output
            for item in items
            for output in clone_by_source.get(item.upper(), ())
        ]
        if additions:
            rules.setdefault('General', {})[key] = ','.join(
                [*items, *additions]
            )

    cloned_outputs = {
        output for outputs in outputs_by_source.values() for output in outputs
    }
    list_reference_keys = {
        'poweredby', 'powersupbuilding', 'clonedat', 'builtat', 'dock',
    }
    for output_id in cloned_outputs:
        values = rules.get(output_id, {})
        for key, value in list(values.items()):
            folded = key.casefold()
            items = comma_items(value)
            if (
                folded in {'prerequisite', 'prerequisiteoverride'}
                or folded.startswith('prerequisite.')
            ):
                values[key] = ','.join(
                    group_by_source.get(item.upper(), item) for item in items
                )
                continue
            if folded not in list_reference_keys:
                continue
            additions = [
                output
                for item in items
                for output in clone_by_source.get(item.upper(), ())
            ]
            if additions:
                values[key] = ','.join([*items, *additions])

    # Native units and buildings must also recognize cloned infrastructure.
    # For example, a buffed MCV must still satisfy an unbuffed barracks' GFACT
    # prerequisite. Originals remain valid, preserving authored AI tech trees.
    for unit_id in catalogue:
        values = effective_section(combined, unit_id)
        for key, value in values.items():
            folded = key.casefold()
            if folded == 'builtat':
                # Permanent core units such as an unbuffed Chinook retain
                # their native identity. Their exact factory whitelist must
                # also accept replacement player infrastructure clones.
                items = comma_items(value)
                additions = [
                    output
                    for item in items
                    for output in clone_by_source.get(item.upper(), ())
                ]
                if additions:
                    rules.setdefault(unit_id, {})[key] = ','.join(
                        dict.fromkeys([*items, *additions])
                    )
                continue
            if not (
                folded in {'prerequisite', 'prerequisiteoverride'}
                or folded.startswith('prerequisite.')
            ):
                continue
            items = comma_items(value)
            rewritten = [
                group_by_source.get(item.upper(), item) for item in items
            ]
            if rewritten != list(items):
                rules.setdefault(unit_id, {})[key] = ','.join(rewritten)


def unit_specific_buff_rules(
    mission,
    rewards,
    access_randomized=False,
    buff_allied_helpers=False,
    unlimited_hero_units=False,
    production_context=None,
    rule_overlays=None,
    production_owner_houses=(),
    allow_foreign_factory_access=False,
    runtime_consumer_unit_ids=(),
    native_direct_unit_ids=(),
    shop_global_buff_levels=None,
    shop_modifier_settings=None,
    source_sections=None,
    human_only_production=False,
    isolated_production_mask=False,
):
    """Build map-local original buffs or player production clones.

    Direct player placements and player-owned reinforcement TaskForces may use
    the player clone. When enabled, isolated allied AI families receive helper
    clones and helper-exclusive TaskForces are rerouted. Enemy placements,
    teams, triggers, and scripts stay original. Reviewed mission-critical
    native identities can opt out of cloning when exact-type Events require
    the player to build that original type.
    """
    from randomizer.rewards.dta_definitions import linked_buff_variant_ids

    source = mission_source_path(mission.get('scenario'))
    installed = ini_sections(GAME_ROOT / 'INI' / 'Rules.ini')
    authored = ini_sections(source) if source_sections is None else source_sections
    player_installed = _merged_sections(installed, player_unit_rule_overlays())
    combined = _merged_sections(player_installed, authored)
    if rule_overlays:
        combined = _merged_sections(combined, rule_overlays)
    enhanced_combined = None
    if mission.get('required_addon'):
        # Map-local clones do not inherit same-ID overrides from Enhance.ini.
        # Flatten every cloned unit/building from the actual enhanced runtime
        # stack so its changed stats, art, weapons, and prerequisites survive.
        enhanced = ini_sections(GAME_ROOT / 'INI' / 'Enhance.ini')
        enhanced_combined = _merged_sections(installed, enhanced)
        enhanced_combined = _merged_sections(enhanced_combined, authored)
        if rule_overlays:
            enhanced_combined = _merged_sections(
                enhanced_combined, rule_overlays
            )
    production_context = (
        dict(production_context)
        if production_context is not None
        else _player_production_context(authored)
    )
    helper_context = (
        _allied_helper_context(authored, production_context)
        if buff_allied_helpers
        else {'houses': {}, 'families': {}}
    )
    player_house = production_context['player_house']
    production_house = production_context['production_house']
    captured_production_houses = _production_house_types(
        combined, production_owner_houses
    )
    registered_houses = {
        value.casefold()
        for list_name in ('HouseTypes', 'Houses')
        for value in (
            list(installed.get(list_name, {}).values())
            + list(authored.get(list_name, {}).values())
        )
    }
    if allow_foreign_factory_access:
        captured_production_houses = tuple(dict.fromkeys((
            *captured_production_houses,
            *(
                house
                for house in ('GDI', 'Nod', 'Allies', 'Soviet')
                if house.casefold() in registered_houses
            ),
        )))
    access_owner_houses = tuple(dict.fromkeys((
        production_house,
        *captured_production_houses,
    )))
    report = {
        'player_house': player_house,
        'production_house': production_house,
        'acts_like': production_context['acts_like'],
        'shared_hostile_houses': production_context['shared_hostile_houses'],
        'allied_helper_houses': sorted(helper_context['houses']),
        'allied_helper_families': sorted(helper_context['families']),
        'captured_production_houses': list(captured_production_houses),
        'applied': [],
        'skipped': [],
        'map_objects_rewritten': 0,
        'player_taskforce_routes': [],
    }
    if not production_house or production_house.casefold() not in registered_houses:
        report['skipped'].append({
            'unit': '*',
            'reason': 'player_production_house_not_registered',
        })
        return {}, report

    essential_infantry_factories = tuple(dict.fromkeys(
        str(building_id)
        for building_id in combined.get('BuildingTypes', {}).values()
        if effective_section(combined, building_id).get(
            'Factory', ''
        ).casefold() == 'infantrytype'
    ))
    essential_infantry_owners = tuple(dict.fromkeys((
        *access_owner_houses,
        *(house for house in ('GDI', 'Nod', 'Allies', 'Soviet')
          if house.casefold() in registered_houses),
        *(house for factory in essential_infantry_factories
          for house in comma_items(effective_section(combined, factory).get('Owner'))
          if house.casefold() in registered_houses),
    )))

    counts_by_unit = {}
    access_units = set()
    assistance_units = set()
    runtime_consumer_units = {
        str(unit_id).upper()
        for unit_id in runtime_consumer_unit_ids
        if unit_id
    }
    native_direct_units = {
        str(unit_id).upper()
        for unit_id in native_direct_unit_ids
        if unit_id
    }
    global_counts = Counter()
    for reward in rewards or ():
        unit_id = str(reward.get('unit') or '').upper()
        buff_type = str(reward.get('buff_type') or '').lower()
        if unit_id and reward.get('mission_assistance'):
            assistance_units.add(unit_id)
        if unit_id and reward.get('dta_production_access'):
            access_units.add(unit_id)
            continue
        if (
            reward.get('global_buff')
            and reward.get('dta_global_clone_buff')
            and buff_type in {
                'production', 'cost', 'speed', 'armor', 'damage', 'reload',
            }
        ):
            global_counts[buff_type] += 1
            continue
        if (
            not unit_id
            or reward.get('global_buff')
            or reward.get('dta_house_modifier')
            or buff_type not in {
                'production', 'cost', 'speed', 'armor', 'health', 'damage',
                'reload', 'range', 'sight', 'ammo', 'passenger_capacity',
                'build_limit', 'cloak', 'sensors', 'self_healing',
                'self_healing_cap', 'self_healing_rate', 'area', 'amphibious',
                'rapid_rearm', 'tiberium_adaptation', 'hazmat_equipment',
                'veinproof_armor', 'burst_fire',
            }
        ):
            continue
        # Campaign, co-op and skirmish use the same reward identity for
        # faction aliases. Their access and ownership checks still run below.
        recipients = (
            linked_buff_variant_ids(unit_id)
            if reward.get('kind') == 'buff' and not reward.get('mission_assistance')
            else (unit_id,)
        )
        for recipient in sorted(recipients):
            counts_by_unit.setdefault(recipient, Counter())[buff_type] += 1
    for buff_type, level in dict(shop_global_buff_levels or {}).items():
        if buff_type in {
            'shop_production', 'shop_cost', 'shop_speed', 'shop_armor',
            'shop_damage', 'shop_reload',
        }:
            level = min(5, max(0, int(level)))
            if level:
                global_counts[buff_type] = level
    # Mission-required native identities are temporary access grants. Treat
    # their earned buffs as active even when this seed did not award the
    # corresponding permanent unlock.
    access_units.update(native_direct_units)
    # Engineers are essential production, even without an access reward or
    # buff. A clone also avoids map-local technology locks and supports
    # captured factories without changing enemy/scripted engineers.
    access_units.add('ENGINEER')

    catalogue = catalogue_by_id()
    # Starter roles can grant both the public unit and its faction alias
    # (E1A/E1S or E3A/E3S). They share one reward identity, so only the public
    # type needs a production clone. Access rules lock both native entries.
    redundant_access_aliases = {
        unit_id for unit_id, target in catalogue.items()
        if target.get('duplicate_of') in access_units
        and unit_id not in native_direct_units
    }
    access_units.difference_update(redundant_access_aliases)
    curated_units = {
        unit_id for unit_id in player_unit_rule_overlays()
        if not access_randomized and _can_player_produce(
            effective_section(combined, unit_id), production_house
        )
    }
    unlimited_units = set()
    if unlimited_hero_units:
        for unit_id, target in catalogue.items():
            if target.get('build_limit', 0) <= 0:
                continue
            values = effective_section(combined, unit_id)
            if (
                (access_randomized and unit_id in access_units)
                or (not access_randomized and _can_player_produce(
                    values, production_house
                ))
            ):
                unlimited_units.add(unit_id)
    if global_counts:
        for unit_id, target in catalogue.items():
            if (
                target.get('category') not in TYPE_LIST_BY_CATEGORY
                or not target.get('rewardable')
                or target.get('duplicate_of')
                or unit_id.startswith('AI')
                or '_AI' in unit_id
            ):
                continue
            values = effective_section(combined, unit_id)
            producible = _can_player_produce(values, production_house)
            if target.get('category') == 'buildings':
                eligible = producible
            elif access_randomized:
                eligible = (
                    unit_id in access_units
                    or unit_id in runtime_consumer_units
                    or (
                        unit_id in ALWAYS_AVAILABLE_MOBILE_IDS
                        and producible
                    )
                )
            else:
                eligible = producible
            if eligible:
                effective_counts = _effective_buff_counts(
                    values, target, global_counts, combined
                )
                if effective_counts:
                    counts_by_unit.setdefault(unit_id, Counter()).update(
                        effective_counts
                    )
    report['global_buffs'] = dict(global_counts)
    occupied = {name.casefold() for name in combined}
    list_offsets = {}
    rules = {}
    # FreeUnit bypasses production routing, so its player-buildable provider
    # must also be isolated. Enemy providers keep their original free unit.
    free_unit_providers = set()
    mobile_candidates = set(counts_by_unit) | access_units
    if access_randomized:
        mobile_candidates &= access_units | ALWAYS_AVAILABLE_MOBILE_IDS
    for building_id in combined.get('BuildingTypes', {}).values():
        building_values = effective_section(combined, building_id)
        if (
            building_values.get('FreeUnit', '').upper() in mobile_candidates
            and _can_player_produce(building_values, production_house)
            and building_id in catalogue
            and not catalogue[building_id].get('duplicate_of')
            and not building_id.upper().startswith('AI')
            and '_AI' not in building_id.upper()
            and building_values.get('Buildability', '').casefold() != 'aionly'
        ):
            free_unit_providers.add(building_id)
    candidate_ids = (
        set(counts_by_unit) | access_units | unlimited_units | free_unit_providers
        | curated_units
    )
    from randomizer.maps.shop_modifiers import shop_modifier_needs_clone
    modifier_units = {
        unit_id for unit_id in catalogue
        if shop_modifier_needs_clone(unit_id, shop_modifier_settings or {})
        and (
            catalogue[unit_id].get('category') == 'buildings'
            or not access_randomized
            or unit_id in access_units
            or unit_id in ALWAYS_AVAILABLE_MOBILE_IDS
        )
        and _can_player_produce(
            effective_section(enhanced_combined or combined, unit_id), production_house
        )
    }
    candidate_ids.update(modifier_units)
    for unit_id in _techno_ids_in_registration_order(combined, candidate_ids):
        target = catalogue.get(unit_id)
        if (
            not target
            or not target.get('rewardable')
            or target.get('category') not in TYPE_LIST_BY_CATEGORY
        ):
            report['skipped'].append({'unit': unit_id, 'reason': 'unsupported_type'})
            continue
        source_sections = enhanced_combined or combined
        values = effective_section(source_sections, unit_id)
        if not values:
            report['skipped'].append({'unit': unit_id, 'reason': 'missing_rules'})
            continue
        target = _target_with_effective_rules(target, values, source_sections=source_sections)

        # SE5 disarms native Flame Towers used as props. Restore weapons only
        # for earned production, leaving the mission's placed props untouched.
        restored_weapons = False
        if unit_id in access_units:
            native = effective_section(player_installed, unit_id)
            for key in WEAPON_KEYS:
                if (
                    str(values.get(key, '')).casefold() in {'', 'none'}
                    and str(native.get(key, '')).casefold() not in {'', 'none'}
                ):
                    values[key] = native[key]
                    restored_weapons = True

        collision = unit_collision_report(source, unit_id)
        counts = _effective_buff_counts(
            values,
            target,
            counts_by_unit.get(unit_id, Counter()),
            source_sections,
        )
        production_access = unit_id in access_units
        essential_infantry = unit_id == 'ENGINEER'
        unlimited_build_limit = unit_id in unlimited_units
        player_mobile_placements = [
            entry for entry in collision['player_placements']
            if entry['section'] in {'Infantry', 'Units', 'Aircraft'}
        ]
        if (
            unit_id in redundant_access_aliases
            and not player_mobile_placements
            and unit_id not in runtime_consumer_units
        ):
            report['skipped'].append({
                'unit': unit_id,
                'reason': 'duplicate_production_alias',
            })
            continue
        helper_references = _helper_unit_references(
            authored, combined, unit_id, helper_context
        )
        if unit_id == 'DTRK' and (counts['damage'] or counts['area']):
            # Blast rewards belong to the human clone, never allied AI routes.
            helper_references = {}
        is_harvester = unit_id in {
            item.upper()
            for item in comma_items(
                combined.get('General', {}).get('HarvesterUnit')
            )
        }
        helper_applicable = bool(counts) and any(
            _can_player_produce(values, family)
            or references['placements']
            or references['taskforce_entries']
            for family, references in helper_references.items()
        )
        if (
            counts
            and access_randomized
            and not production_access
            and target.get('category') != 'buildings'
            and unit_id not in ALWAYS_AVAILABLE_MOBILE_IDS
            and unit_id not in assistance_units
            and unit_id not in runtime_consumer_units
        ):
            report['skipped'].append({
                'unit': unit_id,
                'reason': 'buff_without_access',
                'buffs': dict(counts),
            })
            continue
        weapon_collision = bool(
            {
                'damage', 'range', 'reload', 'area', 'shop_damage',
                'shop_reload',
            }.intersection(counts)
            and collision['shared_weapon_users']
        )
        identity_collision = bool(
            counts
            and (
                collision['nonplayer_placements']
                or collision['taskforce_references']
                or collision['scripted_references']
            )
        )
        # Every unit-specific reward uses a player production clone. Directly
        # changing an original TechnoType is map-global and cannot guarantee
        # player-only behavior, even when a static collision scan is empty.
        use_clone = (
            bool(counts)
            or unit_id in modifier_units
            or unit_id in free_unit_providers
            or production_access
            or unlimited_build_limit
            or unit_id in curated_units
            or identity_collision
            or weapon_collision
        )
        if unit_id in native_direct_units and collision['original_type_buff_safe']:
            use_clone = False
        producible = _can_player_produce(values, production_house)
        runtime_only = bool(
            unit_id in runtime_consumer_units
            and not production_access
            and (access_randomized or not producible)
        )
        if production_access and not producible:
            use_clone = True
        placement_only = bool(
            counts
            and player_mobile_placements
            and (
                unit_id in redundant_access_aliases
                or production_context['shared_hostile_houses']
                or (
                    access_randomized
                    and unit_id in assistance_units
                    and not production_access
                    and unit_id not in ALWAYS_AVAILABLE_MOBILE_IDS
                )
            )
        )
        if (
            use_clone
            and production_context['shared_hostile_houses']
            and not placement_only
            and not runtime_only
        ):
            report['skipped'].append({
                'unit': unit_id,
                'reason': 'production_house_shared_with_hostile_house',
                'production_house': production_house,
                'hostile_houses': production_context['shared_hostile_houses'],
                'collisions': collision['reasons'],
            })
            continue
        if (
            use_clone
            and not producible
            and not production_access
            and not player_mobile_placements
            and not helper_applicable
            and unit_id not in runtime_consumer_units
        ):
            report['skipped'].append({
                'unit': unit_id,
                'reason': 'collision_without_player_production',
                'collisions': collision['reasons'],
            })
            continue
        if not use_clone and not producible and not collision['player_placements']:
            report['skipped'].append({
                'unit': unit_id,
                'reason': 'not_present_or_player_producible',
            })
            continue

        output_id = unit_id
        unit_rules = _unit_overrides(values, counts, target)
        helper_family_fallback_needed = False
        if use_clone:
            clone_owners = (
                essential_infantry_owners if essential_infantry
                else access_owner_houses if production_access
                else (production_house,)
            )
            output_id = _clone_id(unit_id, 'PLAYER', occupied)
            clone_values = dict(values)
            clone_values.pop('BaseSection', None)
            clone_values.pop('$Inherits', None)
            clone_values.pop('ForbiddenHouses', None)
            try:
                clone_build_limit = int(float(
                    clone_values.get('BuildLimit', 0)
                ))
            except (TypeError, ValueError):
                clone_build_limit = 0
            native_build_limit = int(target.get('build_limit', 0))
            if native_build_limit > 0 and clone_build_limit <= 0:
                clone_values['BuildLimit'] = str(native_build_limit)
            elif production_access and clone_build_limit <= 0:
                for key in list(clone_values):
                    if key.casefold() == 'buildlimit':
                        clone_values.pop(key, None)
            if production_access:
                for key in list(clone_values):
                    if (
                        key.casefold() in {
                            'owner', 'requiredhouses', 'builtat', 'buildability',
                        }
                        or key.casefold().startswith('prerequisite')
                    ):
                        clone_values.pop(key, None)
                clone_values['TechLevel'] = '1'
                if target.get('category') == 'aircraft':
                    # Missions can make scripted aircraft unselectable and
                    # send them into shroud (CRC12 A10). Production clones
                    # need the installed aircraft's player-control behavior.
                    native_aircraft = effective_section(installed, unit_id)
                    mission_aircraft_keys = {
                        key.casefold() for key in authored.get(unit_id, {})
                    }
                    for key in ('Selectable', 'MoveToShroud'):
                        if key.casefold() not in mission_aircraft_keys:
                            continue
                        for clone_key in list(clone_values):
                            if clone_key.casefold() == key.casefold():
                                clone_values.pop(clone_key)
                        native_value = native_aircraft.get(key)
                        if native_value is not None:
                            clone_values[key] = native_value
                        elif key == 'Selectable':
                            clone_values[key] = 'yes'
            if unlimited_build_limit:
                for key in list(clone_values):
                    if key.casefold() == 'buildlimit':
                        clone_values.pop(key, None)
            unit_rules = {
                **clone_values,
                'Image': values.get('Image', unit_id),
                'Owner': ','.join(clone_owners),
                'RequiredHouses': production_house,
                **unit_rules,
            }
            if human_only_production:
                unit_rules.update({
                    'Buildability': 'HumanOnly',
                    'AllowedToStartInMultiplayer': 'no', 'CrateGoodie': 'no',
                })
            if production_access and unit_id == 'MSA':
                unit_rules['Prerequisite'] = values['Prerequisite']
            core_aircraft = (
                target.get('category') == 'aircraft'
                and unit_id in ALWAYS_AVAILABLE_MOBILE_IDS
            )
            if (
                production_access and allow_foreign_factory_access
            ) or essential_infantry or (
                target.get('category') == 'aircraft'
                and (production_access or core_aircraft)
            ):
                if target.get('category') == 'infantry':
                    production_type = 'infantry'
                elif target.get('category') == 'aircraft':
                    production_type = 'air'
                elif target.get('category') == 'vehicles':
                    production_type = (
                        'naval' if target.get('naval') else 'vehicles'
                    )
                else:
                    production_type = ''
                # Aircraft clones need an explicit physical production route.
                # This includes permanent core aircraft such as TRAN: once a
                # buff replaces the native type with a clone, Owner alone no
                # longer makes that clone appear at map-local factory clones.
                # Include the original family when isolation moved the player
                # to a different HouseType bit.
                factory_houses = tuple(dict.fromkeys((
                    *access_owner_houses,
                    production_context.get('original_production_house')
                    or production_house,
                )))
                built_at = [
                    str(factory_id).upper()
                    for house in factory_houses
                    for factory_id in PRODUCTION_BUILDINGS.get(
                        house.casefold(), {}
                    ).get(production_type, ())
                ]
                if target.get('category') == 'infantry':
                    if essential_infantry:
                        # Include native AI aliases and map-local barracks,
                        # not just each faction's default building.
                        # RequiredHouses still gates the clone to the human
                        # production mask.
                        built_at.extend(essential_infantry_factories)
                    # A mission-granted native Enforcer deploys into DBFRT,
                    # while a rewarded/buffed Enforcer deploys into its clone.
                    # Keep the native factory as a route; reference rewriting
                    # below adds the cloned deployed Enforcer too.
                    if str(effective_section(
                        combined, 'DBFRT'
                    ).get('Factory') or '').casefold() == 'infantrytype':
                        built_at.append('DBFRT')
                if target.get('category') == 'aircraft':
                    # Keep native runways/carrier pads usable as well as the
                    # current faction factory. Existing mission airfields can
                    # differ from the faction's default buildable air pad.
                    built_at.extend(
                        building_id
                        for building_id in (
                            *comma_items(values.get('BuiltAt')),
                            *comma_items(values.get('Dock')),
                        )
                        if effective_section(combined, building_id).get(
                            'Factory', ''
                        ).casefold() == 'aircrafttype'
                    )
                if built_at:
                    unit_rules['BuiltAt'] = ','.join(dict.fromkeys(built_at))
            if unit_id == 'DTRK' and (counts['damage'] or counts['area']):
                unit_rules['Explosion'] = PLAYER_BLAST_ANIMATION
                unit_rules['ScrapExplosion'] = PLAYER_BLAST_ANIMATION
                unit_rules['Buildability'] = 'HumanOnly'
                report['_runtime_art'] = player_demolition_blast_art(
                    counts['damage'], counts['area']
                )
            if unit_id == 'MEDIC':
                # Vanilla recognizes only its fixed Medic type. Vinifera's
                # generic healer flag preserves infantry healing when the
                # player receives an isolated Medic clone.
                unit_rules['OmniHealer'] = 'yes'
            if placement_only:
                unit_rules['TechLevel'] = '-1'
            if runtime_only:
                # A player-only external consumer (currently the custom
                # paradrop) may spawn this clone without unlocking production.
                unit_rules['TechLevel'] = '-1'
            if target.get('category') in {
                'infantry', 'vehicles', 'aircraft'
            }:
                # DTA enables veterancy for its native roster through
                # Enhance.ini. Map-local clones do not inherit that later
                # section, so copying Rules.ini's Trainable=no made every
                # cloned access/buff unit unable to earn experience.
                unit_rules['Trainable'] = 'yes'
            helper_family_fallback_needed = bool(
                buff_allied_helpers
                and production_house in helper_context['families']
            )
            if (
                helper_family_fallback_needed
                and producible
                and (
                    counts or production_access or unit_id in modifier_units
                    or unit_id in free_unit_providers or unit_id in curated_units
                )
                and not placement_only
            ):
                # The player and allied helpers share one ActsLike production
                # mask. Keep the native identity available to AI task forces,
                # but hide it from the human sidebar so only the buffed clone
                # is offered to the player.
                rules.setdefault(unit_id, {})['Buildability'] = 'AIOnly'
            if (
                producible
                and (
                    counts or production_access or unit_id in modifier_units
                    or unit_id in free_unit_providers or unit_id in curated_units
                )
                and not placement_only
                and not runtime_only
                and not helper_family_fallback_needed
            ):
                if human_only_production and not isolated_production_mask and str(values.get('Buildability', 'Both')).casefold() in {'both', 'aionly'}:
                    # Keep native AI production available, including same-side
                    # allies/enemies, while humans use their exclusive clone.
                    rules.setdefault(unit_id, {})['Buildability'] = 'AIOnly'
                else:
                    _add_forbidden_house(
                        rules, unit_id, values, production_house
                    )
            if not placement_only and not runtime_only:
                for alias_id, alias_target in catalogue.items():
                    if alias_target.get('duplicate_of') != unit_id:
                        continue
                    alias_values = effective_section(combined, alias_id)
                    if not _can_player_produce(alias_values, production_house):
                        continue
                    if helper_family_fallback_needed or (
                        human_only_production
                        and not isolated_production_mask
                        and str(alias_values.get('Buildability', 'Both')).casefold()
                        in {'both', 'aionly'}
                    ):
                        rules.setdefault(alias_id, {})['Buildability'] = 'AIOnly'
                    else:
                        _add_forbidden_house(
                            rules, alias_id, alias_values, production_house
                        )
            list_name = TYPE_LIST_BY_CATEGORY[target['category']]
            list_key = _next_list_key(
                installed, authored, list_name, list_offsets
            )
            rules.setdefault(list_name, {})[list_key] = output_id

        weapon_clones = {}
        warhead_clones = {}
        if {
            'damage', 'range', 'reload', 'area', 'burst_fire',
            'shop_damage',
            'shop_reload',
        }.intersection(counts):
            for weapon_key in WEAPON_KEYS:
                weapon_id = str(values.get(weapon_key) or '').strip()
                if not weapon_id:
                    continue
                marker = weapon_id.casefold()
                clone_id = weapon_clones.get(marker)
                if clone_id is None:
                    weapon_values = effective_section(
                        source_sections, weapon_id
                    )
                    overrides = _weapon_overrides(weapon_values, counts)
                    warhead_clone = ''
                    if counts['area']:
                        try:
                            positive_damage = float(
                                weapon_values.get('Damage', 0)
                            ) > 0
                        except (TypeError, ValueError):
                            positive_damage = False
                        warhead_id = str(
                            weapon_values.get('Warhead') or ''
                        ).strip()
                        warhead_values = effective_section(
                            source_sections, warhead_id
                        ) if warhead_id else {}
                        warhead_changes = (
                            _warhead_overrides(warhead_values, counts)
                            if positive_damage else {}
                        )
                        if warhead_changes:
                            warhead_marker = warhead_id.casefold()
                            warhead_clone = warhead_clones.get(
                                warhead_marker, ''
                            )
                            if not warhead_clone:
                                warhead_clone = _clone_id(
                                    f'{unit_id}_{warhead_id}',
                                    'PLAYER',
                                    occupied,
                                )
                                cloned_warhead_values = dict(warhead_values)
                                cloned_warhead_values.pop('BaseSection', None)
                                cloned_warhead_values.pop('$Inherits', None)
                                cloned_warhead_values.update(warhead_changes)
                                rules[warhead_clone] = cloned_warhead_values
                                warhead_list_key = _next_list_key(
                                    installed, authored, 'Warheads', list_offsets
                                )
                                rules.setdefault('Warheads', {})[
                                    warhead_list_key
                                ] = warhead_clone
                                warhead_clones[warhead_marker] = warhead_clone
                    if not overrides and not warhead_clone:
                        continue
                    clone_id = _clone_id(
                        f'{unit_id}_{weapon_id}', 'PLAYER', occupied
                    )
                    cloned_weapon_values = dict(weapon_values)
                    cloned_weapon_values.pop('BaseSection', None)
                    cloned_weapon_values.pop('$Inherits', None)
                    cloned_weapon_values.update(overrides)
                    if warhead_clone:
                        cloned_weapon_values['Warhead'] = warhead_clone
                    rules[clone_id] = cloned_weapon_values
                    weapon_list_key = _next_list_key(
                        installed, authored, 'Weapons', list_offsets
                    )
                    rules.setdefault('Weapons', {})[
                        weapon_list_key
                    ] = clone_id
                    weapon_clones[marker] = clone_id
                unit_rules[weapon_key] = clone_id

        # Vinifera doubles a weapon's selection score when it is in range.
        # DTA Mammoths have a 6-cell rocket and a 5.7-cell cannon, so a fast
        # clone can stop in that narrow rocket-only band and keep using its
        # anti-air weapon against armor. Give the player clone a private
        # primary weapon whose range reaches the native secondary envelope.
        # Can_Fire still rejects the cannon against aircraft, preserving AA.
        if use_clone and unit_id in MAMMOTH_DUAL_WEAPON_IDS:
            primary_id = str(
                unit_rules.get('Primary') or values.get('Primary') or ''
            ).strip()
            secondary_id = str(
                unit_rules.get('Secondary') or values.get('Secondary') or ''
            ).strip()
            primary_values = (
                rules.get(primary_id)
                or effective_section(source_sections, primary_id)
            )
            secondary_values = (
                rules.get(secondary_id)
                or effective_section(source_sections, secondary_id)
            )
            try:
                primary_range = float(primary_values.get('Range', 0))
                secondary_range = float(secondary_values.get('Range', 0))
            except (TypeError, ValueError):
                primary_range = secondary_range = 0
            if 0 < primary_range < secondary_range:
                if primary_id not in rules:
                    primary_clone = _clone_id(
                        f'{unit_id}_{primary_id}', 'PLAYER', occupied
                    )
                    cloned_primary_values = dict(primary_values)
                    cloned_primary_values.pop('BaseSection', None)
                    cloned_primary_values.pop('$Inherits', None)
                    rules[primary_clone] = cloned_primary_values
                    weapon_list_key = _next_list_key(
                        installed, authored, 'Weapons', list_offsets
                    )
                    rules.setdefault('Weapons', {})[
                        weapon_list_key
                    ] = primary_clone
                    primary_id = primary_clone
                    unit_rules['Primary'] = primary_clone
                rules[primary_id]['Range'] = _number(secondary_range)

        linked_route = None
        if use_clone and not is_harvester:
            for link_key, reverse_key in (
                ('DeploysInto', 'UndeploysInto'),
                ('UndeploysInto', 'DeploysInto'),
                ('TransformsInto', 'TransformsInto'),
            ):
                linked_source = str(values.get(link_key) or '').strip()
                if linked_source.casefold() in {'', 'none'}:
                    continue
                linked_values = effective_section(source_sections, linked_source)
                linked_target = catalogue.get(linked_source.upper())
                if link_key == 'TransformsInto' and linked_target is None:
                    linked_target = target
                if not linked_values or not linked_target:
                    continue
                linked_target = _target_with_effective_rules(
                    linked_target, linked_values, source_sections=source_sections
                )
                linked_output = _clone_id(linked_source, 'PLAYER', occupied)
                linked_rules = dict(linked_values)
                linked_rules.pop('BaseSection', None)
                linked_rules.pop('$Inherits', None)
                linked_rules.pop('ForbiddenHouses', None)
                linked_rules['Image'] = linked_values.get('Image', linked_source)
                linked_rules['Owner'] = ','.join(
                    access_owner_houses
                    if production_access else (production_house,)
                )
                linked_rules['RequiredHouses'] = production_house
                linked_rules['TechLevel'] = '-1'
                if human_only_production:
                    linked_rules.update({
                        'Buildability': 'HumanOnly',
                        'AllowedToStartInMultiplayer': 'no', 'CrateGoodie': 'no',
                    })
                buildable_sensor_array = (
                    production_access
                    and unit_id == 'MSA'
                    and linked_source.upper() == 'DMSA'
                    and linked_target.get('category') == 'buildings'
                )
                if buildable_sensor_array:
                    # DTA registers the mobile and deployed Sensor Array in
                    # separate production lists. An earned MSA also exposes
                    # its deployed form in the Buildings queue, using the
                    # mobile form's price and factory/radar prerequisites.
                    linked_rules['TechLevel'] = unit_rules['TechLevel']
                    linked_rules['Prerequisite'] = unit_rules.get(
                        'Prerequisite', values['Prerequisite']
                    )
                if linked_target.get('category') in {
                    'infantry', 'vehicles', 'aircraft'
                }:
                    linked_rules['Trainable'] = 'yes'
                # A deployed or transformed form is still the same earned
                # unit. Apply every compatible stack to that form instead of
                # silently restoring native speed, ammo, capacity, or limits.
                linked_counts = _effective_buff_counts(
                    linked_values,
                    linked_target,
                    counts,
                    source_sections,
                )
                linked_rules.update(
                    _unit_overrides(
                        linked_values, linked_counts, linked_target
                    )
                )
                if buildable_sensor_array:
                    linked_rules['Cost'] = unit_rules.get('Cost', values['Cost'])
                # Flattening an inherited deployed form can retain the mobile
                # source's forward link (for example DEPCRUIS inheriting
                # DeploysInto=DEPCRUIS). Never let a player clone transition
                # through either native identity: route the real reverse edge
                # to the root clone and disable inherited self-links.
                for transition_key in TYPE_TRANSITION_KEYS:
                    transition_target = str(
                        linked_values.get(transition_key) or ''
                    ).strip()
                    if transition_target.casefold() == unit_id.casefold():
                        linked_rules[transition_key] = output_id
                    elif (
                        transition_target.casefold()
                        == linked_source.casefold()
                    ):
                        linked_rules[transition_key] = 'none'
                linked_rules[reverse_key] = output_id
                for weapon_key in WEAPON_KEYS:
                    weapon_id = str(linked_values.get(weapon_key) or '').strip()
                    if not weapon_id:
                        continue
                    linked_weapon_source = effective_section(
                        source_sections, weapon_id
                    )
                    overrides = _weapon_overrides(
                        linked_weapon_source, linked_counts
                    )
                    linked_warhead_clone = ''
                    if linked_counts['area']:
                        try:
                            positive_damage = float(
                                linked_weapon_source.get('Damage', 0)
                            ) > 0
                        except (TypeError, ValueError):
                            positive_damage = False
                        warhead_id = str(
                            linked_weapon_source.get('Warhead') or ''
                        ).strip()
                        warhead_values = effective_section(
                            source_sections, warhead_id
                        ) if warhead_id else {}
                        warhead_changes = (
                            _warhead_overrides(warhead_values, linked_counts)
                            if positive_damage else {}
                        )
                        if warhead_changes:
                            warhead_marker = warhead_id.casefold()
                            linked_warhead_clone = warhead_clones.get(
                                warhead_marker, ''
                            )
                            if not linked_warhead_clone:
                                linked_warhead_clone = _clone_id(
                                    f'{linked_source}_{warhead_id}',
                                    'PLAYER',
                                    occupied,
                                )
                                cloned_warhead_values = dict(warhead_values)
                                cloned_warhead_values.pop('BaseSection', None)
                                cloned_warhead_values.pop('$Inherits', None)
                                cloned_warhead_values.update(warhead_changes)
                                rules[linked_warhead_clone] = (
                                    cloned_warhead_values
                                )
                                warhead_list_key = _next_list_key(
                                    installed,
                                    authored,
                                    'Warheads',
                                    list_offsets,
                                )
                                rules.setdefault('Warheads', {})[
                                    warhead_list_key
                                ] = linked_warhead_clone
                                warhead_clones[warhead_marker] = (
                                    linked_warhead_clone
                                )
                    if (
                        not overrides and not linked_warhead_clone
                    ):
                        continue
                    linked_weapon = _clone_id(
                        f'{linked_source}_{weapon_id}', 'PLAYER', occupied
                    )
                    linked_weapon_values = dict(
                        effective_section(source_sections, weapon_id)
                    )
                    linked_weapon_values.pop('BaseSection', None)
                    linked_weapon_values.pop('$Inherits', None)
                    linked_weapon_values.update(overrides)
                    if linked_warhead_clone:
                        linked_weapon_values['Warhead'] = linked_warhead_clone
                    rules[linked_weapon] = linked_weapon_values
                    weapon_list_key = _next_list_key(
                        installed, authored, 'Weapons', list_offsets
                    )
                    rules.setdefault('Weapons', {})[
                        weapon_list_key
                    ] = linked_weapon
                    linked_rules[weapon_key] = linked_weapon
                rules[linked_output] = linked_rules
                list_name = TYPE_LIST_BY_CATEGORY[linked_target['category']]
                list_key = _next_list_key(
                    installed, authored, list_name, list_offsets
                )
                rules.setdefault(list_name, {})[list_key] = linked_output
                unit_rules[link_key] = linked_output
                linked_route = {
                    'source_type': linked_source.upper(),
                    'output_type': linked_output,
                    'link': link_key,
                }
                break

        helper_original_safe = bool(
            helper_family_fallback_needed
            and not collision['nonplayer_placements']
            and not collision['taskforce_references']
            and not collision['scripted_references']
        )
        if helper_original_safe:
            helper_original_values = _unit_overrides(values, counts, target)
            for inherited_key in (*WEAPON_KEYS, *TYPE_TRANSITION_KEYS):
                if unit_rules.get(inherited_key):
                    helper_original_values[inherited_key] = unit_rules[
                        inherited_key
                    ]
            rules.setdefault(unit_id, {}).update(helper_original_values)

        helper_routes = []
        if counts and helper_references:
            for helper_family, references in helper_references.items():
                helper_producible = _can_player_produce(
                    values, helper_family
                )
                if not (
                    helper_producible
                    or references['placements']
                    or references['taskforce_entries']
                ):
                    continue
                helper_houses = sorted(
                    helper_context['families'][helper_family],
                    key=str.casefold,
                )
                if helper_family == production_house and use_clone:
                    helper_output = output_id
                    helper_linked_route = linked_route
                else:
                    helper_output = _clone_id(
                        unit_id,
                        f'HELPER_{helper_family.upper()}',
                        occupied,
                    )
                    helper_values = dict(values)
                    helper_values.pop('BaseSection', None)
                    helper_values.pop('$Inherits', None)
                    helper_values.pop('ForbiddenHouses', None)
                    helper_values.update(_unit_overrides(values, counts, target))
                    for weapon_key in WEAPON_KEYS:
                        if unit_rules.get(weapon_key):
                            helper_values[weapon_key] = unit_rules[weapon_key]
                    helper_values['Image'] = values.get('Image', unit_id)
                    helper_values['Owner'] = helper_family
                    helper_values['RequiredHouses'] = helper_family
                    if target.get('category') in {
                        'infantry', 'vehicles', 'aircraft'
                    }:
                        helper_values['Trainable'] = 'yes'
                    rules[helper_output] = helper_values
                    list_name = TYPE_LIST_BY_CATEGORY[target['category']]
                    list_key = _next_list_key(
                        installed, authored, list_name, list_offsets
                    )
                    rules.setdefault(list_name, {})[list_key] = helper_output
                    helper_linked_route = None
                    if linked_route:
                        linked_source = linked_route['source_type']
                        player_linked_output = linked_route['output_type']
                        helper_linked_output = _clone_id(
                            linked_source,
                            f'HELPER_{helper_family.upper()}',
                            occupied,
                        )
                        helper_linked_values = dict(
                            rules[player_linked_output]
                        )
                        helper_linked_values['Owner'] = helper_family
                        helper_linked_values['RequiredHouses'] = helper_family
                        for transition_key in TYPE_TRANSITION_KEYS:
                            transition_target = str(
                                helper_linked_values.get(transition_key) or ''
                            )
                            if transition_target == output_id:
                                helper_linked_values[
                                    transition_key
                                ] = helper_output
                        rules[helper_linked_output] = helper_linked_values
                        linked_target = catalogue.get(linked_source.upper())
                        if linked_target:
                            linked_list_name = TYPE_LIST_BY_CATEGORY[
                                linked_target['category']
                            ]
                            linked_list_key = _next_list_key(
                                installed,
                                authored,
                                linked_list_name,
                                list_offsets,
                            )
                            rules.setdefault(linked_list_name, {})[
                                linked_list_key
                            ] = helper_linked_output
                        helper_values[
                            linked_route['link']
                        ] = helper_linked_output
                        helper_linked_route = {
                            'source_type': linked_source,
                            'output_type': helper_linked_output,
                            'link': linked_route['link'],
                        }
                rewritten = []
                for reference in (
                    references['placements']
                    + references['taskforce_entries']
                ):
                    source_value = authored.get(
                        reference['section'], {}
                    ).get(reference['key'], '')
                    fields = list(comma_items(source_value))
                    if len(fields) < 2:
                        continue
                    fields[1] = helper_output
                    rules.setdefault(reference['section'], {})[
                        reference['key']
                    ] = ','.join(fields)
                    rewritten.append(reference)
                report['map_objects_rewritten'] += len(rewritten)
                helper_routes.append({
                    'production_house': helper_family,
                    'scenario_houses': helper_houses,
                    'output_type': helper_output,
                    'production_routed': helper_producible,
                    'native_ai_fallback_buffed': helper_original_safe,
                    'linked_deploy_route': helper_linked_route,
                    'references_rewritten': rewritten,
                })

        if not unit_rules and production_access and producible:
            report['applied'].append({
                'unit': unit_id,
                'output_type': unit_id,
                'route': 'already_producible',
                'buffs': dict(counts),
                'production_access': True,
                'collisions': collision['reasons'],
            })
            continue
        if not unit_rules:
            report['skipped'].append({'unit': unit_id, 'reason': 'no_effective_fields'})
            continue
        rules.setdefault(output_id, {}).update(unit_rules)
        rewritten_placements = []
        if (counts or unit_id in modifier_units) and use_clone and not restored_weapons:
            for placement in player_mobile_placements:
                source_value = authored.get(
                    placement['section'], {}
                ).get(placement['key'], '')
                fields = list(comma_items(source_value))
                if len(fields) < 2:
                    continue
                fields[1] = output_id
                rules.setdefault(placement['section'], {})[
                    placement['key']
                ] = ','.join(fields)
                rewritten_placements.append(placement)
            report['map_objects_rewritten'] += len(rewritten_placements)
        report['applied'].append({
            'unit': unit_id,
            'output_type': output_id,
            'category': target.get('category'),
            'route': (
                'player_placement_clone'
                if placement_only
                else 'runtime_consumer_clone'
                if runtime_only
                else 'production_access_clone'
                if use_clone and production_access
                else 'production_clone'
                if use_clone
                else 'original_type'
            ),
            'buffs': dict(counts),
            'production_access': production_access,
            'player_placements_rewritten': rewritten_placements,
            'allied_helper_routes': helper_routes,
            'linked_deploy_route': linked_route,
            'collisions': collision['reasons'],
        })
    _rewrite_building_references(rules, report, catalogue, combined)
    output_by_source = {
        item['unit'].upper(): item['output_type']
        for item in report['applied']
    }
    _rewrite_player_taskforces(
        rules,
        report,
        installed,
        authored,
        output_by_source,
        player_house,
        occupied,
        list_offsets,
    )
    _preserve_scripted_deploy_identities(
        mission, rules, report, installed, authored, combined, occupied, list_offsets,
    )
    for source_id, output_id in output_by_source.items():
        values = effective_section(combined, source_id)
        free_output = output_by_source.get(values.get('FreeUnit', '').upper())
        if free_output and source_id != output_id:
            rules.setdefault(output_id, {})['FreeUnit'] = free_output
    from randomizer.dta.compatibility import docking_rules, building_event_rules
    for section, values in docking_rules(
        combined, rules, report, preserve_native_aircraft=human_only_production,
    ).items():
        rules.setdefault(section, {}).update(values)
    event_source = _merged_sections(authored, rule_overlays or {})
    for section, values in building_event_rules(installed, event_source, rules, report).items():
        rules.setdefault(section, {}).update(values)
    harvester_sources = {
        item.upper()
        for item in comma_items(
            combined.get('General', {}).get('HarvesterUnit')
        )
    }
    harvester_outputs = []
    for item in report['applied']:
        if item['unit'].upper() not in harvester_sources:
            continue
        harvester_outputs.append(item['output_type'])
        harvester_outputs.extend(
            route['output_type']
            for route in item.get('allied_helper_routes', ())
        )
    if harvester_outputs:
        rules.setdefault('General', {})['HarvesterUnit'] = ','.join(
            dict.fromkeys([
                *comma_items(combined.get('General', {}).get('HarvesterUnit')),
                *harvester_outputs,
            ])
        )
    return rules, report
