"""Safe DTA reward catalogue exposed through the preserved generic UI."""

from collections import Counter

from randomizer.config.tuning import (
    BUFF_EFFECTS,
    REWARD_PLANNING,
    capped_movement_speed,
    capped_sight_range,
    movement_speed_stack_limit,
    sight_range_ceiling,
    sight_stack_limit,
    stacked_cost,
    stacked_weapon_damage,
    stacked_weapon_rof,
)
from randomizer.config.static import load_static_config
from randomizer.dta.powers import POWER_SPECS, power_unlock_rewards
from randomizer.dta.movement import (
    supports_amphibious_drive,
    supports_movement_speed_buff,
)
from randomizer.dta.rules import ALWAYS_AVAILABLE_MOBILE_IDS, techno_catalogue
from randomizer.rewards.dta_power_buffs import (
    POWER_BUFF_TYPES,
    power_buff_type_ids,
)
from randomizer.rewards.enemy_scaling import build_enemy_reward_pool


DEFAULT_REWARDS_PER_CHECK = int(REWARD_PLANNING['default_rewards_per_check'])
MAX_REWARDS_PER_CHECK = int(REWARD_PLANNING['maximum_rewards_per_check'])
FACTIONS = ('GDI', 'Nod', 'Allies', 'Soviet')
PLAYER_ARMY_ID = 'DTA_PLAYER_ARMY'

BUFF_TYPES = [
    {
        'id': 'production',
        'name': 'Drill',
        'setting_label': 'Production speed',
        'description': '{plural} are produced faster.',
    },
    {
        'id': 'cost',
        'name': 'Logistics',
        'setting_label': 'Cost',
        'description': '{plural} cost less.',
    },
    {
        'id': 'speed',
        'name': 'Mobility',
        'setting_label': 'Movement speed',
        'description': '{plural} move faster.',
    },
    {
        'id': 'armor',
        'name': 'Armor Plating',
        'setting_label': 'Armor',
        'description': '{plural} take less damage.',
    },
    {
        'id': 'health',
        'name': 'Reinforcement',
        'setting_label': 'Health',
        'description': '{plural} have more health.',
    },
    {
        'id': 'damage',
        'name': 'Firepower',
        'setting_label': 'Damage',
        'description': '{plural} deal more damage.',
    },
    {
        'id': 'reload',
        'name': 'Weapon Tuning',
        'setting_label': 'Fire rate',
        'description': '{plural} fire faster.',
    },
    {
        'id': 'range',
        'name': 'Targeting',
        'setting_label': 'Weapon range',
        'description': '{plural} attack from farther away.',
    },
    {
        'id': 'sight',
        'name': 'Optics',
        'setting_label': 'Vision',
        'description': '{plural} can see farther.',
    },
    {
        'id': 'ammo',
        'name': 'Extra Ammunition',
        'setting_label': 'Ammo',
        'description': '{plural} carry more ammunition.',
    },
    {
        'id': 'rapid_rearm',
        'name': 'Rapid Rearm',
        'setting_label': 'Rapid Rearm',
        'description': '{plural} replenish ammunition faster while docked at a compatible helipad or airfield.',
    },
    {
        'id': 'passenger_capacity',
        'name': 'Expanded Transport',
        'setting_label': 'Passenger capacity',
        'description': '{plural} carry one additional passenger.',
    },
    {
        'id': 'build_limit',
        'name': 'Command Capacity',
        'setting_label': 'Unique / hero unit limit',
        'description': 'The simultaneous build limit for {plural} increases by one.',
    },
    {
        'id': 'cloak',
        'name': 'Stealth Field',
        'setting_label': 'Cloaking',
        'description': '{plural} can cloak.',
    },
    {
        'id': 'sensors',
        'name': 'Sensor Array',
        'setting_label': 'Sensors',
        'description': '{plural} can detect adjacent cloaked units.',
    },
    {
        'id': 'self_healing',
        'name': 'Regeneration',
        'setting_label': 'Self-healing access',
        'description': (
            '{plural} first unlock self-healing at Veteran rank, then from '
            'Rookie rank.'
        ),
    },
    {
        'id': 'self_healing_cap',
        'name': 'Regeneration Capacity',
        'setting_label': 'Self-healing cap',
        'description': '{plural} can regenerate from 50% to full health.',
    },
    {
        'id': 'self_healing_rate',
        'name': 'Rapid Regeneration',
        'setting_label': 'Self-healing rate',
        'description': '{plural} regenerate more frequently.',
    },
    {
        'id': 'area',
        'name': 'Blast Expansion',
        'setting_label': 'Area of effect',
        'description': '{plural} weapons damage a wider area.',
    },
    {
        'id': 'amphibious',
        'name': 'Amphibious Drive',
        'setting_label': 'Amphibious movement',
        'description': '{plural} can cross land and water.',
    },
    {
        'id': 'tiberium_adaptation',
        'name': 'Tiberium Adaptation',
        'setting_label': 'Tiberium healing',
        'description': '{plural} slowly heal while standing in Tiberium.',
    },
    {
        'id': 'hazmat_equipment',
        'name': 'Hazmat Equipment',
        'setting_label': 'Tiberium immunity',
        'description': 'Infantry take no Tiberium or Tiberium gas damage.',
    },
    {
        'id': 'veinproof_armor',
        'name': 'Veinproof Armor',
        'setting_label': 'Vein immunity',
        'description': '{plural} are immune to vein creature attacks.',
    },
    {
        'id': 'burst_fire',
        'name': 'Burst Fire',
        'setting_label': 'Weapon burst',
        'description': '{plural} fire one additional shot per burst stack.',
    },
]

