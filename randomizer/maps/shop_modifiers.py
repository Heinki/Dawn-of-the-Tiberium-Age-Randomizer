"""Apply Shop run modifiers to isolated player clone sections."""

from randomizer.config.tuning import stacking_multiplier
from randomizer.rewards.catalogue import BUFF_TARGETS, ENGINEER_UNIT_IDS


_COMBAT_CATEGORIES = frozenset({'infantry', 'units', 'aircraft'})
_MOBILE_TYPE_LISTS = ('InfantryTypes', 'VehicleTypes', 'AircraftTypes')
_TECHNO_TYPE_LISTS = (*_MOBILE_TYPE_LISTS, 'BuildingTypes')
_WEAPON_REFERENCE_FIELDS = frozenset({
    'primary', 'secondary', 'elite', 'eliteprimary', 'elitesecondary',
    'deathweapon', 'explosion',
})
PUBLIC_TRANSPORT_IDS = frozenset({
    'APC', 'APCN', 'RAAPC', 'APC2', 'STAPC', 'PTNK',
    'TRAN', 'LST', 'GLST', 'NLST', 'ALST', 'SLST',
})
TIBERIUM_STORAGE_IDS = frozenset({'PROC', 'TDPROC', 'RAPROC', 'SILO', 'RASILO'})


def is_shop_combat_unit(unit_id):
    target = BUFF_TARGETS.get(unit_id, {})
    return (
        target.get('category') in {'infantry', 'vehicles', 'aircraft'}
        and unit_id not in ENGINEER_UNIT_IDS
        and any(
            (weapon.get('damage') or 0) > 0
            for weapon in (target.get('weapons') or {}).values()
        )
    )


def shop_modifier_needs_clone(source_id, settings):
    return bool(
        settings.get('shop_room_for_tiberium') and source_id in TIBERIUM_STORAGE_IDS
        or settings.get('shop_public_transportation') and source_id in PUBLIC_TRANSPORT_IDS
        or (
            settings.get('shop_combat_production_time_percent', 1.0) != 1.0
            and is_shop_combat_unit(source_id)
        )
    )


def _key(values, requested):
    requested = requested.casefold()
    return next(
        (key for key in values if str(key).casefold() == requested),
        None,
    )


def _number(values, requested, fallback):
    key = _key(values, requested)
    try:
        return float(values[key]) if key is not None else float(fallback)
    except (TypeError, ValueError):
        return float(fallback)


def _set_number(values, requested, value, *, integer=False):
    key = _key(values, requested) or requested
    if integer:
        values[key] = str(max(1, int(round(value))))
    else:
        rendered = f'{float(value):.6f}'.rstrip('0').rstrip('.')
        values[key] = rendered or '0'


