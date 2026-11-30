"""Shop-facing adapters over canonical reward catalogue data."""

from functools import lru_cache

from randomizer.config.schema import StaticConfigError
from randomizer.rewards.arsenal import arsenal_tier_for_tech_level
from randomizer.rewards.catalogue import (
    ALWAYS_AVAILABLE_TECH_IDS,
    BUFF_TARGETS,
    REWARD_POOL,
    buff_stack_limit,
    canonical_reward,
    linked_buff_variant_ids,
    unit_role_equivalents,
)
from randomizer.rewards.rules import tech_ids_for_rewards

from .model import ShopCatalogueEntry, ShopRewardType
from .config import SHOP_CONFIG


def canonical_reward_id(reward):
    source = {'name': reward} if isinstance(reward, str) else reward
    canonical = canonical_reward(source)
    return str(canonical.get('name') or '')


def canonical_reward_for_id(reward_id):
    return canonical_reward({'name': str(reward_id)})


@lru_cache(maxsize=1)
def _unit_tiers():
    tiers = {}
    for reward in REWARD_POOL:
        canonical = canonical_reward(reward)
        if canonical.get('kind') in {
            'buff', 'superweapon', 'message', 'retired'
        }:
            continue
        target_id = _root_access_unit(canonical)
        if not target_id:
            continue
        target = BUFF_TARGETS.get(target_id, {})
        raw_level = target.get('tech_level', 1)
        try:
            native_level = int(raw_level)
        except (TypeError, ValueError):
            native_level = 1
        if native_level > 0:
            tiers[target_id] = arsenal_tier_for_tech_level(native_level)
            continue

        # Special/map-only units use TechLevel=-1 in installed rules. Their
        # generated access reward must use TechLevel=1, but that unlock value
        # is not their strength tier. Target-specific Shop prices already
        # carry the reviewed strength curve, so use its matching bands.
        definition = SHOP_CONFIG.unit_target_prices.get(target_id)
        access_price = definition.run_access if definition is not None else None
        if access_price is None or int(access_price) <= 4:
            tiers[target_id] = 'tier_1'
        elif target.get('special_reward') and int(access_price) == 5:
            tiers[target_id] = 'tier_2'
        elif target.get('special_reward'):
            tiers[target_id] = 'tier_3'
        elif int(access_price) <= 7:
            tiers[target_id] = 'tier_2'
        else:
            tiers[target_id] = 'tier_3'
    return tiers


def _root_access_unit(reward):
    tech_ids = sorted(tech_ids_for_rewards([reward]))
    return next((unit_id for unit_id in tech_ids if unit_id in BUFF_TARGETS), '')


def catalogue_entry(reward):
    canonical = canonical_reward(reward)
    reward_id = str(canonical.get('name') or '')
    kind = canonical.get('kind')
    if (
        not reward_id
        or kind in {'message', 'retired'}
        or canonical.get('enemy_reward')
    ):
        return None
    factions = tuple(str(item) for item in canonical.get('factions') or ())
    if kind == 'superweapon':
        target_id = str(canonical.get('superweapon') or '').upper()
        if not target_id:
            return None
        return ShopCatalogueEntry(
            reward_id,
            ShopRewardType.POWER_ACCESS,
            target_id,
            None,
            None,
            factions,
        )
    if kind == 'buff' and canonical.get('power_buff_type'):
        target_id = str(canonical.get('superweapon') or '').upper()
        if not target_id:
            return None
        return ShopCatalogueEntry(
            reward_id,
            ShopRewardType.POWER_BUFF,
            target_id,
            None,
            buff_stack_limit(canonical),
            factions,
            str(canonical.get('payload_shop_price_target_id') or '').upper(),
        )
    if kind == 'buff':
        target_id = str(canonical.get('unit') or '').upper()
        if not target_id or canonical.get('global_buff'):
            return None
        return ShopCatalogueEntry(
            reward_id,
            ShopRewardType.UNIT_BUFF,
            target_id,
            _unit_tiers().get(target_id, 'tier_1'),
            buff_stack_limit(canonical),
            factions,
        )
    target_id = _root_access_unit(canonical)
    if not target_id:
        return None
    return ShopCatalogueEntry(
        reward_id,
        ShopRewardType.UNIT_ACCESS,
        target_id,
        _unit_tiers().get(target_id, 'tier_1'),
        None,
        factions,
    )


