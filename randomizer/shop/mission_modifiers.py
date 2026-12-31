"""Deterministic one-mission boons and high-risk challenge effects."""

from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256

from randomizer.config.static import load_static_config
from randomizer.config.tuning import stacking_stack_limit
from randomizer.rewards.catalogue import REWARD_POOL
from randomizer.coop.challenges import challenges_enabled, challenge_receipt

from .active import active_shop_reward_ids
from .catalogue import canonical_reward_for_id
from .text import gem_text
from .model import MissionEconomyClass
from .modifiers import modifier_effects


@dataclass(frozen=True)
class ShopMissionModifier:
    id: str
    title: str
    description: str
    bonus_run_coins: int
    bonus_meta_coins: int
    player_reward_ids: tuple[str, ...] = ()
    enemy_reward_id: str = ''
    buffs_allied_helpers: bool = False
    exclusive_reward_ids: tuple[str, ...] = ()
    extra_challenge: 'ShopMissionModifier | None' = None

    @property
    def challenge(self):
        return bool(self.enemy_reward_id or self.extra_challenge)

    @property
    def reward_text(self):
        return (
            f'+{self.bonus_run_coins} Ore / '
            f'+{gem_text(self.bonus_meta_coins)}'
        )


_MISSION_EFFECT_CONFIG = load_static_config('shop_mode.json')['mission_effects']
MISSION_MODIFIERS = tuple(
    ShopMissionModifier(
        id=effect_id,
        title=str(definition['title']),
        description=str(definition['description']),
        bonus_run_coins=int(definition['bonus_run_coins']),
        bonus_meta_coins=int(definition['bonus_meta_coins']),
        player_reward_ids=tuple(definition.get('player_reward_ids', ())),
        enemy_reward_id=str(definition.get('enemy_reward_id', '')),
        buffs_allied_helpers=bool(
            definition.get('buffs_allied_helpers', False)
        ),
        exclusive_reward_ids=tuple(
            definition.get('exclusive_reward_ids', ())
        ),
    )
    for effect_id, definition in _MISSION_EFFECT_CONFIG.items()
)
CHALLENGE_MODIFIERS = tuple(
    modifier for modifier in MISSION_MODIFIERS if modifier.challenge
)
PLAYER_BOON_MODIFIERS = tuple(
    modifier for modifier in MISSION_MODIFIERS if not modifier.challenge
)


def _eligible_player_boons(owned_reward_ids=()):
    owned = {str(reward_id) for reward_id in owned_reward_ids}
    eligible = tuple(
        modifier for modifier in PLAYER_BOON_MODIFIERS
        if not owned.intersection(modifier.exclusive_reward_ids)
    )
    return eligible or tuple(
        modifier for modifier in PLAYER_BOON_MODIFIERS
        if not modifier.exclusive_reward_ids
    )


def mission_modifier_for_offer(run_seed, stage, offer, *, owned_reward_ids=()):
    """Return stable modifier using player-first early-run difficulty pacing."""
    if offer is None or offer.economy_class not in {
        MissionEconomyClass.ACT_1,
        MissionEconomyClass.ACT_2,
    }:
        return None
    stream = (
        f'shop_mission_modifier\0{run_seed}\0{int(stage)}\0'
        f'{offer.mission_code}'
    ).encode('utf-8')
    digest = sha256(stream).digest()
    stage = int(stage)
    if stage <= 2:
        appearance_percent = 60
        challenge_percent = 5
    elif stage <= 5:
        appearance_percent = 50
        challenge_percent = 20
    else:
        appearance_percent = 65
        challenge_percent = 70
    if int.from_bytes(digest[:2], 'big') % 100 >= appearance_percent:
        return None
    pool = CHALLENGE_MODIFIERS
    if int.from_bytes(digest[2:4], 'big') % 100 >= challenge_percent:
        pool = _eligible_player_boons(owned_reward_ids)
    return pool[
        int.from_bytes(digest[4:6], 'big') % len(pool)
    ]


def _raw_run_offer_modifier(
    run, offer, offer_index, *, challenge_slots, owned_reward_ids
):
    if modifier_effects(run.modifiers)['force_enemy_challenge']:
        stream = (
            f'shop_hardcore_challenge\0{run.seed}\0{run.stage}\0'
            f'{offer_index}\0{offer.mission_code}'
        ).encode('utf-8')
        digest = sha256(stream).digest()
        return CHALLENGE_MODIFIERS[
            int.from_bytes(digest[:2], 'big') % len(CHALLENGE_MODIFIERS)
        ]
    if 0 <= offer_index < max(0, int(challenge_slots)):
        stream = (
            f'shop_permanent_challenge\0{run.seed}\0{run.stage}\0'
            f'{offer_index}\0{offer.mission_code}'
        ).encode('utf-8')
        digest = sha256(stream).digest()
        pool = CHALLENGE_MODIFIERS
        if int(run.stage) <= 5:
            pool = _eligible_player_boons(owned_reward_ids)
        return pool[
            int.from_bytes(digest[:2], 'big') % len(pool)
        ]
    return mission_modifier_for_offer(
        run.seed,
        run.stage,
        offer,
        owned_reward_ids=owned_reward_ids,
    )