_GLOBAL_BUFF_TYPE_IDS = {
    'production', 'cost', 'speed', 'armor', 'damage', 'reload',
}

_GLOBAL_BUFF_TARGET = {
    PLAYER_ARMY_ID: {
        'label': 'Player Army',
        'plural': 'Player units',
        'category': 'global',
        'factions': list(FACTIONS),
        'cost': 100,
        'speed': 10,
        'strength': 100,
        'sight': 5,
        'weapons': {'DTAHouseModifier': {'damage': 100, 'rof': 100}},
        'global_buff': True,
        'global_production': True,
        'allowed_buff_types': [
            item['id'] for item in BUFF_TYPES
            if item['id'] in _GLOBAL_BUFF_TYPE_IDS
        ],
    },
}

_MOBILE_SOURCE_RECORDS = tuple(
    record for record in techno_catalogue()
    if record.get('rewardable')
    and record.get('category') in {'infantry', 'vehicles', 'aircraft'}
    and not record['id'].startswith('AI')
    and not record.get('duplicate_of')
)

_MOBILE_LABEL_COUNTS = Counter(
    record['label'].casefold() for record in _MOBILE_SOURCE_RECORDS
)


def _display_label(record):
    label = record['label']
    if _MOBILE_LABEL_COUNTS[label.casefold()] <= 1:
        return label
    editor_name = str(record.get('editor_name') or '').strip()
    if editor_name and not editor_name.casefold().startswith('obsolete'):
        return editor_name
    owners = ' / '.join(record.get('playable_owners', ()))
    same_label_owners = [
        other for other in _MOBILE_SOURCE_RECORDS
        if other['label'].casefold() == label.casefold()
        and other.get('playable_owners') == record.get('playable_owners')
    ]
    suffix = record['id'] if len(same_label_owners) > 1 else owners
    return f'{label} ({suffix})' if suffix else f'{label} ({record["id"]})'


_MOBILE_RECORDS = tuple(
    {**record, 'label': _display_label(record)}
    for record in _MOBILE_SOURCE_RECORDS
)

_MOBILE_ALIAS_RECORDS = tuple(
    record for record in techno_catalogue()
    if record.get('rewardable')
    and record.get('category') in {'infantry', 'vehicles', 'aircraft'}
    and record.get('duplicate_of')
)

SHOP_ALWAYS_AVAILABLE_UNIT_GROUPS = (
    ('ENGINEER',),
    ('TDHARV', 'RAHARV'),
    ('GMCV', 'NMCV', 'AMCV', 'SMCV'),
    ('TRAN',),
)
SHOP_ALWAYS_AVAILABLE_UNIT_IDS = frozenset(
    unit_id
    for group in SHOP_ALWAYS_AVAILABLE_UNIT_GROUPS
    for unit_id in group
)
SHOP_ALWAYS_AVAILABLE_REPRESENTATIVE_BY_ID = {
    unit_id: group[0]
    for group in SHOP_ALWAYS_AVAILABLE_UNIT_GROUPS
    for unit_id in group
}
SHOP_ALWAYS_AVAILABLE_UNIT_LABELS = {
    'ENGINEER': 'Engineer',
    'TDHARV': 'Harvesters (both factions)',
    'GMCV': 'MCVs (all factions)',
    'TRAN': 'Chinook Transport',
}

