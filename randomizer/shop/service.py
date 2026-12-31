"""Filesystem boundary for Shop lifecycle and purchase transactions."""

from dataclasses import replace
from uuid import uuid4

from randomizer.coop.settings import supported_reward

from .active import (
    active_shop_power_ids,
    active_shop_reward_ids,
    active_shop_rewards,
    active_shop_role_tech_ids,
    active_shop_tech_ids,
    role_buff_stack_count,
)
from .archipelago_purchases import (
    commit_archipelago_purchase,
    pending_archipelago_purchase_ids,
    reconcile_archipelago_purchases,
    validate_archipelago_purchase,
)
from .catalogue import (
    canonical_reward_for_id,
    catalogue_entry,
    shop_entry_available,
    shop_entry_excluded,
)
from .config import SHOP_CONFIG
from .economy import (
    permanent_buff_price,
    permanent_power_buff_price,
    permanent_power_price,
    permanent_unit_price,
    run_reward_price,
)
from .meta import (
    purchase_permanent_unit as apply_permanent_unit_purchase,
    purchase_permanent_power as apply_permanent_power_purchase,
    purchase_permanent_buff as apply_permanent_buff_purchase,
    refund_permanent_unit_buff as apply_permanent_unit_buff_refund,
    refund_permanent_power_buff as apply_permanent_power_buff_refund,
    purchase_permanent_upgrade as apply_permanent_upgrade_purchase,
    refund_permanent_upgrade as apply_permanent_upgrade_refund,
)
from .mission_modifiers import shop_enemy_scaling_entries
from .model import RunStatus, ShopProfile, ShopRewardType
from .modifiers import (
    modifier_allows_shop_offer,
    modifier_effects,
    modifier_shop_faction,
)
from .persistence import ShopRepository
from .purchases import apply_validated_run_purchase, validate_run_purchase
from .random_modifiers import random_training_entry, random_training_price
from .transitions import (
    ShopTransitionError,
    abandon_run,
    apply_mission_failure,
    apply_mission_difficulty_assist,
    apply_mission_victory,
    commit_selected_mission,
    reroll_missions,
    merge_archipelago_entitlements,
    select_mission,
    start_new_run,
    unlock_precondition_choices,
)