def _unused_modifier(raw_modifier, used_ids, owned_reward_ids):
    if raw_modifier is None or raw_modifier.id not in used_ids:
        return raw_modifier
    pool = (
        CHALLENGE_MODIFIERS
        if raw_modifier.challenge else _eligible_player_boons(owned_reward_ids)
    )
    start = pool.index(raw_modifier)
    return next(
        (
            pool[(start + offset) % len(pool)]
            for offset in range(1, len(pool))
            if pool[(start + offset) % len(pool)].id not in used_ids
        ),
        raw_modifier,
    )


def _with_black_market_challenge(modifier, challenge):
    if challenge is None:
        return modifier
    label = f'Black Market: {challenge.title}'
    if modifier is None:
        return ShopMissionModifier(
            id='', title=label, description=challenge.description,
            bonus_run_coins=challenge.bonus_run_coins,
            bonus_meta_coins=challenge.bonus_meta_coins,
            extra_challenge=challenge,
        )
    return replace(
        modifier,
        title=f'{modifier.title} + {label}',
        description=f'{modifier.description} {challenge.description}',
        bonus_run_coins=modifier.bonus_run_coins + challenge.bonus_run_coins,
        bonus_meta_coins=modifier.bonus_meta_coins + challenge.bonus_meta_coins,
        extra_challenge=challenge,
    )


def _black_market_challenge(run, offer, original, mission):
    if (
        run.selected_mission_code != offer.mission_code
        or not modifier_effects(run.modifiers)['black_market_challenge']
    ):
        return None
    mission = mission or {}
    if run.reward_settings.get('coop_mode'):
        mission = dict(mission, coop_mode=True, _coop_enemy_wave_effects=())
    already_used = original.enemy_reward_id if original else ''
    choices = []
    for challenge in CHALLENGE_MODIFIERS:
        if challenge.enemy_reward_id == already_used:
            continue
        reward = canonical_reward_for_id(challenge.enemy_reward_id)
        if not reward.get('enemy_reward') or not _shop_enemy_maximum(run, reward):
            continue
        if not _enemy_reward_allowed_for_mission(reward, mission):
            continue
        choices.append(challenge)
    if not choices:
        return None
    stream = f'black_market:{run.seed}:{run.stage}:{offer.mission_code}'
    index = int.from_bytes(sha256(stream.encode('utf-8')).digest()[:4], 'big')
    return choices[index % len(choices)]


def mission_modifier_for_run_offer(run, offer, *, challenge_slots=0, mission=None):
    """Resolve stable offer modifiers without duplicate visible choices."""
    if run is None or offer is None:
        return None
    cooperative = bool(run.reward_settings.get('coop_mode'))
    if cooperative and not challenges_enabled(run):
        return None
    if cooperative:
        receipt = challenge_receipt(run, offer.mission_code)
        if receipt is not None:
            modifier_id = receipt['mission_modifier_id']
            extra_id = receipt.get('black_market_challenge_id', '')
            modifier = next((item for item in MISSION_MODIFIERS if item.id == modifier_id), None)
            extra = next((item for item in CHALLENGE_MODIFIERS if item.id == extra_id), None)
            if (modifier_id and modifier is None) or (extra_id and extra is None):
                raise ValueError('Unknown shared co-op mission modifier.')
            return _with_black_market_challenge(modifier, extra)
        challenge_slots = int(run.reward_settings.get('coop_challenge_slots', 0))
    try:
        offer_index = run.mission_offers.index(offer)
    except ValueError:
        return mission_modifier_for_offer(
            run.seed,
            run.stage,
            offer,
            owned_reward_ids=() if cooperative else active_shop_reward_ids(run),
        )
    # Every player sees identical choices despite different personal purchases.
    owned_reward_ids = () if cooperative else active_shop_reward_ids(run)
    used_ids = set()
    resolved = None
    for index, current_offer in enumerate(
        run.mission_offers[:offer_index + 1]
    ):
        raw_modifier = _raw_run_offer_modifier(
            run,
            current_offer,
            index,
            challenge_slots=challenge_slots,
            owned_reward_ids=owned_reward_ids,
        )
        resolved = _unused_modifier(raw_modifier, used_ids, owned_reward_ids)
        if resolved is not None:
            used_ids.add(resolved.id)
    extra = _black_market_challenge(run, offer, resolved, mission)
    return _with_black_market_challenge(resolved, extra)