_MOBILE_ACCESS_RECORDS = tuple(
    record for record in _MOBILE_RECORDS
    if record['id'] not in ALWAYS_AVAILABLE_MOBILE_IDS
)

_DEFENSE_RECORDS = tuple(
    record for record in techno_catalogue()
    if record.get('rewardable')
    and record.get('category') == 'defenses'
    and not record['id'].startswith('AI')
)

def _allowed_buff_types(record):
    allowed = ['production']
    ground_unit = record.get('category') == 'infantry' or (
        record.get('category') == 'vehicles' and not record.get('naval')
    )
    cost = int(round(float(record.get('cost', 0))))
    speed = int(round(float(record.get('speed', 0))))
    strength = int(round(float(record.get('strength', 0))))
    if cost > 0 and stacked_cost(cost, 1) < cost:
        allowed.append('cost')
    if (
        speed > 0
        and supports_movement_speed_buff(record)
        and capped_movement_speed(record, 1) > speed
    ):
        allowed.append('speed')
    if strength > 0:
        if int(round(strength / float(BUFF_EFFECTS['armor']['factor_per_stack']))) > strength:
            allowed.append('armor')
        if int(round(strength * float(BUFF_EFFECTS['health']['factor_per_stack']))) > strength:
            allowed.append('health')
    weapons = tuple(
        weapon for weapon in record.get('weapons', {}).values()
        if weapon.get('buff_safe', True)
    )
    if any(
        stacked_weapon_damage(weapon.get('damage', 0), 1)
        > int(round(float(weapon.get('damage', 0))))
        for weapon in weapons if weapon.get('damage', 0) > 0
    ):
        allowed.append('damage')
    if any(
        stacked_weapon_rof(weapon.get('rof', 0), 1)
        < int(round(float(weapon.get('rof', 0))))
        for weapon in weapons if weapon.get('rof', 0) > 1
    ):
        allowed.append('reload')
    # DTRK's attack detonates the truck. Extra targeting range makes it
    # explode before reaching the target, often beside friendly units.
    if record['id'] != 'DTRK' and any(
        weapon.get('range', 0) > 0 for weapon in weapons
    ):
        allowed.append('range')
    if record['id'] == 'DTRK':
        # Its zero-damage Suicide weapon creates a damaging Art.ini animation.
        # Player clones get private blast animations for these two rewards.
        allowed.extend(('damage', 'area'))
    if (
        capped_sight_range(record, 1)
        > int(round(float(record.get('sight', 0))))
    ):
        allowed.append('sight')
    # Demolition Truck is consumed by its only attack. Extra ammunition can
    # never produce another shot, so do not expose a dead reward in any mode.
    if record['id'] != 'DTRK' and record.get('ammo', 0) > 0:
        allowed.append('ammo')
    if record.get('category') == 'aircraft' and record.get('rearm_rate', 0) > 0:
        allowed.append('rapid_rearm')
    if record.get('passengers', 0) > 0:
        allowed.append('passenger_capacity')
    if record.get('build_limit', 0) > 0:
        allowed.append('build_limit')
    if not record.get('cloakable'):
        allowed.append('cloak')
    if not record.get('sensors'):
        allowed.append('sensors')
    native_self_healing = bool(record.get('self_healing'))
    if strength > 0 and not native_self_healing:
        allowed.append('self_healing')
    if strength > 0:
        raw_cap = str(record.get('self_healing_cap') or '50%').strip()
        try:
            cap = float(raw_cap.rstrip('%'))
            if raw_cap.endswith('%'):
                cap /= 100.0
        except ValueError:
            cap = 0.5
        if cap < float(BUFF_EFFECTS['self_heal_cap']['maximum_fraction']):
            allowed.append('self_healing_cap')
        try:
            rate = float(record.get('self_healing_rate') or '')
        except ValueError:
            rate = float(BUFF_EFFECTS['self_heal_rate']['minutes_at_15_fps'])
        if rate > float(BUFF_EFFECTS['self_heal_rate']['minimum_minutes']):
            allowed.append('self_healing_rate')
    if supports_amphibious_drive(record):
        allowed.append('amphibious')
    if ground_unit and strength > 0 and not record.get('tiberium_heal'):
        allowed.append('tiberium_adaptation')
    if (
        record.get('category') == 'infantry'
        and not record.get('tiberium_proof')
    ):
        allowed.append('hazmat_equipment')
    if (
        ground_unit
        and not record.get('immune_to_veins')
    ):
        allowed.append('veinproof_armor')
    return allowed