def _validate_unit_target_prices(entries):
    access_targets = {
        entry.target_id for entry in entries
        if entry.reward_type is ShopRewardType.UNIT_ACCESS
    }
    buff_targets = {
        entry.target_id for entry in entries
        if entry.reward_type is ShopRewardType.UNIT_BUFF
    }
    expected_targets = access_targets | buff_targets
    configured_targets = set(SHOP_CONFIG.unit_target_prices)
    missing = sorted(expected_targets - configured_targets)
    unknown = sorted(configured_targets - expected_targets)
    if missing or unknown:
        raise StaticConfigError(
            'Shop Mode unit_target_prices must exactly cover shop unit '
            f'targets; missing={missing}, unknown={unknown} in shop_mode.json'
        )
    invalid_access = sorted(
        target_id for target_id, definition
        in SHOP_CONFIG.unit_target_prices.items()
        if (definition.run_access is not None) != (target_id in access_targets)
    )
    invalid_buffs = sorted(
        target_id for target_id, definition
        in SHOP_CONFIG.unit_target_prices.items()
        if (definition.run_buff is not None) != (target_id in buff_targets)
    )
    if invalid_access or invalid_buffs:
        raise StaticConfigError(
            'Shop Mode unit_target_prices availability does not match shop '
            f'catalogue; access={invalid_access}, buffs={invalid_buffs} '
            'in shop_mode.json'
        )


def _validate_power_target_prices(entries):
    access_targets = {
        entry.target_id for entry in entries
        if entry.reward_type is ShopRewardType.POWER_ACCESS
    }
    buff_targets = {
        entry.target_id for entry in entries
        if entry.reward_type is ShopRewardType.POWER_BUFF
    }
    expected_targets = access_targets | buff_targets
    configured_targets = set(SHOP_CONFIG.power_target_prices)
    missing = sorted(expected_targets - configured_targets)
    unknown = sorted(configured_targets - expected_targets)
    if missing or unknown:
        raise StaticConfigError(
            'Shop Mode power_target_prices must exactly cover shop power '
            f'targets; missing={missing}, unknown={unknown} in shop_mode.json'
        )
    invalid_access = sorted(
        target_id for target_id, definition
        in SHOP_CONFIG.power_target_prices.items()
        if (definition.run_access is not None) != (target_id in access_targets)
    )
    invalid_buffs = sorted(
        target_id for target_id, definition
        in SHOP_CONFIG.power_target_prices.items()
        if (definition.run_buff is not None) != (target_id in buff_targets)
    )
    invalid_permanent_access = sorted(
        target_id for target_id, definition
        in SHOP_CONFIG.power_target_prices.items()
        if (definition.permanent_access is not None)
        != (target_id in access_targets)
    )
    invalid_permanent_buffs = sorted(
        target_id for target_id, definition
        in SHOP_CONFIG.power_target_prices.items()
        if (definition.permanent_buff is not None)
        != (target_id in buff_targets)
    )
    invalid_payload_prices = sorted({
        entry.payload_shop_price_target_id
        for entry in entries
        if entry.reward_type is ShopRewardType.POWER_BUFF
        and entry.payload_shop_price_target_id
        and (
            entry.payload_shop_price_target_id
            not in SHOP_CONFIG.unit_target_prices
            or SHOP_CONFIG.unit_target_prices[
                entry.payload_shop_price_target_id
            ].run_access is None
            or SHOP_CONFIG.unit_target_prices[
                entry.payload_shop_price_target_id
            ].permanent_access is None
        )
    })
    if (
        invalid_access or invalid_buffs
        or invalid_permanent_access or invalid_permanent_buffs
        or invalid_payload_prices
    ):
        raise StaticConfigError(
            'Shop Mode power_target_prices availability does not match shop '
            f'catalogue; access={invalid_access}, buffs={invalid_buffs}, '
            f'permanent_access={invalid_permanent_access}, '
            f'permanent_buffs={invalid_permanent_buffs} '
            f'payload_prices={invalid_payload_prices} '
            'in shop_mode.json'
        )