def apply_shop_clone_modifiers(rule_sections, handled_by_unit, settings):
    """Compose run modifiers after normal Shop buff clone calculation."""
    if isinstance(handled_by_unit, dict) and 'applied' in handled_by_unit:
        report = handled_by_unit
        handled_by_unit = {}
        weapon_fields = {
            'primary', 'secondary', 'elite', 'eliteprimary', 'elitesecondary',
            'deathweapon', 'explosion',
        }
        for item in report.get('applied', ()):
            source_id = str(item.get('unit') or '').upper()
            clone_id = str(item.get('output_type') or '')
            linked_routes = list(item.get('linked_deploy_routes') or ())
            linked_route = item.get('linked_deploy_route')
            if linked_route and linked_route not in linked_routes:
                linked_routes.append(linked_route)
            clone_ids = [
                candidate for candidate in dict.fromkeys((
                    clone_id,
                    *(
                        str(route.get('output_type') or '')
                        for route in linked_routes
                    ),
                ))
                if candidate in rule_sections
            ]
            weapon_ids = {
                str(value)
                for candidate in clone_ids
                for key, value in rule_sections.get(candidate, {}).items()
                if (
                    str(key).casefold() in weapon_fields
                    and str(value) in rule_sections
                    and _key(rule_sections[str(value)], 'Damage') is not None
                )
            }
            handled_by_unit[source_id] = {
                'clone_id': clone_id,
                'clone_ids': clone_ids,
                'weapon_clone_ids': {
                    weapon_id: weapon_id for weapon_id in weapon_ids
                },
            }
    damage_factor = float(settings.get('shop_player_damage_percent', 1.0))
    armor_factor = float(settings.get('shop_player_armor_percent', 1.0))
    production_factor = float(
        settings.get('shop_production_time_percent', 1.0)
    )
    combat_production_factor = float(
        settings.get('shop_combat_production_time_percent', 1.0)
    )
    cost_factor = float(settings.get('shop_player_cost_percent', 1.0))
    armor_seed_stacks = {
        str(key).upper(): max(0, int(value))
        for key, value in dict(settings.get(
            'shop_modifier_armor_seed_stacks', {}
        )).items()
    }
    damage_seed_stacks = {
        str(key).upper(): max(0, int(value))
        for key, value in dict(settings.get(
            'shop_modifier_damage_seed_stacks', {}
        )).items()
    }
    counts = {
        'damage_weapons': 0,
        'armor_clones': 0,
        'production_clones': 0,
        'cost_clones': 0,
    }
    for source_id, details in handled_by_unit.items():
        clone_id = str((details or {}).get('clone_id') or '')
        clone_values = rule_sections.get(clone_id)
        if not clone_id or clone_values is None:
            continue
        clone_ids = list(dict.fromkeys(
            str(candidate)
            for candidate in (
                (details or {}).get('clone_ids') or (clone_id,)
            )
            if str(candidate) in rule_sections
        ))
        target = BUFF_TARGETS.get(str(source_id).upper(), {})
        category = str(target.get('category') or '')
        defense = bool(settings.get('shop_impenetrable_front') and category == 'defenses')
        unit_armor_factor = armor_factor * (3.5 if defense else 1.0)
        unit_damage_factor = damage_factor * (2.0 if defense else 1.0)
        if defense:
            current_limit = _number(clone_values, 'BuildLimit', 0)
            clone_values[_key(clone_values, 'BuildLimit') or 'BuildLimit'] = str(
                min(2, int(current_limit)) if current_limit > 0 else 2
            )
        if settings.get('shop_room_for_tiberium') and source_id in TIBERIUM_STORAGE_IDS:
            clone_values[_key(clone_values, 'Storage') or 'Storage'] = str(
                int(settings.get('shop_tiberium_storage_bails', 40000))
            )
        if settings.get('shop_public_transportation') and source_id in PUBLIC_TRANSPORT_IDS:
            clone_values[_key(clone_values, 'Passengers') or 'Passengers'] = '40'

        if unit_armor_factor != 1.0:
            base_strength = target.get('strength', 1)
            # active_launch_rewards adds one Armor stack solely to guarantee
            # an isolated clone. Remove that seed stack, then apply the run
            # tradeoff to every deploy/transform form's fully buffed value.
            existing_stacks = armor_seed_stacks.get(str(source_id).upper())
            correction = unit_armor_factor
            if existing_stacks is not None:
                correction *= (
                    stacking_multiplier('armor', existing_stacks + 1)
                    / stacking_multiplier('armor', existing_stacks)
                )
            for candidate in clone_ids:
                candidate_values = rule_sections[candidate]
                current = _number(
                    candidate_values, 'Strength', base_strength
                )
                _set_number(
                    candidate_values,
                    'Strength',
                    current * correction,
                    integer=True,
                )
                counts['armor_clones'] += 1

        combined_production = production_factor
        if (
            combat_production_factor != 1.0
            and is_shop_combat_unit(str(source_id).upper())
        ):
            combined_production *= combat_production_factor
        if combined_production != 1.0:
            current = _number(clone_values, 'BuildTimeMultiplier', 1.0)
            _set_number(
                clone_values,
                'BuildTimeMultiplier',
                current * combined_production,
            )
            counts['production_clones'] += 1

        if cost_factor != 1.0 and category in _COMBAT_CATEGORIES:
            current = _number(clone_values, 'Cost', target.get('cost', 1))
            _set_number(clone_values, 'Cost', current * cost_factor, integer=True)
            counts['cost_clones'] += 1

        if unit_damage_factor != 1.0:
            existing_stacks = damage_seed_stacks.get(str(source_id).upper())
            correction = unit_damage_factor
            if existing_stacks is not None:
                correction *= (
                    stacking_multiplier('damage', existing_stacks)
                    / stacking_multiplier('damage', existing_stacks + 1)
                )
            for weapon_clone_id in dict(
                (details or {}).get('weapon_clone_ids') or {}
            ).values():
                weapon_values = rule_sections.get(str(weapon_clone_id), {})
                damage_key = _key(weapon_values, 'Damage')
                if damage_key is None:
                    continue
                try:
                    current = float(weapon_values[damage_key])
                except (TypeError, ValueError):
                    continue
                # Negative damage heals/repairs. Preserve its sign while
                # scaling the magnitude, including clone-seed correction.
                # Zero-damage utility weapons must stay at zero.
                if current == 0:
                    continue
                sign = -1 if current < 0 else 1
                weapon_values[damage_key] = str(
                    sign * max(1, int(round(abs(current) * correction)))
                )
                counts['damage_weapons'] += 1
    return counts