def _area_and_burst_weapons(record):
    weapons = {
        name: stats for name, stats in record.get('weapons', {}).items()
        if stats.get('buff_safe', True)
    }
    minimum_spread = float(BUFF_EFFECTS['area']['minimum_native_spread'])
    return {
        'area': {
            name: stats for name, stats in weapons.items()
            if stats.get('damage', 0) > 0 and stats.get('warhead')
            and stats.get('area_spread', 0) >= minimum_spread
        },
        'burst_fire': {
            name: stats for name, stats in weapons.items()
            if 2 <= stats.get('burst', 1) <= 4
        },
    }


BUFF_TARGETS = dict(_GLOBAL_BUFF_TARGET)
for _record in _MOBILE_RECORDS:
    BUFF_TARGETS[_record['id']] = {
        'label': _record['label'],
        'plural': _record['label'],
        'category': _record['category'],
        'naval': _record['naval'],
        'factions': list(_record['playable_owners']),
        'cost': _record['cost'],
        'speed': _record['speed'],
        'strength': _record['strength'],
        'sight': _record['sight'],
        'ammo': _record['ammo'],
        'rearm_rate': _record.get('rearm_rate', 0),
        'is_dropship': _record['is_dropship'],
        'primary_weapon': _record['primary_weapon'],
        'passengers': _record['passengers'],
        'trainable': _record['trainable'],
        'self_healing': _record['self_healing'],
        'tiberium_heal': _record['tiberium_heal'],
        'tiberium_proof': _record['tiberium_proof'],
        'immune_to_veins': _record['immune_to_veins'],
        'veteran_abilities': _record['veteran_abilities'],
        'elite_abilities': _record['elite_abilities'],
        'self_healing_cap': _record['self_healing_cap'],
        'self_healing_rate': _record['self_healing_rate'],
        'self_healing_unlock_stacks': (
            1
            if any(
                str(ability).casefold() == 'self_heal'
                for ability in _record['veteran_abilities']
            )
            else 2
        ),
        'build_limit': _record.get('build_limit', 0),
        'weapons': dict(_record.get('weapons', {})),
        'armor': _record.get('armor', ''),
        'tech_level': _record.get('tech_level', -1),
        'prerequisites': tuple(_record.get('prerequisites', ())),
        'deploys_into': _record.get('deploys_into', ''),
        'movement_zone': _record.get('movement_zone', ''),
        'speed_type': _record.get('speed_type', ''),
        'allowed_buff_types': _allowed_buff_types(_record),
        'dta_production_clone': True,
        'naval': bool(_record.get('naval')),
        'special_reward': bool(_record.get('special')),
    }
for _record in _DEFENSE_RECORDS:
    BUFF_TARGETS[_record['id']] = {
        'label': _record['label'],
        'plural': _record['label'],
        'category': 'defenses',
        'naval': False,
        'factions': list(_record['playable_owners']),
        'cost': _record['cost'],
        'speed': 0,
        'strength': _record['strength'],
        'sight': _record['sight'],
        'ammo': _record['ammo'],
        'passengers': 0,
        'trainable': _record['trainable'],
        'self_healing': _record['self_healing'],
        'tiberium_heal': _record['tiberium_heal'],
        'tiberium_proof': _record['tiberium_proof'],
        'immune_to_veins': _record['immune_to_veins'],
        'veteran_abilities': _record['veteran_abilities'],
        'elite_abilities': _record['elite_abilities'],
        'self_healing_cap': _record['self_healing_cap'],
        'self_healing_rate': _record['self_healing_rate'],
        # Buildings cannot rank up. Their healing reward enables native
        # SelfHealing directly instead of adding a VeteranAbility.
        'self_healing_unlock_stacks': 1,
        'weapons': dict(_record.get('weapons', {})),
        'armor': _record.get('armor', ''),
        'tech_level': _record.get('tech_level', -1),
        'prerequisites': tuple(_record.get('prerequisites', ())),
        'allowed_buff_types': _allowed_buff_types(_record),
        'dta_production_clone': True,
        'naval': False,
        'special_reward': False,
    }