@lru_cache(maxsize=1)
def shop_catalogue():
    entries = []
    seen = set()
    excluded = set(SHOP_CONFIG.excluded_reward_ids)
    for reward in REWARD_POOL:
        entry = catalogue_entry(reward)
        if (
            entry is None
            or entry.reward_id in seen
            or entry.reward_id in excluded
        ):
            continue
        seen.add(entry.reward_id)
        entries.append(entry)
    _validate_unit_target_prices(entries)
    _validate_power_target_prices(entries)
    return tuple(entries)


@lru_cache(maxsize=1)
def shop_catalogue_by_reward_id():
    return {entry.reward_id: entry for entry in shop_catalogue()}


def shop_entry_excluded(entry, settings):
    """Apply the slot's Advanced exclusions to locally sourced Shop rewards."""
    if not settings or entry is None:
        return False
    target = entry.target_id
    if entry.reward_type is ShopRewardType.UNIT_ACCESS:
        excluded_units = settings.get('excluded_unit_access_ids', ())
        return bool(excluded_units and tech_ids_for_rewards(
            [canonical_reward_for_id(entry.reward_id)]
        ).intersection(excluded_units))
    if entry.reward_type is ShopRewardType.UNIT_BUFF:
        excluded_units = settings.get('excluded_unit_access_ids', ())
        if (excluded_units and target not in ALWAYS_AVAILABLE_TECH_IDS
                and linked_buff_variant_ids(target).intersection(excluded_units)):
            return True
        excluded_buffs = settings.get('excluded_unit_buff_types', {}).get(target, ())
        return bool(excluded_buffs and canonical_reward_for_id(
            entry.reward_id
        ).get('buff_type') in excluded_buffs)
    if target in settings.get('excluded_superweapon_ids', ()):
        return True
    excluded_buffs = settings.get('excluded_power_buff_types', {}).get(target, ())
    return bool(excluded_buffs and canonical_reward_for_id(
        entry.reward_id
    ).get('power_buff_type') in excluded_buffs)


def shop_entry_available(
    entry, *, campaign_filter, reward_mode, strict_faction=False
):
    """Return whether current mode can use entry's canonical faction scope."""
    if strict_faction and str(campaign_filter) != 'All Campaigns':
        allowed = {str(campaign_filter), 'Neutral'}
        return bool(
            not entry.factions or allowed.intersection(entry.factions)
        )
    if reward_mode in {'Chaos', 'Randomizer Arsenal'}:
        return True
    allowed = {
        'GDI': {'GDI', 'Neutral'},
        'Nod': {'Nod', 'Neutral'},
        'Allies': {'Allies', 'Neutral'},
        'Soviet': {'Soviet', 'Neutral'},
    }.get(str(campaign_filter))
    return bool(
        allowed is None
        or not entry.factions
        or allowed.intersection(entry.factions)
    )


def shop_role_entry_available(
    entry, *, campaign_filter, reward_mode, strict_faction=False
):
    """A purchased role can use any faction-local equivalent unit."""
    if entry.reward_type is not ShopRewardType.UNIT_ACCESS:
        return shop_entry_available(
            entry,
            campaign_filter=campaign_filter,
            reward_mode=reward_mode,
            strict_faction=strict_faction,
        )
    peers = unit_role_equivalents(entry.target_id)
    return any(
        candidate.reward_type is ShopRewardType.UNIT_ACCESS
        and candidate.target_id in peers
        and shop_entry_available(
            candidate,
            campaign_filter=campaign_filter,
            reward_mode=reward_mode,
            strict_faction=strict_faction,
        )
        for candidate in shop_catalogue()
    )