def apply_shop_power_overwhelming(rule_sections, source_lines):
    from randomizer.maps.houses import map_house_records, player_house_from_map
    from randomizer.maps.ini import IniLines, all_section_value_maps, merge_ini_section_values

    lines = IniLines(source_lines)
    merge_ini_section_values(lines, rule_sections)
    sections = all_section_value_maps(lines)
    records = map_house_records(lines, sections=sections)
    occupied = {
        str(key).casefold()
        for name in ('Triggers', 'Events', 'Actions', 'Tags', 'Tutorial')
        for key in sections.get(name, {})
    }
    player = player_house_from_map(lines, records=records)
    houses = [
        house for house in records
        if house.casefold().removesuffix(' house') != 'neutral'
    ]
    for index, house in enumerate(houses):
        suffix = index
        while True:
            trigger = f'RNPO{suffix:04d}'
            tag = f'RNPOT{suffix:04d}'
            message = f'RNPOM{suffix:04d}'
            if not occupied.intersection({trigger.casefold(), tag.casefold(), message.casefold()}):
                break
            suffix += 1
        occupied.update({trigger.casefold(), tag.casefold(), message.casefold()})
        name = 'Power Overwhelming'
        actions = ['135,0,0,1,0,0,0,A']
        if house == player or not player and index == 0:
            actions.append(f'11,0,{message},0,0,0,0,A')
            rule_sections.setdefault('Tutorial', {})[message] = (
                'Power Overwhelming: all non-Neutral houses gained +1% firepower.'
            )
        rule_sections.setdefault('Triggers', {})[trigger] = f'{house},<none>,{name},0,1,1,1,0'
        rule_sections.setdefault('Events', {})[trigger] = '1,13,0,300'
        rule_sections.setdefault('Actions', {})[trigger] = f'{len(actions)},' + ','.join(actions)
        rule_sections.setdefault('Tags', {})[tag] = f'2,{name},{trigger}'
    return tuple(houses)


def _registered_ids(installed_sections, map_sections, rule_sections, list_name):
    values = []
    for source in (installed_sections, map_sections, rule_sections):
        values.extend((source.get(list_name) or {}).values())
    return tuple(dict.fromkeys(
        str(value).strip() for value in values if str(value).strip()
    ))


def _effective_values(section_id, installed_sections, map_sections, rule_sections):
    values = dict(installed_sections.get(section_id, {}))
    values.update(map_sections.get(section_id, {}))
    values.update(rule_sections.get(section_id, {}))
    return values