def classic_campaign_available():
    from randomizer.core.paths import BATTLE_CLIENT_INI
    from randomizer.missions.catalogue import parse_missions

    return any(not mission['required_addon'] for mission in parse_missions(BATTLE_CLIENT_INI))


# Progression skirmishes use Enhanced rules. Keep Classic-only weapons in
# the catalogue when the installed campaign includes a Classic mission.
_weapon_catalogues = [{record['id']: record for record in techno_catalogue(enhanced=True)}]
if classic_campaign_available():
    _weapon_catalogues.append({record['id']: record for record in techno_catalogue()})

for _unit_id, _target in BUFF_TARGETS.items():
    if _unit_id == PLAYER_ARMY_ID:
        continue
    _weapons_by_buff = {}
    for _catalogue in _weapon_catalogues:
        for _buff_type, _weapons in _area_and_burst_weapons(_catalogue.get(_unit_id, {})).items():
            if _weapons:
                _weapons_by_buff.setdefault(_buff_type, _weapons)
    _target['weapons_by_buff_type'] = _weapons_by_buff
    _target['allowed_buff_types'].extend(
        buff_type for buff_type in _weapons_by_buff
        if buff_type not in _target['allowed_buff_types']
    )

_GLOBAL_BUFF_REWARDS = [
    {
        'name': f'Player Army {buff_type["name"]} I',
        'description': (
            'Applies this upgrade through player-production clones. Enemy '
            'units and authored map object identities stay unchanged.'
        ),
        'rules': {},
        'factions': list(FACTIONS),
        'kind': 'buff',
        'unit': PLAYER_ARMY_ID,
        'buff_type': buff_type['id'],
        'global_buff': True,
        'dta_global_clone_buff': True,
        'dta_production_clone': True,
        'special_reward': False,
    }
    for buff_type in BUFF_TYPES
    if buff_type['id'] in _GLOBAL_BUFF_TYPE_IDS
]

STARTING_CREDIT_REWARDS = [{
    'name': 'Starting Credits +1,000',
    'description': (
        'Adds 1,000 credits to the player at the start of every future '
        'launched mission, up to a 20,000-credit bonus.'
    ),
    'rules': {},
    'factions': [],
    'kind': 'buff',
    'buff_type': 'starting_credits',
    'global_buff': True,
    'dta_starting_credits': True,
    'credits_per_stack': 1000,
    'maximum_credits': 20000,
}]

_BUFF_TYPE_BY_ID = {item['id']: item for item in BUFF_TYPES}
_UNIT_SPECIFIC_BUFF_REWARDS = [
    {
        'name': (
            f'{target["label"]} ({unit_id}) '
            f'{_BUFF_TYPE_BY_ID[buff_type]["name"]} I'
        ),
        'description': (
            'Buffs this unit for the human player. Authored map units keep '
            'their original identity; collisions use a Vinifera production clone.'
        ),
        'rules': {},
        'factions': list(target.get('factions', ())),
        'kind': 'buff',
        'unit': unit_id,
        'buff_type': buff_type,
        'global_buff': False,
        'dta_production_clone': True,
        'special_reward': bool(target.get('special_reward')),
    }
    for unit_id, target in BUFF_TARGETS.items()
    if unit_id != PLAYER_ARMY_ID
    for buff_type in target.get('allowed_buff_types', ())
]
UNIT_BUFF_REWARDS = _GLOBAL_BUFF_REWARDS + _UNIT_SPECIFIC_BUFF_REWARDS