def active_mission_modifier(run, *, challenge_slots=0, mission=None):
    if run is None or not run.selected_mission_code:
        return None
    offer = next((
        item for item in run.mission_offers
        if item.mission_code == run.selected_mission_code
    ), None)
    return mission_modifier_for_run_offer(
        run, offer, challenge_slots=challenge_slots, mission=mission,
    )


def mission_blocks_shop_enemy_buffs(mission):
    """Protect missions where player-force buffs cannot be applied safely."""
    mission = mission if isinstance(mission, dict) else {}
    return bool(
        mission.get('no_build')
        or mission.get('true_no_build')
        or mission.get('build_classification') in {
            'true_no_build', 'no_build_production',
        }
    )


def _enemy_reward_allowed_for_mission(reward, mission):
    effect = str(reward.get('enemy_effect') or '')
    if mission.get('coop_mode'):
        from randomizer.coop.enemies import STAT_FIELDS
        return effect in STAT_FIELDS or effect in mission.get('_coop_enemy_wave_effects', ())
    if effect == 'ion_cannon':
        return mission.get('build_classification') == 'base_build'
    if effect in {
        'team_delays', 'reinforcement_size', 'production_activation',
        'powerhouse',
    }:
        return True
    return not mission_blocks_shop_enemy_buffs(mission)


def _shop_enemy_maximum(run, reward):
    """Let Endless unit buffs reach the same stat limits as player buffs."""
    effect_id = str(reward.get('enemy_effect_id') or '')
    settings = run.reward_settings.get('enemy_scaling') or {}
    allowed = settings.get('allowed_buff_ids')
    if allowed is not None and '*' not in allowed and effect_id not in allowed:
        return 0
    caps = settings.get('caps', {})
    maximum = max(0, int(caps.get(effect_id, reward.get('enemy_maximum', 0))))
    if run.endless and maximum > 0 and reward.get('enemy_effect') == 'unit':
        player_maximum = stacking_stack_limit(reward['unit_buff_type'])
        if player_maximum is not None:
            return player_maximum
    return maximum