def apply_shop_enemy_gap_generators(
    rule_sections, source_lines, installed_sections, enemy_houses, category,
):
    """Give one class of exclusively hostile native types mobile gaps.

    Keep authored object and team identities. Shared types must remain
    unchanged because GapRadiusInCells applies to every instance of a type.
    """
    from randomizer.maps.houses import (
        canonical_house_name, is_buffable_helper_house, map_house_records,
        player_controlled_houses,
    )
    from randomizer.maps.ini import (
        IniLines, all_section_value_maps, merge_ini_section_values,
    )
    from randomizer.maps.ownership import (
        build_unit_usage_index, player_transfer_houses,
        techno_type_possible_houses,
    )

    report = {'category': category, 'radius': 10, 'applied': [], 'skipped': []}
    list_name = {
        'infantry': 'InfantryTypes', 'vehicles': 'VehicleTypes',
        'aircraft': 'AircraftTypes',
    }.get(category)
    if not list_name or not enemy_houses:
        return report

    # Include final player routes and production isolation before checking
    # consumers; the original map alone does not describe the launch masks.
    lines = IniLines(source_lines)
    merge_ini_section_values(lines, rule_sections)
    sections = all_section_value_maps(lines)
    by_lower = {name.casefold(): values for name, values in sections.items()}
    records = map_house_records(lines, sections=sections)
    protected = set(player_controlled_houses(lines, records=records))
    changed = True
    while changed:
        changed = False
        for house, record in records.items():
            if not is_buffable_helper_house(record):
                continue
            allies = {
                canonical
                for ally in record.get('allies', ())
                if (canonical := canonical_house_name(records, ally))
                and is_buffable_helper_house(records[canonical])
            }
            linked = {house, *allies}
            if linked.intersection(protected) and not linked.issubset(protected):
                protected.update(linked)
                changed = True
    protected.update(player_transfer_houses(lines, records=records))
    hostile = {house.casefold() for house in enemy_houses} - {
        house.casefold() for house in protected
    }
    usage = build_unit_usage_index(lines)
    active = hostile | {house.casefold() for house in protected}
    active.update(
        (canonical_house_name(records, house) or house).casefold()
        for consumers in usage.values() for house in consumers
    )
    for house in records:
        values = by_lower.get(house.casefold(), {})
        if _number(values, 'IQ', 0) > 0 or _number(values, 'NodeCount', 0) > 0:
            active.add(house.casefold())
    # The Houses list also registers unused production-mask identities.
    # Only scenario consumers can own an instance during this mission.
    records = {
        house: record for house, record in records.items()
        if house.casefold() in active
    }

    # DTA resolves Owner/RequiredHouses/ForbiddenHouses through ActsLike,
    # rather than through the campaign scenario house's name.
    house_types = by_lower.get('houses', {})
    for house, record in records.items():
        values = by_lower.get(house.casefold(), {})
        production_house = house_types.get(str(values.get('actslike', '')))
        if production_house:
            record['country'] = production_house
            record['parent_country'] = ''

    combined = {
        name.casefold(): {str(key).casefold(): value for key, value in values.items()}
        for name, values in installed_sections.items()
    }
    for name, values in by_lower.items():
        combined.setdefault(name, {}).update(values)

    def effective(type_id, seen=frozenset()):
        name = type_id.casefold()
        values = combined.get(name, {})
        parent = values.get('$inherits') or values.get('basesection')
        inherited = effective(str(parent), seen | {name}) if (
            parent and name not in seen
        ) else {}
        return {**inherited, **values}

    for type_id in _registered_ids(
        installed_sections, sections, rule_sections, list_name
    ):
        values = effective(type_id)
        if not values:
            continue
        possible = {
            house.casefold() for house in techno_type_possible_houses(
                lines, values, records=records, sections=sections,
                sections_by_lower=by_lower,
            )
        }
        consumers = possible | {
            (canonical_house_name(records, house) or house).casefold()
            for house in usage.get(type_id.upper(), ())
        }
        if not consumers.intersection(hostile):
            continue
        if consumers - hostile:
            report['skipped'].append(type_id)
            continue
        section_id = _key(rule_sections, type_id) or type_id
        updates = rule_sections.setdefault(section_id, {})
        updates[_key(updates, 'GapRadiusInCells') or 'GapRadiusInCells'] = '10'
        report['applied'].append(type_id)
    return report


