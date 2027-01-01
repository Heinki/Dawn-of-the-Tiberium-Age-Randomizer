"""Generate a complete run from player settings without a launcher or game install."""

from copy import deepcopy

from randomizer.config.player import DEFAULT_CONFIG, deep_merge, normalize_mission_exclusions
from randomizer.missions.catalogue import (
    filter_missions_by_build_settings, mission_matches_campaign,
)
from randomizer.rewards.catalogue import MAX_REWARDS_PER_CHECK
from randomizer.rewards.arsenal import ARSENAL_MODE
from randomizer.ui.config import CAMPAIGN_FILTERS, PROGRESSION_MODES, REWARD_MODES
from .reward_controller import RewardGeneration
from .seed_controller import SeedGeneration
from .starting_unlocks import StartingUnlocks
from .state_controller import GenerationSettings


class RunGenerator(SeedGeneration, RewardGeneration, GenerationSettings, StartingUnlocks):
    """Use the same generation methods as the GUI, with explicit inputs."""

    def config_reward_settings(self):
        settings = super().config_reward_settings()
        if self.config.get('coop_mode'):
            from randomizer.coop.settings import safe_settings
            settings = safe_settings(settings, self.config['coop_player_count'])
        return settings

    current_reward_settings = config_reward_settings

    def reward_pool_for_code(self, code):
        rewards = super().reward_pool_for_code(code)
        if self.config.get('coop_mode'):
            from randomizer.coop.settings import supported_reward
            rewards = [reward for reward in rewards if supported_reward(reward)]
        return rewards

    def configured_manual_starting_rewards(self):
        rewards = super().configured_manual_starting_rewards()
        if self.config.get('coop_mode'):
            from randomizer.coop.settings import supported_reward
            rewards = [reward for reward in rewards if supported_reward(reward)]
        return rewards

    def active_progression_mode(self):
        return self.config['progression_mode']

    def __init__(self, settings, missions):
        if not isinstance(settings, dict):
            raise ValueError('launcher_settings must be a mapping.')
        if 'generation' in settings and not isinstance(settings['generation'], dict):
            raise ValueError('launcher_settings.generation must be a mapping.')
        self.config = deep_merge(DEFAULT_CONFIG, settings)
        self.state = {}
        if self.config.get('coop_mode'):
            from randomizer.coop.feature import player_count
            count = player_count(self.config.get('coop_player_count', 2))
            self.config['coop_player_count'] = count
            missions = [mission for mission in missions if mission.get('coop_player_count') == count]
        elif any(not mission.get('coop_mode') for mission in missions):
            missions = [mission for mission in missions if not mission.get('coop_mode')]
        self.missions = deepcopy(missions)
        self._mission_by_code = {mission['code']: mission for mission in self.missions}

    def generate(self, seed):
        config = self.config
        generation = config['generation']
        normalize_mission_exclusions(generation)
        mode = config['progression_mode']
        campaign = config['campaign_filter']
        cooperative = bool(config.get('coop_mode'))
        campaigns = ('All Campaigns', 'GDI', 'Nod', 'Allies', 'Soviet') if cooperative else CAMPAIGN_FILTERS
        if cooperative and mode not in ('Grid Mode', 'Shop Mode'):
            raise ValueError('Native co-op supports Grid Mode and Shop Mode.')
        reward_mode = generation['reward_mode']
        for name, value, choices in (
            ('progression_mode', mode, PROGRESSION_MODES),
            ('campaign_filter', campaign, campaigns),
            ('generation.reward_mode', reward_mode, REWARD_MODES),
        ):
            if value not in choices:
                raise ValueError(f'Invalid {name}: {value!r}. Expected one of {choices}.')
        mission_settings = {
            key: bool(generation[key]) for key in (
                'include_no_build_missions', 'include_no_build_production_missions',
                'include_operation_missions', 'prioritize_no_build_missions',
            )
        }
        excluded = set(generation['excluded_mission_codes'])
        missions = [mission for mission in self.missions
                    if mission['code'].upper() not in excluded
                    and (campaign == CAMPAIGN_FILTERS[0]
                         or mission_matches_campaign(mission, campaign))]
        missions = filter_missions_by_build_settings(
            missions,
            include_true_no_build=mission_settings['include_no_build_missions'],
            include_no_build_production=mission_settings['include_no_build_production_missions'],
            include_operation_missions=mission_settings['include_operation_missions'],
        )
        included = generation.get('included_mission_codes')
        if mode == 'Grid Mode' and included is not None:
            allowed = set(included)
            missions = [mission for mission in missions if mission['code'].upper() in allowed]
        if not missions:
            raise ValueError('Selected settings leave no missions to generate.')
        if cooperative and type(config['mission_goal']) is int and config['mission_goal'] > 0:
            config['mission_goal'] = min(config['mission_goal'], len(missions))
        for key, maximum in (('mission_goal', len(self.missions)),
                             ('rewards_per_objective', MAX_REWARDS_PER_CHECK)):
            value = config[key]
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise ValueError(f'{key} must be an integer between 1 and {maximum}.')
        self._seed_generation_context = {
            'campaign_filter': campaign,
            'reward_mode': reward_mode,
            'use_act_based_reward_multipliers': config['use_act_based_reward_multipliers'],
        }
        settings = self.config_reward_settings()
        if reward_mode == ARSENAL_MODE:
            settings.update(randomize_unit_access=False, start_with_tier_one_units=False,
                            start_with_tier_one_defenses=False, starting_reward_count=0,
                            starting_unlock_rewards=[])
            if not settings['arsenal']['factions']:
                raise ValueError('Randomizer Arsenal requires at least one faction.')
        if settings['starting_reward_count'] and not settings['starting_reward_types']:
            raise ValueError('Starting Rewards needs at least one allowed reward type.')
        if settings['include_buff_rewards'] and not settings['enabled_buff_types']:
            raise ValueError('Buff rewards need at least one enabled buff type.')
        if not any(settings['reward_weights']['main'].values()):
            raise ValueError('Enable at least one main reward weight.')
        self._reward_settings_override = settings
        units = self.starting_tier_one_unit_ids_for_seed(seed, settings)
        defenses = self.starting_tier_one_defense_ids_for_seed(settings, seed=seed)
        self._starting_unit_ids_override = units
        self._starting_defense_ids_override = defenses
        options = {
            **self._seed_generation_context,
            'seed': seed,
            'seed_was_explicit': False,
            'seed_missions': missions,
            'mission_goal': len(missions) if mode == 'Shop Mode' else min(config['mission_goal'], len(missions)),
            'rewards_per_check': config['rewards_per_objective'],
            'rewards_on_victory_only': True,
            'unlock_all_grid_rewards': config['unlock_all_rewards_after_final_grid_mission'],
            'reward_settings': settings,
            'starting_unit_ids': units,
            'starting_defense_ids': defenses,
            'progression_mode': mode,
            'two_start_positions': config['grid_two_start_positions'],
            'required_victory_missions': config.get('required_victory_missions', 1),
            'mission_pool_settings': mission_settings,
        }
        state = self.build_seed_generation(options)['state']
        # Wall-clock time must not change slot data for an identical AP seed.
        state.pop('created_at', None)
        if cooperative:
            state.update(coop_mode=True, coop_player_count=config['coop_player_count'],
                         coop_metadata={mission['code']: mission['coop_metadata_hash'] for mission in missions})
        return state