UNIT_UNLOCK_REWARDS = [
    {
        'name': f'Unlock {record["label"]} ({record["id"]})',
        'description': (
            'Unlocks this unit for human production through Vinifera ActsLike '
            'house restrictions. Authored mission identities remain unchanged.'
        ),
        'rules': {
            record['id']: {
                'TechLevel': str(max(1, record['tech_level'])),
                'Prerequisite': ','.join(record.get('prerequisites', ())),
                'Owner': ','.join(record.get('owners', ())),
            }
        },
        'factions': list(record['playable_owners']),
        'kind': 'unit_access',
        'unit': record['id'],
        'dta_production_access': True,
        'access_category': 'unit',
        'special_reward': bool(record.get('special')),
    }
    for record in _MOBILE_ACCESS_RECORDS
]
EXTRA_UNIT_UNLOCK_REWARDS = []
ROSTER_UNIT_UNLOCK_REWARDS = []
DEFENSE_UNLOCK_REWARDS = [
    {
        'name': f'Unlock {record["label"]} ({record["id"]})',
        'description': 'Unlocks this defensive building for player production.',
        'rules': {
            record['id']: {
                'TechLevel': str(max(1, record['tech_level'])),
                'Prerequisite': ','.join(record.get('prerequisites', ())),
                'Owner': ','.join(record.get('owners', ())),
            }
        },
        'factions': list(record['playable_owners']),
        'kind': 'unit_access',
        'unit': record['id'],
        'dta_production_access': True,
        'access_category': 'defense',
        'special_reward': False,
    }
    for record in _DEFENSE_RECORDS
]
SPECIAL_BUILDING_UNLOCK_REWARDS = []
_POWER_UNLOCK_REWARDS = power_unlock_rewards()
SUPERWEAPON_UNLOCK_REWARDS = [
    reward for reward in _POWER_UNLOCK_REWARDS
    if reward.get('power_category') == 'offensive'
]
SECONDARY_SUPERWEAPON_UNLOCK_REWARDS = [
    reward for reward in _POWER_UNLOCK_REWARDS
    if reward.get('power_category') == 'secondary'
]
AID_POWER_UNLOCK_REWARDS = [
    reward for reward in _POWER_UNLOCK_REWARDS
    if reward.get('power_category') == 'aid'
]
_POWER_BUFF_TYPE_BY_ID = {item['id']: item for item in POWER_BUFF_TYPES}


def _power_buff_reward(spec, buff_id, payload_option=None):
    definition = _POWER_BUFF_TYPE_BY_ID[buff_id]
    reward = {
        'name': f'{spec["label"]} {definition["name"]} I',
        'description': definition['description'],
        'rules': {},
        'factions': list(spec['factions']),
        'kind': 'buff',
        'buff_type': 'power',
        'power_buff_type': buff_id,
        'power_name': spec['label'],
        'superweapon': spec['id'],
        'power_category': spec['category'],
        'dta_player_power_buff': True,
        'special_reward': False,
    }
    if payload_option:
        label = payload_option['label']
        plural = payload_option.get('plural') or f'{label}s'
        reward.update({
            'name': f'{spec["label"]} {label} Reinforcements I',
            'description': (
                f'Adds one {label} to each {spec["label"]} deployment per '
                'stack.'
            ),
            'payload_unit_id': payload_option['id'],
            'payload_unit_label': label,
            'payload_unit_plural': plural,
            'payload_shop_price_target_id': (
                payload_option.get('shop_price_target_id')
                or payload_option['id']
            ),
            'maximum_stacks': int(payload_option.get('maximum_stacks', 5)),
        })
    elif buff_id == 'payload':
        payload = spec.get('payload') or {}
        label = str(
            payload.get('baseline_unit_label') or 'standard infantry unit'
        )
        plural = str(
            payload.get('baseline_unit_plural') or f'{label}s'
        )
        reward.update({
            'description': (
                f'Adds one {label} to each {spec["label"]} deployment per '
                'stack.'
            ),
            'payload_unit_label': label,
            'payload_unit_plural': plural,
            'payload_shop_price_target_id': payload.get(
                'baseline_shop_price_target_id', ''
            ),
        })
    return reward


POWER_BUFF_REWARDS = []
for _power_spec in POWER_SPECS:
    for _power_buff_id in power_buff_type_ids(_power_spec['id']):
        POWER_BUFF_REWARDS.append(
            _power_buff_reward(_power_spec, _power_buff_id)
        )
        if _power_buff_id == 'payload':
            POWER_BUFF_REWARDS.extend(
                _power_buff_reward(_power_spec, _power_buff_id, option)
                for option in (_power_spec.get('payload') or {}).get(
                    'unit_options', ()
                )
            )
ENEMY_REWARD_POOL = build_enemy_reward_pool(_POWER_UNLOCK_REWARDS)
REWARD_POOL = list(
    UNIT_UNLOCK_REWARDS
    + DEFENSE_UNLOCK_REWARDS
    + SUPERWEAPON_UNLOCK_REWARDS
    + SECONDARY_SUPERWEAPON_UNLOCK_REWARDS
    + AID_POWER_UNLOCK_REWARDS
    + UNIT_BUFF_REWARDS
    + STARTING_CREDIT_REWARDS
    + POWER_BUFF_REWARDS
    + ENEMY_REWARD_POOL
)
REWARD_BY_NAME = {reward['name']: reward for reward in REWARD_POOL}
REWARD_BY_BUFF_KEY = {
    (reward['unit'], reward['buff_type']): reward
    for reward in UNIT_BUFF_REWARDS
}