def apply_shop_production_restrictions(
    rule_sections, source_lines, installed_sections, production_house,
    restrictions,
):
    """Hide blocked production from the human sidebar without altering AI."""
    from randomizer.maps.ini import all_section_value_maps

    blocked = set(restrictions)
    if not blocked or not production_house:
        return ()
    map_sections = all_section_value_maps(source_lines)
    lists = {
        'infantry': 'InfantryTypes',
        'vehicles': 'VehicleTypes',
        'aircraft': 'AircraftTypes',
        'buildings': 'BuildingTypes',
    }
    touched = []
    for family, list_name in lists.items():
        for type_id in _registered_ids(
            installed_sections, map_sections, rule_sections, list_name
        ):
            values = _effective_values(
                type_id, installed_sections, map_sections, rule_sections
            )
            get = lambda key: str(values.get(_key(values, key), '')).strip().lower()
            naval = (
                get('Naval') == 'yes'
                or get('WaterBound') == 'yes'
                or get('SpeedType') == 'hover'
                or get('MovementZone') in {'amphibious', 'amphibiousdestroyer'}
            )
            factory = get('Factory')
            denied = (
                family == 'infantry' and 'infantry' in blocked
                or family == 'aircraft' and 'aircraft' in blocked
                or family == 'vehicles' and (
                    'naval' in blocked if naval else 'vehicles' in blocked
                )
                or family == 'buildings' and (
                    factory == 'infantrytype' and 'infantry' in blocked
                    or factory == 'aircrafttype' and 'aircraft' in blocked
                    or factory in {'unittype', 'vesseltype'} and (
                        'naval' in blocked if naval else 'vehicles' in blocked
                    )
                )
            )
            if not denied:
                continue
            current = str(values.get(_key(values, 'ForbiddenHouses'), ''))
            houses = [item.strip() for item in current.split(',') if item.strip()]
            if production_house.casefold() not in {
                house.casefold() for house in houses
            }:
                houses.append(production_house)
            rule_sections.setdefault(type_id, {})['ForbiddenHouses'] = ','.join(houses)
            touched.append(type_id)
    return tuple(touched)


def apply_shop_global_modifiers(
    rule_sections,
    source_lines,
    installed_sections,
    settings,
):
    """Apply intentionally global Shop chaos modifiers after clone creation."""
    from randomizer.maps.ini import all_section_value_maps

    demolition = bool(settings.get('shop_demolition_charges', 0))
    melee = bool(settings.get('shop_melee_fighters', 0))
    one_health = bool(settings.get('shop_one_shot_one_kill', 0))
    if not any((demolition, melee, one_health)):
        return {'technos': 0, 'weapons': 0}

    map_sections = all_section_value_maps(source_lines)
    touched_technos = set()
    touched_weapons = set()
    mobile_ids = {
        type_id
        for list_name in _MOBILE_TYPE_LISTS
        for type_id in _registered_ids(
            installed_sections, map_sections, rule_sections, list_name
        )
    }
    techno_ids = {
        type_id
        for list_name in _TECHNO_TYPE_LISTS
        for type_id in _registered_ids(
            installed_sections, map_sections, rule_sections, list_name
        )
    }

    if demolition:
        for type_id in mobile_ids:
            rule_sections.setdefault(type_id, {})['Explodes'] = 'yes'
            touched_technos.add(type_id)
    if one_health:
        for type_id in techno_ids:
            rule_sections.setdefault(type_id, {})['Strength'] = '1'
            touched_technos.add(type_id)

    if melee:
        weapon_users = set(mobile_ids)
        for building_id in _registered_ids(
            installed_sections, map_sections, rule_sections, 'BuildingTypes'
        ):
            values = _effective_values(
                building_id, installed_sections, map_sections, rule_sections
            )
            defense_key = _key(values, 'IsBaseDefense')
            if str(values.get(defense_key, '')).casefold() in {
                'yes', 'true', '1',
            }:
                weapon_users.add(building_id)
        for type_id in weapon_users:
            values = _effective_values(
                type_id, installed_sections, map_sections, rule_sections
            )
            for key, value in values.items():
                lowered = str(key).casefold()
                if (
                    lowered not in _WEAPON_REFERENCE_FIELDS
                    and not lowered.startswith('weapon')
                    and not lowered.startswith('eliteweapon')
                ):
                    continue
                weapon_id = str(value).strip()
                if (
                    not weapon_id
                    or _key(_effective_values(
                        weapon_id,
                        installed_sections,
                        map_sections,
                        rule_sections,
                    ), 'Damage') is None
                ):
                    continue
                weapon_values = rule_sections.setdefault(weapon_id, {})
                weapon_values['Range'] = '2.35'
                weapon_values['MinimumRange'] = '0'
                touched_weapons.add(weapon_id)

    return {
        'technos': len(touched_technos),
        'weapons': len(touched_weapons),
    }