def shop_enemy_scaling_entries(
    run, offer, mission, *, challenge_slots=0
):
    """Build capped, deterministic Shop enemy buffs for one mission offer."""
    if run is None or offer is None:
        return []
    if run.reward_settings.get('coop_mode') and not challenges_enabled(run):
        return []
    receipt = challenge_receipt(run, offer.mission_code)
    if receipt is not None:
        return [{'reward': canonical_reward_for_id(reward_id),
                 'source': 'Co-op applied challenge', 'earned_from': offer.mission_code}
                for reward_id in receipt['enemy_reward_ids']]

    candidates = []
    effects = modifier_effects(run.modifiers)
    for _index in range(max(0, effects['enemy_armor_stacks'])):
        candidates.append((
            'Enemy Armor I', 'Shop run modifier',
            'Superweapon Arms Race',
        ))

    mission_modifier = mission_modifier_for_run_offer(
        run, offer, challenge_slots=challenge_slots, mission=mission,
    )
    if mission_modifier is not None:
        if mission_modifier.enemy_reward_id:
            candidates.append((
                mission_modifier.enemy_reward_id,
                'Shop mission challenge',
                mission_modifier.title,
            ))
        extra = mission_modifier.extra_challenge
        if extra is not None:
            candidates.append((
                extra.enemy_reward_id,
                'Shop mission challenge',
                f'Black Market: {extra.title}',
            ))

    first_scaling_stage = 5
    maximum_progress_buffs = 9
    scaling_stage = int(run.stage) - first_scaling_stage
    scaling_span = max(1, int(run.run_length) - first_scaling_stage)
    progress_buffs = (
        0
        if scaling_stage < 0
        else 1 + scaling_stage * (maximum_progress_buffs - 1) // scaling_span
    )
    reward_ids = [
        'Enemy Armor I',
        'Enemy Production I',
        'Enemy Firepower I',
        'Enemy Fire Rate I',
        'Enemy Mobility I',
        'Enemy T1 Health I',
        'Enemy T1 Armor I',
        'Enemy T1 Firepower I',
        'Enemy T1 Fire Rate I',
        'Enemy T1 Mobility I',
        'Ion Thunderbolt I',
        'Logistics Ingenuity I',
        'Regional Presence I',
        'Industrial Readiness I',
        'Powerhouse',
    ]
    if int(run.stage) >= 8:
        reward_ids.extend((
            'Enemy T2 Health I',
            'Enemy T2 Armor I',
            'Enemy T2 Firepower I',
            'Enemy T2 Fire Rate I',
        ))
    if int(run.stage) >= int(run.run_length):
        reward_ids.extend((
            'Enemy T3 Health I',
            'Enemy T3 Armor I',
            'Enemy T3 Firepower I',
            'Enemy T3 Fire Rate I',
        ))
    reward_ids = tuple(reward_ids)
    if effects['force_enemy_challenge']:
        # Hardcore adds one separate, mission-safe AI buff on every offer.
        stream = (
            f'shop_hardcore_enemy_buff\0{run.seed}\0{int(run.stage)}\0'
            f'{offer.mission_code}'
        ).encode('utf-8')
        first_hardcore = int.from_bytes(sha256(stream).digest()[:2], 'big')
        for offset in range(len(reward_ids)):
            reward_id = reward_ids[(first_hardcore + offset) % len(reward_ids)]
            reward = canonical_reward_for_id(reward_id)
            if (
                reward_id not in {candidate[0] for candidate in candidates}
                and _enemy_reward_allowed_for_mission(reward, mission)
            ):
                candidates.append((
                    reward_id, 'Shop Hardcore', 'Hardcore',
                ))
                break
    eligible_reward_ids = tuple(
        reward_id for reward_id in reward_ids
        if _enemy_reward_allowed_for_mission(
            canonical_reward_for_id(reward_id), mission
        )
    )
    stream = (
        f'shop_enemy_scaling\0{run.seed}\0{int(run.stage)}\0'
        f'{offer.mission_code}'
    ).encode('utf-8')
    first = (
        sha256(stream).digest()[0] % len(eligible_reward_ids)
        if eligible_reward_ids else 0
    )
    for _index in range(progress_buffs):
        rotated = (
            eligible_reward_ids[(first + offset) % len(eligible_reward_ids)]
            for offset in range(len(eligible_reward_ids))
        )
        assigned = Counter(candidate[0] for candidate in candidates)
        choices = [
            reward_id for reward_id in rotated
            if assigned[reward_id] < int(
                canonical_reward_for_id(reward_id).get('enemy_maximum', 0)
            )
        ]
        if not choices:
            break
        reward_id = next(
            (item for item in choices if not assigned[item]), choices[0]
        )
        candidates.append((
            reward_id,
            'Shop stage scaling',
            f'Stage {run.stage}/{run.run_length}',
        ))

    if run.endless:
        rewards = sorted(
            (reward for reward in REWARD_POOL if reward.get('enemy_reward')),
            key=lambda reward: str(reward.get('enemy_effect_id') or ''),
        )
        stack_counts = Counter(
            str(canonical_reward_for_id(item[0]).get('enemy_effect_id') or '')
            for item in candidates
        )
        for index in range(2 * max(0, int(run.stage) - 10)):
            available = [
                reward for reward in rewards
                if _enemy_reward_allowed_for_mission(reward, mission)
                and stack_counts[str(reward.get('enemy_effect_id') or '')] <
                _shop_enemy_maximum(run, reward)
            ]
            if not available:
                break
            digest = sha256(
                f'{run.seed}:shop_endless_enemy:{index}'.encode('utf-8')
            ).digest()
            reward = available[int.from_bytes(digest[:4], 'big') % len(available)]
            stack_counts[str(reward.get('enemy_effect_id') or '')] += 1
            candidates.append((
                str(reward['name']), 'Shop Endless Mode',
                f'Endless stage {run.stage}',
            ))

    entries = []
    counts = Counter()
    for reward_id, source, earned_from in candidates:
        reward = canonical_reward_for_id(reward_id)
        if not _enemy_reward_allowed_for_mission(reward, mission):
            continue
        effect_id = str(reward.get('enemy_effect_id') or '')
        maximum = _shop_enemy_maximum(run, reward)
        if not effect_id or counts[effect_id] >= maximum:
            continue
        if run.endless and reward.get('enemy_effect') == 'unit':
            # Carry the limit through canonicalization into every map buff
            # application; changing selection alone would still clamp at five.
            reward = {
                **reward,
                'enemy_maximum': maximum,
                'enemy_player_unit_limits': True,
                '_runtime_canonical': True,
            }
        counts[effect_id] += 1
        entries.append({
            'reward': reward,
            'source': source,
            'earned_from': earned_from,
        })
    return entries