RETIRED_REWARD_BY_NAME = {
    'Player Army Optics I': {
        'name': 'Player Army Optics I (retired: ineffective)',
        'description': (
            'Disabled because global Sight values do not produce the promised '
            'vision radius in DTA. Existing saved rewards grant no effect.'
        ),
        'rules': {},
        'factions': [],
        'kind': 'retired',
        'retired_reward': True,
    },
    **{
        reward_name: {
            'name': f'{reward_name} (retired: core unit)',
            'description': (
                'Disabled because this unit is now permanently available. '
                'Existing saved rewards grant no additional effect.'
            ),
            'rules': {},
            'factions': [],
            'kind': 'retired',
            'retired_reward': True,
        }
        for reward_name in (
            'Unlock Allied Mobile Construction Vehicle (AMCV)',
            'Unlock Chinook Transport (TRAN)',
            'Unlock GDI Mobile Construction Vehicle (GMCV)',
            'Unlock Nod Mobile Construction Vehicle (NMCV)',
            'Unlock Soviet Mobile Construction Vehicle (SMCV)',
        )
    },
}
ACCESS_REWARD_ALIASES = {
    reward['name'].replace('TTNKMSL', '2TNKMSL'): reward['name']
    for reward in REWARD_POOL
    if reward.get('unit') == 'TTNKMSL'
}
PARADROP_REWARD_ALIASES = {
    'Unlock Soviet Paratroopers': 'Unlock Paradrop',
    'Soviet Paratroopers Rapid Charging I': 'Paradrop Rapid Charging I',
    'Soviet Paratroopers Expanded Deployment I': (
        'Paradrop Expanded Deployment I'
    ),
    **{
        f'Soviet Paratroopers {label} Reinforcements I': (
            f'Paradrop {label} Reinforcements I'
        )
        for label in (
            'Soviet Flamethrower', 'Chem Warrior',
            'Soviet Rocket Soldier', 'Shock Trooper', 'Medic',
            'Machine-Gunner', 'Grenade Launcher', 'Nod Buggy',
            'Recon Bike', 'Nod Light Tank', 'Flame Tank', 'Nod Artillery',
            'SSM Launcher', 'Stealth Tank',
        )
    },
    'Unlock Nod Tank Paradrop': 'Unlock Paradrop',
    'Nod Tank Paradrop Rapid Charging I': (
        'Paradrop Rapid Charging I'
    ),
    'Nod Tank Paradrop Expanded Deployment I': (
        'Paradrop Nod Light Tank Reinforcements I'
    ),
    **{
        f'Nod Tank Paradrop {label} Reinforcements I': (
            f'Paradrop {label} Reinforcements I'
        )
        for label in (
            'Nod Buggy', 'Recon Bike', 'Flame Tank', 'Nod Artillery',
            'SSM Launcher', 'Stealth Tank',
        )
    },
}
SELF_HEALING_REWARD_ALIASES = {
    f'{target["label"]} ({unit_id}) Regeneration I': (
        f'{target["label"]} ({unit_id}) Regeneration Capacity I'
    )
    for unit_id, target in BUFF_TARGETS.items()
    if unit_id != PLAYER_ARMY_ID
    and target.get('self_healing')
    and 'self_healing_cap' in target.get('allowed_buff_types', ())
}
REWARD_ALIASES = {
    **ACCESS_REWARD_ALIASES,
    **PARADROP_REWARD_ALIASES,
    **SELF_HEALING_REWARD_ALIASES,
}
AID_POWER_MAP_CONFIGS = []
AID_POWER_MAP_CONFIG_BY_SUPERWEAPON = {}
SPECIAL_BUILDING_DEFINITIONS = ()
UNIT_SIDEBAR_IMAGES = {}
STANDALONE_WEAPON_TEMPLATES = {}
UNIT_LABELS = {
    PLAYER_ARMY_ID: 'Player Army',
    **{record['id']: record['label'] for record in _MOBILE_RECORDS},
    **{record['id']: record['label'] for record in _DEFENSE_RECORDS},
}
FACTION_UNIT_ROSTERS = {
    faction: {
        'infantry': {
            record['id']: record['label'] for record in _MOBILE_RECORDS
            if record['category'] == 'infantry'
            and faction in record['playable_owners']
        },
        'units': {
            record['id']: record['label'] for record in _MOBILE_RECORDS
            if record['category'] == 'vehicles'
            and faction in record['playable_owners']
        },
        'aircraft': {
            record['id']: record['label'] for record in _MOBILE_RECORDS
            if record['category'] == 'aircraft'
            and faction in record['playable_owners']
        },
    }
    for faction in FACTIONS
}
FACTION_DEFENSE_ROSTERS = {
    faction: {
        record['id']: record['label'] for record in _DEFENSE_RECORDS
        if faction in record['playable_owners']
    }
    for faction in FACTIONS
}
NAVAL_UNIT_IDS = {
    record['id'] for record in _MOBILE_RECORDS if record.get('naval')
}
ALWAYS_AVAILABLE_UNIT_IDS = set()
ALWAYS_AVAILABLE_BUILDING_IDS = set()
ALWAYS_AVAILABLE_TECH_IDS = set(ALWAYS_AVAILABLE_MOBILE_IDS)
ENGINEER_UNIT_IDS = frozenset()
AMPHIBIOUS_TRANSPORT_UNIT_IDS = frozenset()
LIMITED_HERO_UNIT_IDS = frozenset(
    record['id'] for record in _MOBILE_RECORDS
    if record.get('build_limit', 0) > 0
)
NONTRAINABLE_UNIT_IDS = frozenset()
MANDATORY_EXCLUDED_BUFF_TYPE_IDS = {
    'ammo': frozenset({'DTRK'}),
    'range': frozenset({'DTRK'}),
}
SPECIAL_REWARD_UNIT_IDS = frozenset()
CLONE_REQUIRED_BUFF_TYPES = frozenset(
    {
        'production', 'cost', 'speed', 'armor', 'health', 'damage', 'reload',
        'range', 'sight', 'ammo', 'passenger_capacity', 'cloak', 'sensors',
        'self_healing', 'self_healing_cap', 'self_healing_rate', 'area',
        'amphibious', 'rapid_rearm',
        'tiberium_adaptation', 'hazmat_equipment', 'veinproof_armor',
        'burst_fire',
        'build_limit',
    }
)
HOUSE_SCOPED_BUFF_TYPES = frozenset()
WEAPON_STAT_BUFF_TYPES = frozenset(
    {'damage', 'range', 'reload', 'area', 'burst_fire'}
)
_UNIT_POLICY_CONFIG = {'ammo_display_labels': {}}