class ShopProgressionService:
    def __init__(self, repository=None, *, loadout=None):
        self.repository = repository or ShopRepository()
        self.loadout = loadout or (lambda run: run)

    def start_run(self, **run_options):
        profile, current_run = self.repository.load()
        if current_run is not None and current_run.status is RunStatus.ACTIVE:
            raise ShopTransitionError(
                'Cannot replace an active Shop run; fail or complete it first'
            )
        requested_run_id = str(run_options.get('run_id') or '')
        if current_run is not None and current_run.run_id == requested_run_id:
            raise ShopTransitionError(
                f'New Shop run must not reuse run_id {requested_run_id!r}'
            )
        transition = start_new_run(profile, **run_options)
        self.repository.commit(
            transition.profile,
            transition.run,
            transition.transaction_id,
        )
        return transition

    def reset_profile(self):
        """Atomically clear permanent progression and current run state."""
        profile = ShopProfile()
        self.repository.commit(
            profile,
            None,
            f'shop-profile-reset:{uuid4()}',
        )
        return profile, None

    def interrupt_mission(self, mission_code, *, run_id, stage):
        """Release only this unresolved attempt, preserving every stage resource.

        Unknown exits are not defeats. Identity checks keep a late cleanup from
        unlocking a newer stage or a different run. Repeating recovery is safe.
        """
        run = self.repository.load_run()
        if (run is None or run.run_id != run_id or run.stage != stage
                or run.status is not RunStatus.ACTIVE or not run.mission_committed
                or run.selected_mission_code != str(mission_code or '').upper()):
            return run
        recovered = replace(run, mission_committed=False)
        self.repository.save_run(recovered)
        return recovered

    def commit_mission(self, mission_code):
        run = self.repository.load_run()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        committed = commit_selected_mission(run, mission_code)
        if committed != run:
            self.repository.save_run(committed)
        return committed

    def sync_archipelago_entitlements(
        self, ap_identity, reward_ids, *, current_run=None
    ):
        run = (
            self.repository.load_run()
            if current_run is None
            else current_run
        )
        if run is None:
            return None
        updated = merge_archipelago_entitlements(
            run, ap_identity, reward_ids
        )
        if updated != run:
            self.repository.save_run(updated)
        return updated

    def select_mission(self, mission_code):
        run = self.repository.load_run()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        selected = select_mission(run, mission_code)
        if selected != run:
            self.repository.save_run(selected)
        return selected

    def purchase_archipelago_location(
        self,
        identity,
        location_id,
        *,
        cost,
        connected,
        available_location_ids,
        checked_location_ids=(),
    ):
        profile = self.repository.load_profile()
        validation = validate_archipelago_purchase(
            profile,
            identity,
            location_id,
            cost=cost,
            connected=connected,
            available_location_ids=available_location_ids,
            checked_location_ids=checked_location_ids,
        )
        if validation.allowed:
            self.repository.save_profile(
                commit_archipelago_purchase(profile, identity, validation)
            )
        return validation

    def pending_archipelago_purchase_ids(self, identity):
        return pending_archipelago_purchase_ids(
            self.repository.load_profile(), identity
        )

    def reconcile_archipelago_purchases(self, identity, checked_location_ids):
        profile = self.repository.load_profile()
        updated = reconcile_archipelago_purchases(
            profile, identity, checked_location_ids
        )
        if updated != profile:
            self.repository.save_profile(updated)
        return updated

    def reroll(self, mission_offers, *, replaced_mission_code=None):
        profile, run = self.repository.load()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        if run.reward_settings.get('classic_mission_order'):
            raise ShopTransitionError('Classic Shop follows the saved campaign order')
        if modifier_effects(run.modifiers)['disable_rerolls']:
            raise ShopTransitionError('Run modifiers disable mission rerolls')
        upgrade = SHOP_CONFIG.permanent_upgrades['mission_reroll']
        maximum = (
            profile.upgrade_level('mission_reroll')
            * int(upgrade.effects['rerolls_per_level'])
        )
        updated = reroll_missions(
            run,
            mission_offers,
            maximum_rerolls=maximum,
            replaced_mission_code=replaced_mission_code,
        )
        self.repository.save_run(updated)
        return updated

    def ease_mission(self, mission_code):
        profile, run = self.repository.load()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        if modifier_effects(run.modifiers)['disable_assists']:
            raise ShopTransitionError(
                'Run modifiers disable difficulty assists'
            )
        upgrade = SHOP_CONFIG.permanent_upgrades['mission_difficulty_assist']
        maximum = (
            profile.upgrade_level('mission_difficulty_assist')
            * int(upgrade.effects['assists_per_level'])
        )
        updated = apply_mission_difficulty_assist(
            run, mission_code, maximum_assists=maximum
        )
        self.repository.save_run(updated)
        return updated

    def unlock_preconditions(self, mission_code, cost):
        run = self.repository.load_run()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        updated = unlock_precondition_choices(run, mission_code, cost)
        if updated != run:
            self.repository.save_run(updated)
        return updated

    def purchase_random_training(self):
        run = self.repository.load_run()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        if not random_training_price(run):
            raise ShopTransitionError('Field Training.. for Dummies is not active')
        entry = random_training_entry(run, self.loadout(run))
        if entry is None:
            raise ShopTransitionError('No eligible unit upgrades remain')
        return self._purchase_run_reward(entry.reward_id, random_training=True)

    def purchase_run_reward(self, reward_id, *, buy_max=False):
        return self._purchase_run_reward(reward_id, buy_max=buy_max)

    def _purchase_run_reward(
        self, reward_id, *, random_training=False, buy_max=False
    ):
        """Apply one or all affordable purchases, then save the run once."""
        profile, run = self.repository.load()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        if buy_max:
            entry = catalogue_entry(canonical_reward_for_id(reward_id))
            if entry is None or entry.reward_type not in {
                ShopRewardType.UNIT_BUFF, ShopRewardType.POWER_BUFF
            }:
                raise ShopTransitionError(
                    'Buy Max is only available for unit and power buffs'
                )
        quantity = 0
        total_cost = 0
        while True:
            updated, validation = self._apply_run_reward_purchase(
                profile, run, reward_id,
                random_training=random_training,
            )
            if not validation.allowed:
                if not quantity:
                    return validation
                break
            run = updated
            purchased = validation
            quantity += 1
            total_cost += validation.cost
            if not buy_max:
                break
        self.repository.save_run(run)
        return replace(purchased, cost=total_cost, quantity=quantity)

    def _apply_run_reward_purchase(
        self, profile, run, reward_id, *, random_training=False
    ):
        team_run = self.loadout(run)
        if random_training:
            selected = random_training_entry(run, team_run)
            if selected is None or selected.reward_id != reward_id:
                raise ShopTransitionError('Random training offer changed')
        reward = canonical_reward_for_id(reward_id)
        entry = catalogue_entry(reward)
        if entry is None or entry.reward_type not in {
            ShopRewardType.UNIT_ACCESS,
            ShopRewardType.UNIT_BUFF,
            ShopRewardType.POWER_ACCESS,
            ShopRewardType.POWER_BUFF,
        }:
            return run, validate_run_purchase(
                reward,
                price=0,
                run_coins=run.run_coins,
                shop_eligible=False,
            )
        buff_purchase = entry.reward_type in {
            ShopRewardType.UNIT_BUFF, ShopRewardType.POWER_BUFF
        }
        token_definition = SHOP_CONFIG.permanent_upgrades['free_buff_token']
        token_capacity = (
            profile.upgrade_level('free_buff_token')
            * int(token_definition.effects['tokens_per_level'])
        )
        use_free_token = bool(
            buff_purchase
            and run.free_buff_tokens_used_stage < token_capacity
        )
        stacks = role_buff_stack_count(active_shop_rewards(team_run), reward)
        coupon_definition = SHOP_CONFIG.permanent_upgrades['coupon_book']
        coupon_discount = (
            profile.upgrade_level('coupon_book')
            * int(coupon_definition.effects['ore_per_level'])
            if run.coupon_used_stage != run.stage else 0
        )
        price = 0 if use_free_token else run_reward_price(
            entry,
            current_stacks=stacks,
            shop_discount_level=profile.upgrade_level('shop_discount'),
            modifiers=run.modifiers,
            run=run,
            specialization_level=profile.upgrade_level(
                'discount_specialization'
            ),
            coupon_discount_ore=coupon_discount,
        )
        if random_training:
            price = 0 if use_free_token else random_training_price(run)
            coupon_discount = 0
        owned = active_shop_reward_ids(team_run)
        effects = modifier_effects(run.modifiers)
        stock_faction = str(
            run.reward_settings.get('shop_faction_filter')
            or run.campaign_filter
        )
        if entry.reward_type in {
            ShopRewardType.UNIT_ACCESS,
            ShopRewardType.POWER_ACCESS,
        }:
            stock_faction = modifier_shop_faction(
                run.modifiers,
                run.stage,
                stock_faction,
                run_key=f'{run.seed}:{run.run_id}',
            )
        elif effects['rotate_shop_faction']:
            stock_faction = 'All Campaigns'
        if (
            effects['cross_faction_power_offers']
            and entry.reward_type is ShopRewardType.POWER_ACCESS
        ):
            stock_faction = 'All Campaigns'
        shop_eligible = (
            (not run.reward_settings.get('coop_mode') or supported_reward(reward))
            and modifier_allows_shop_offer(
                entry, reward, run.modifiers, automatic=random_training,
            )
            and not shop_entry_excluded(entry, run.reward_settings)
            and shop_entry_available(
                entry,
                campaign_filter=stock_faction,
                reward_mode=run.reward_mode,
                strict_faction=True,
            )
        )
        validation = validate_run_purchase(
            reward,
            price=price,
            run_coins=run.run_coins,
            run_status=run.status,
            mission_committed=run.mission_committed,
            owned_reward_ids=owned,
            active_tech_ids=active_shop_tech_ids(team_run),
            active_equivalent_tech_ids=active_shop_role_tech_ids(team_run),
            active_power_ids=active_shop_power_ids(team_run),
            current_stacks=stacks,
            shop_eligible=shop_eligible,
        )
        if validation.allowed:
            updated = apply_validated_run_purchase(
                run,
                reward,
                validation,
                consume_free_buff_token=use_free_token,
            )
            if not use_free_token and coupon_discount:
                updated = replace(updated, coupon_used_stage=run.stage)
            if updated.stock_lock_reward_id == entry.reward_id:
                updated = replace(
                    updated,
                    stock_lock_reward_id=None,
                    stock_lock_stage=None,
                )
        return (updated if validation.allowed else run), validation

    def lock_shop_offer(self, reward_id):
        profile, run = self.repository.load()
        if run is None or run.status is not RunStatus.ACTIVE:
            raise ShopTransitionError('Stock Lock requires an active Shop run')
        if run.mission_committed:
            raise ShopTransitionError('Cannot lock stock during a mission')
        if profile.upgrade_level('stock_lock') <= 0:
            raise ShopTransitionError('Purchase Stock Lock first')
        entry = catalogue_entry(canonical_reward_for_id(reward_id))
        if entry is None or entry.reward_type not in {
            ShopRewardType.UNIT_ACCESS, ShopRewardType.POWER_ACCESS
        }:
            raise ShopTransitionError('Only access offers can be stock-locked')
        if run.reward_settings.get('coop_mode') and not supported_reward(
            canonical_reward_for_id(reward_id)
        ):
            raise ShopTransitionError('This reward is unavailable in Co-op')
        updated = replace(
            run,
            stock_lock_reward_id=entry.reward_id,
            stock_lock_stage=run.stage,
        )
        self.repository.save_run(updated)
        return updated

    def purchase_permanent_unit(self, reward_id):
        profile, run = self.repository.load()
        if run is not None and run.status is RunStatus.ACTIVE:
            raise ShopTransitionError(
                'Permanent purchases are locked during an active Shop run'
            )
        reward = canonical_reward_for_id(reward_id)
        entry = catalogue_entry(reward)
        shop_eligible = bool(
            entry is not None
            and entry.reward_type is ShopRewardType.UNIT_ACCESS
        )
        price = permanent_unit_price(entry.target_id) if shop_eligible else 0
        outcome = apply_permanent_unit_purchase(
            profile, reward, price=price, shop_eligible=shop_eligible
        )
        if outcome.validation.allowed:
            self.repository.save_profile(outcome.profile)
        return outcome

    def purchase_permanent_buff(self, reward_id, *, buy_max=False):
        profile, run = self.repository.load()
        if run is not None and run.status is RunStatus.ACTIVE:
            raise ShopTransitionError(
                'Permanent purchases are locked during an active Shop run'
            )
        reward = canonical_reward_for_id(reward_id)
        entry = catalogue_entry(reward)
        shop_eligible = bool(entry is not None and entry.reward_type in {
            ShopRewardType.UNIT_BUFF,
            ShopRewardType.POWER_BUFF,
        })
        if not shop_eligible:
            price = 0
        elif entry.reward_type is ShopRewardType.POWER_BUFF:
            price = permanent_power_buff_price(
                entry.target_id,
                payload_shop_price_target_id=(
                    entry.payload_shop_price_target_id
                ),
            )
        else:
            price = permanent_buff_price(entry.target_id)
        outcome = apply_permanent_buff_purchase(
            profile, reward, price=price, shop_eligible=shop_eligible,
            buy_max=buy_max,
        )
        if outcome.validation.allowed:
            self.repository.save_profile(outcome.profile)
        return outcome

    def refund_permanent_unit_buff(self, reward_id):
        profile, run = self.repository.load()
        if run is not None and run.status is RunStatus.ACTIVE:
            raise ShopTransitionError(
                'Permanent buff respec is locked during an active Shop run'
            )
        reward = canonical_reward_for_id(reward_id)
        entry = catalogue_entry(reward)
        eligible = bool(
            entry is not None
            and entry.reward_type is ShopRewardType.UNIT_BUFF
        )
        price = permanent_buff_price(entry.target_id) if eligible else 0
        outcome = apply_permanent_unit_buff_refund(
            profile, reward, price=price, shop_eligible=eligible
        )
        if outcome.validation.allowed:
            self.repository.save_profile(outcome.profile)
        return outcome

    def refund_permanent_power_buff(self, reward_id):
        profile, run = self.repository.load()
        if run is not None and run.status is RunStatus.ACTIVE:
            raise ShopTransitionError(
                'Permanent buff respec is locked during an active Shop run'
            )
        reward = canonical_reward_for_id(reward_id)
        entry = catalogue_entry(reward)
        eligible = bool(
            entry is not None
            and entry.reward_type is ShopRewardType.POWER_BUFF
        )
        price = (
            permanent_power_buff_price(
                entry.target_id,
                payload_shop_price_target_id=entry.payload_shop_price_target_id,
            ) if eligible else 0
        )
        outcome = apply_permanent_power_buff_refund(
            profile, reward, price=price, shop_eligible=eligible
        )
        if outcome.validation.allowed:
            self.repository.save_profile(outcome.profile)
        return outcome

    def purchase_permanent_power(self, reward_id):
        profile, run = self.repository.load()
        if run is not None and run.status is RunStatus.ACTIVE:
            raise ShopTransitionError(
                'Permanent purchases are locked during an active Shop run'
            )
        reward = canonical_reward_for_id(reward_id)
        entry = catalogue_entry(reward)
        shop_eligible = bool(
            entry is not None
            and entry.reward_type is ShopRewardType.POWER_ACCESS
        )
        price = permanent_power_price(entry.target_id) if shop_eligible else 0
        outcome = apply_permanent_power_purchase(
            profile, reward, price=price, shop_eligible=shop_eligible
        )
        if outcome.validation.allowed:
            self.repository.save_profile(outcome.profile)
        return outcome

    def purchase_permanent_upgrade(self, upgrade_id):
        profile, run = self.repository.load()
        if run is not None and run.status is RunStatus.ACTIVE:
            raise ShopTransitionError(
                'Permanent purchases are locked during an active Shop run'
            )
        outcome = apply_permanent_upgrade_purchase(profile, upgrade_id)
        if outcome.validation.allowed:
            self.repository.save_profile(outcome.profile)
        return outcome

    def refund_permanent_upgrade(self, upgrade_id):
        profile, run = self.repository.load()
        if run is not None and run.status is RunStatus.ACTIVE:
            raise ShopTransitionError(
                'Permanent upgrade respec is locked during an active Shop run'
            )
        outcome = apply_permanent_upgrade_refund(profile, upgrade_id)
        if outcome.validation.allowed:
            self.repository.save_profile(outcome.profile)
        return outcome

    def record_victory(self, mission_code, *, next_offers=(), mission=None):
        profile, run = self.repository.load()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        offer = next((
            item for item in run.mission_offers
            if item.mission_code == str(mission_code).upper()
        ), None)
        enemy_buff_count = (
            len(shop_enemy_scaling_entries(
                run, offer, mission,
                challenge_slots=profile.upgrade_level(
                    'permanent_challenge_slots'
                ),
            ))
            if mission is not None else 0
        )
        transition = apply_mission_victory(
            profile, run, mission_code, next_offers=next_offers, mission=mission,
            enemy_buff_count=enemy_buff_count,
        )
        if transition.changed:
            self.repository.commit(
                transition.profile,
                transition.run,
                transition.victory_key,
            )
        return transition

    def record_failure(self, mission_code, *, revival_offers=()):
        profile, run = self.repository.load()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        revival_definition = SHOP_CONFIG.permanent_upgrades[
            'emergency_revival'
        ]
        salvage_definition = SHOP_CONFIG.permanent_upgrades[
            'recovery_salvage'
        ]
        effects = modifier_effects(run.modifiers)
        transition = apply_mission_failure(
            run,
            mission_code,
            profile=profile,
            maximum_emergency_revivals=(
                0 if effects['disable_revivals'] else
                profile.upgrade_level('emergency_revival')
                * int(revival_definition.effects['revivals_per_run'])
            ),
            revival_offers=revival_offers,
            salvage_run_coins=(
                profile.upgrade_level('recovery_salvage')
                * int(salvage_definition.effects['ore_per_level'])
            ),
            maximum_salvaged_run_coins=int(
                salvage_definition.effects['maximum_saved_ore']
            ),
        )
        if transition.changed:
            if transition.profile is not None:
                self.repository.commit(
                    transition.profile,
                    transition.run,
                    f'{run.run_id}:{run.stage}:{mission_code}:failure',
                )
            else:
                self.repository.save_run(transition.run)
        return transition

    def give_up_run(self):
        run = self.repository.load_run()
        if run is None:
            raise ShopTransitionError('No Shop run exists')
        transition = abandon_run(run)
        if transition.changed:
            self.repository.save_run(transition.run)
        return transition