_FACTION_CONFIG = load_static_config('factions.json')
_UNIT_EQUIVALENTS_BY_ID = {}
for _configured_group in _FACTION_CONFIG['unit_equivalence_groups']:
    _group = frozenset(str(unit_id).upper() for unit_id in _configured_group)
    for _unit_id in _group:
        _UNIT_EQUIVALENTS_BY_ID[_unit_id] = _group

_LINKED_BUFF_VARIANTS_BY_ID = {}
_linked_aliases_by_source = {}
for _alias_record in _MOBILE_ALIAS_RECORDS:
    _alias_id = str(_alias_record['id']).upper()
    _source_id = str(_alias_record['duplicate_of']).upper()
    _linked_aliases_by_source.setdefault(_source_id, set()).add(_alias_id)
for _source_id, _alias_ids in _linked_aliases_by_source.items():
    _group = frozenset({_source_id, *_alias_ids})
    for _unit_id in _group:
        _LINKED_BUFF_VARIANTS_BY_ID[_unit_id] = _group


def unit_display_label(unit_id):
    return UNIT_LABELS.get(str(unit_id or '').upper(), str(unit_id or ''))


def unit_role_equivalents(unit_id):
    unit_id = str(unit_id or '').upper()
    if not unit_id:
        return frozenset()
    return _UNIT_EQUIVALENTS_BY_ID.get(unit_id, frozenset((unit_id,)))


def linked_buff_variant_ids(unit_id):
    unit_id = str(unit_id or '').upper()
    if not unit_id:
        return frozenset()
    return _LINKED_BUFF_VARIANTS_BY_ID.get(unit_id, frozenset((unit_id,)))


def movement_speed_ceiling(target):
    from randomizer.config.tuning import movement_speed_ceiling as configured_ceiling

    return configured_ceiling(target)
