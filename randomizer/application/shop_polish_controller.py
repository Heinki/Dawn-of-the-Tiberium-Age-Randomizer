"""Shop Mode presentation, sorting, tooltips, and run summaries."""

from collections import Counter
from tkinter import ttk

from randomizer.missions.catalogue import mission_build_label, normalize_faction
from randomizer.rewards.catalogue import BUFF_TARGETS, unit_display_label
from randomizer.rewards.display import (
    buff_effect_comparison_lines, buff_effect_lines, reward_display_name,
    unit_buff_counts,
)
from randomizer.rewards.rules import expand_equivalent_role_buffs
from randomizer.shop.active import (
    active_shop_power_ids,
    active_shop_rewards,
    active_shop_role_tech_ids,
    active_shop_tech_ids,
    role_buff_stack_count,
)
from randomizer.shop.catalogue import (
    canonical_reward_for_id,
    shop_entry_available,
)
from randomizer.shop.economy import (
    mission_reward,
    run_reward_price,
)
from randomizer.shop.model import RunStatus, ShopRewardType
from randomizer.shop.modifiers import (
    hidden_offer_codes,
    modifier_allows_shop_offer,
    modifier_difficulty,
    modifier_effects,
    modifier_shop_faction,
    stage_enemy_gap_category,
)
from randomizer.shop.text import gem_text
from randomizer.shop.inventory import (
    guarantee_premium_offer,
    preserve_locked_offer,
    rotating_power_inventory,
    rotating_unit_inventory,
)
from randomizer.shop.mission_modifiers import (
    mission_modifier_for_run_offer,
)
from randomizer.shop.summary import (
    enemy_buff_breakdown_lines,
    reward_breakdown_lines,
    run_modifier_reward_lines,
    run_summary_lines,
)
from randomizer.shop.transitions import ShopTransitionError

from .shop_archipelago_controller import ShopArchipelagoController


class ShopPolishController(ShopArchipelagoController):
    @staticmethod
    def _shop_unit_base_stats(target_id):
        """Return installed DTA values for every Shop unit identity."""
        target = BUFF_TARGETS.get(str(target_id or '').upper())
        if not target or target.get('global_buff'):
            return ''

        def number(value):
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                return str(value)
            return str(int(numeric)) if numeric.is_integer() else f'{numeric:g}'

        category = {
            'infantry': 'Infantry',
            'vehicles': 'Vehicle',
            'aircraft': 'Aircraft',
            'defenses': 'Defense',
        }.get(target.get('category'), str(target.get('category') or 'Unit').title())
        lines = [
            'Base stats:',
            f'  Type: {category}',
            f'  Cost: {number(target.get("cost", 0))} credits',
            f'  Health: {number(target.get("strength", 0))} HP',
        ]
        armor = str(target.get('armor') or '').strip()
        if armor:
            lines.append(f'  Armor: {armor}')
        speed = target.get('speed', 0)
        if speed:
            lines.append(f'  Speed: {number(speed)}')
        sight = target.get('sight', 0)
        if sight:
            lines.append(f'  Sight: {number(sight)} cells')
        ammo = target.get('ammo', 0)
        if ammo:
            lines.append(f'  Ammo: {number(ammo)}')
        passengers = target.get('passengers', 0)
        if passengers:
            lines.append(f'  Passengers: {number(passengers)}')
        build_limit = target.get('build_limit', 0)
        if build_limit:
            lines.append(f'  Build limit: {number(build_limit)}')
        deploys_into = str(target.get('deploys_into') or '').strip()
        if deploys_into:
            lines.append(f'  Deploys into: {deploys_into}')

        weapons = target.get('weapons') or {}
        if weapons:
            lines.append('  Weapons:')
            for weapon_id, stats in weapons.items():
                values = []
                for label, key in (
                    ('damage', 'damage'), ('ROF', 'rof'), ('range', 'range')
                ):
                    value = stats.get(key, 0)
                    if value:
                        values.append(f'{label} {number(value)}')
                if values:
                    lines.append(f'    {weapon_id}: {", ".join(values)}')
        return '\n'.join(lines)

    def configure_shop_embedded_button_tree(self, tree, button_attribute):
        """Keep real buttons aligned with visible Treeview action cells."""
        scrollbar = getattr(tree, '_shop_vertical_scrollbar', None)
        horizontal_scrollbar = getattr(
            tree, '_shop_horizontal_scrollbar', None
        )

        def schedule_reflow(_event=None):
            self._schedule_shop_tree_button_reflow(tree, button_attribute)

        if scrollbar is not None:
            def update_scrollbar(first, last):
                scrollbar.set(first, last)
                schedule_reflow()

            def scroll_tree(*args):
                tree.yview(*args)
                schedule_reflow()

            tree.configure(yscrollcommand=update_scrollbar)
            scrollbar.configure(command=scroll_tree)
        if horizontal_scrollbar is not None:
            def update_horizontal_scrollbar(first, last):
                horizontal_scrollbar.set(first, last)
                schedule_reflow()

            def scroll_tree_horizontally(*args):
                tree.xview(*args)
                schedule_reflow()

            tree.configure(xscrollcommand=update_horizontal_scrollbar)
            horizontal_scrollbar.configure(command=scroll_tree_horizontally)
        tree.bind('<Configure>', schedule_reflow, add='+')
        tree.bind('<MouseWheel>', schedule_reflow, add='+')
        tree.bind('<Button-4>', schedule_reflow, add='+')
        tree.bind('<Button-5>', schedule_reflow, add='+')

    def _schedule_shop_tree_button_reflow(self, tree, button_attribute):
        if getattr(tree, '_shop_button_reflow_pending', False):
            return
        tree._shop_button_reflow_pending = True

        def reflow():
            tree._shop_button_reflow_pending = False
            self._position_shop_tree_buttons(tree, button_attribute)

        tree.after_idle(reflow)

    def _position_shop_tree_buttons(self, tree, button_attribute):
        if not tree.winfo_exists():
            return
        for iid, button in self.__dict__.get(button_attribute, {}).items():
            if not button.winfo_exists():
                continue
            bounds = tree.bbox(iid, 'upgrades')
            if not bounds:
                button.place_forget()
                continue
            x, y, width, height = bounds
            inset = 5
            button_height = min(30, max(22, height - 8))
            button.place(
                x=x + inset,
                y=y + max(0, (height - button_height) // 2),
                width=max(24, width - inset * 2),
                height=button_height,
            )

    def _rebuild_shop_catalogue_upgrade_buttons(self):
        self._sync_shop_tree_buttons(
            self.shop_catalogue_tree, '_shop_catalogue_upgrade_buttons',
            self._shop_catalogue_upgrade_targets,
            self._open_shop_catalogue_upgrade_button,
        )

    def _sync_shop_tree_buttons(self, tree, attribute, targets, open_upgrades):
        """Reuse row buttons instead of destroying all widgets after a purchase."""
        buttons = self.__dict__.setdefault(attribute, {})
        for iid in tuple(buttons):
            if iid not in targets:
                buttons.pop(iid).destroy()
        for iid, target in targets.items():
            button = buttons.get(iid)
            if button is None:
                button = ttk.Button(
                    tree, text='Open Upgrades', style='Launch.TButton',
                    takefocus=False,
                )
                buttons[iid] = button
                def activate(_event=None, row=iid, widget=button):
                    open_upgrades(row, widget._shop_upgrade_target)
                    return 'break'

                button.configure(command=activate)
                # Explicit binding preserves embedded button behavior on Windows.
                button.bind('<ButtonRelease-1>', activate)
            button._shop_upgrade_target = target
        self._schedule_shop_tree_button_reflow(tree, attribute)

    def _open_shop_catalogue_upgrade_button(self, iid, target):
        self.shop_catalogue_tree.selection_set(iid)
        self._show_shop_buffs_for_target(target[0], power=target[1])

    def _rebuild_shop_loadout_upgrade_buttons(self):
        self._sync_shop_tree_buttons(
            self.shop_loadout_tree, '_shop_loadout_upgrade_buttons',
            self._shop_current_loadout_targets,
            self._open_shop_loadout_upgrade_button,
        )

    def _open_shop_loadout_upgrade_button(self, iid, target):
        self.shop_loadout_tree.selection_set(iid)
        self._show_shop_buffs_for_target(target[0], power=target[1])

    def configure_shop_tree_tags(self):
        dark = bool(self.dark_mode_var.get())
        colors = {
            'available': (
                '#183d28' if dark else '#dafbe1',
                '#7ee787' if dark else '#116329',
            ),
            'owned': (
                '#17365d' if dark else '#ddf4ff',
                '#79c0ff' if dark else '#0550ae',
            ),
            'stacked': (
                '#3b285e' if dark else '#fbefff',
                '#d2a8ff' if dark else '#8250df',
            ),
            'maxed': (
                '#4d3b16' if dark else '#fff8c5',
                '#f2cc60' if dark else '#7d4e00',
            ),
            'unavailable': (
                '#161b22' if dark else '#f6f8fa',
                '#6e7681' if dark else '#8c959f',
            ),
            'selected_loadout': (
                '#17365d' if dark else '#ddf4ff',
                '#79c0ff' if dark else '#0550ae',
            ),
        }
        for tree_name in (
            'shop_catalogue_tree',
            'shop_permanent_unit_tree',
            'shop_permanent_power_tree',
            'shop_upgrade_tree',
            'shop_permanent_buff_tree',
            'shop_permanent_power_buff_tree',
            'shop_loadout_upgrade_tree',
        ):
            tree = getattr(self, tree_name, None)
            if tree is None:
                continue
            for tag, (background, foreground) in colors.items():
                tree.tag_configure(
                    tag, background=background, foreground=foreground
                )

    def _shop_mode_context_selected(self):
        variable = self.__dict__.get('progression_mode_var')
        return bool(variable is not None and variable.get() == 'Shop Mode')

    def _shop_context_run(self):
        launch_run = self.__dict__.get('_shop_launch_run')
        if launch_run is not None:
            return launch_run
        if not self._shop_mode_context_selected():
            return None
        # The controller reloads after transitions. View lookups share that
        # snapshot instead of reparsing the same run for each widget.
        return self.__dict__.get('shop_run')

    def _shop_ui_rewards(self):
        run = self._shop_context_run()
        if run is not None:
            return tuple(active_shop_rewards(run))
        if not self._shop_mode_context_selected():
            return None
        profile = self.__dict__.get('shop_profile')
        return tuple(
            canonical_reward_for_id(reward_id)
            for reward_id in (
                (
                    *profile.permanent_unit_unlocks,
                    *profile.permanent_power_unlocks,
                ) if profile is not None else ()
            )
        )

    def canonical_earned_rewards(self):
        rewards = self._shop_ui_rewards()
        if rewards is not None:
            return rewards
        return super().canonical_earned_rewards()

    def starting_reward_source_items(self):
        """Keep the reused unlock dashboard isolated from an older normal seed."""
        if not self._shop_mode_context_selected():
            return super().starting_reward_source_items()
        run = self._shop_context_run()
        if run is None:
            return []
        return [
            ('Selected permanent Shop unlock', canonical_reward_for_id(reward_id))
            for reward_id in (
                *run.selected_permanent_units,
                *run.permanent_power_unlocks_snapshot,
            )
        ]

    def unlock_dashboard_sources(self):
        rewards = self._shop_ui_rewards()
        if rewards is None:
            return super().unlock_dashboard_sources()
        run = self._shop_context_run()
        source = (
            'Current Shop loadout'
            if run is not None
            else 'Permanent Shop unlock'
        )
        indexed = {}
        for reward in rewards:
            for key in self.unlock_dashboard_reward_keys(reward):
                entry = indexed.setdefault(key, {
                    'assigned': [],
                    'earned': [],
                    'earned_unlocks': [],
                    'available': [],
                    'available_unlocks': [],
                    'available_codes': [],
                })
                item = (source, reward)
                entry['assigned'].append(item)
                entry['earned'].append(item)
                if reward.get('kind') != 'buff':
                    entry['earned_unlocks'].append(item)
        return indexed

    def refresh_unlocks_view(self):
        if not self._shop_mode_context_selected():
            return super().refresh_unlocks_view()
        if not getattr(self, '_unlocks_view_dirty', False):
            return
        self._unlocks_view_dirty = False
        run = self._shop_context_run()
        rewards = self._shop_ui_rewards() or ()
        tech_ids = tuple(active_shop_tech_ids(run)) if run is not None else ()
        lines = []
        if run is None:
            lines.extend((
                'Shop Mode Permanent Unlocks',
                '===========================',
            ))
            if rewards:
                lines.extend(
                    reward_display_name(reward) for reward in rewards
                )
            else:
                lines.append('No permanent Shop unlocks purchased yet.')
        else:
            lines.extend((
                'Current Shop Loadout',
                '====================',
                f'Seed: {run.seed}',
                f'Stage: {run.stage}/{run.run_length}',
                '',
                'Active Units and Defenses',
                '-------------------------',
            ))
            lines.extend(
                unit_display_label(tech_id) for tech_id in tech_ids
            )
            lines.extend(('', 'Active Unlocks and Buffs', '------------------------'))
            counts = Counter(reward_display_name(reward) for reward in rewards)
            if counts:
                for name in sorted(counts, key=str.casefold):
                    suffix = f' x{counts[name]}' if counts[name] > 1 else ''
                    lines.append(f'{name}{suffix}')
            else:
                lines.append('No purchased unlocks or buffs yet.')
        self.set_unlocks_text('\n'.join(lines), tech_ids)

    def refresh_progress_view(self):
        if not self._shop_mode_context_selected():
            return super().refresh_progress_view()
        self.precondition_picker.set_mission(None)
        run = self._shop_context_run()
        if run is None:
            self.progress_label.config(
                text='Shop Mode | No active run\nStart a run from Settings.'
            )
            self.set_rewards_text(
                'Shop mission details appear here after a run starts.'
            )
        else:
            self.progress_label.config(text=(
                f'Seed: {run.seed} | Shop Mode | {run.reward_mode}\n'
                f'Stage: {run.stage}/{run.run_length} | '
                f'Missions Won: {len(run.completed_missions)} | '
                f'Run Ore: {run.run_coins} | '
                f'Run Status: {run.status.value.title()}'
            ))
            lines = ['Current mission choices', '=======================']
            for offer in run.mission_offers:
                mission = self._shop_mission(offer.mission_code)
                mission_modifier = mission_modifier_for_run_offer(
                    run,
                    offer,
                    mission=mission,
                    challenge_slots=self._shop_challenge_slots(),
                )
                definition = self.shop_config.mission_rewards[
                    offer.economy_class
                ]
                selected = bool(
                    run.mission_committed
                    and run.selected_mission_code == offer.mission_code
                )
                normal_difficulty, eased_difficulty = (
                    self.shop_eased_difficulty_labels(
                        run, offer.mission_code
                    )
                )
                marker = ' [IN PROGRESS]' if selected else ''
                lines.extend((
                    '',
                    f'{mission.get("title") or offer.mission_code} '
                    f'({offer.mission_code}){marker}',
                    f'{normalize_faction(str(mission.get("side", ""))) or "Unknown faction"} | '
                    f'{definition.display_name} | '
                    f'Base reward +{definition.run_coins} Ore / '
                    f'+{gem_text(definition.meta_coins)} | '
                    f'Game difficulty {normal_difficulty}'
                    + (
                        f' -> {eased_difficulty}'
                        if (
                            run.assisted_mission_code == offer.mission_code
                            and not modifier_effects(run.modifiers)[
                                'force_hardest_difficulty'
                            ]
                        )
                        else ''
                    ),
                ))
                if mission_modifier is not None:
                    kind = 'Challenge' if mission_modifier.challenge else 'Boon'
                    lines.append(
                        f'{kind}: {mission_modifier.title} — '
                        f'{mission_modifier.description} '
                        f'Reward bonus: {mission_modifier.reward_text}.'
                    )
                if selected:
                    lines.extend(reward_breakdown_lines(
                        offer.economy_class,
                        victory_coin_bonus_level=(
                            self.shop_profile.upgrade_level(
                                'victory_run_coin_bonus'
                            )
                        ),
                        modifiers=run.modifiers,
                        mission_modifier=mission_modifier,
                        challenge_hunter_level=(
                            self.shop_profile.upgrade_level('challenge_hunter')
                        ),
                        enemy_buff_count=len(
                            self._shop_enemy_scaling_entries_for_offer(
                                run, offer
                            )
                        ),
                    ))
            if not run.mission_offers:
                lines.append('Run finished. See Run Summary and Run History.')
            self.set_rewards_text('\n'.join(lines))
        self.__dict__.pop('_unlock_dashboard_sources_cache', None)
        self.__dict__.pop('_canonical_earned_rewards_cache', None)
        self.unlock_dashboard_signature = None
        self._unlocks_view_dirty = True
        self._enemy_buffs_view_dirty = True
        if self.unlocks_view_visible():
            self.refresh_visible_unlock_page()
        if self.enemy_buffs_view_visible():
            self.refresh_enemy_buffs_view()

    def _shop_mission_display_run(self):
        return self.shop_run

    def _refresh_shop_missions(self):
        run = self._shop_mission_display_run()
        offers = run.mission_offers if run is not None else ()
        hidden = set(hidden_offer_codes(run)) if run is not None else set()
        reroll_capacity = self._shop_reroll_capacity()
        assist_capacity = self._shop_difficulty_assist_capacity()
        rerolls_left = max(
            0, reroll_capacity - (run.rerolls_used if run is not None else 0)
        )
        assists_left = max(
            0,
            assist_capacity
            - (run.difficulty_assists_used if run is not None else 0),
        )
        for index, card in enumerate(self.shop_mission_cards):
            if index >= len(offers):
                card['frame'].grid_remove()
                card['frame'].configure(text=f'Choice {index + 1}')
                card['code'] = ''
                card['details_canvas'].yview_moveto(0)
                card['name'].set('No mission')
                card['detail'].set('')
                card['buffs'].set('')
                card['difficulty'].set('')
                card['difficulty_label'].configure(
                    style='Shop.Difficulty.Easy.TLabel'
                )
                card['base_reward'].set('')
                card['reward'].set('')
                card['modifier_rewards'].set('')
                card['effect'].set('')
                card['effect_label'].configure(style='Shop.Help.TLabel')
                card['tooltip'].text = ''
                card['launch_button'].configure(
                    state='disabled', text='Launch This Mission'
                )
                card['reroll_button'].configure(
                    state='disabled', text='Reroll This Mission'
                )
                card['ease_button'].configure(
                    state='disabled', text='Ease Difficulty'
                )
                continue
            card['frame'].grid()
            offer = offers[index]
            mission = self._shop_mission(offer.mission_code)
            mission_modifier = mission_modifier_for_run_offer(
                run,
                offer,
                mission=mission,
                challenge_slots=self._shop_challenge_slots(),
            )
            definition = self.shop_config.mission_rewards[offer.economy_class]
            enemy_entries = self._shop_enemy_scaling_entries_for_offer(
                run, offer
            )
            enemy_buff_count = len(enemy_entries)
            reward = mission_reward(
                offer.economy_class,
                victory_coin_bonus_level=self.shop_profile.upgrade_level(
                    'victory_run_coin_bonus'
                ),
                modifiers=run.modifiers,
                run=run,
                mission_modifier=mission_modifier,
                challenge_hunter_level=self.shop_profile.upgrade_level(
                    'challenge_hunter'
                ),
                enemy_buff_count=enemy_buff_count,
            )
            modifier_reward_lines = run_modifier_reward_lines(
                offer.economy_class,
                victory_coin_bonus_level=self.shop_profile.upgrade_level(
                    'victory_run_coin_bonus'
                ),
                modifiers=run.modifiers,
                run=run,
                mission_modifier=mission_modifier,
                challenge_hunter_level=self.shop_profile.upgrade_level(
                    'challenge_hunter'
                ),
                enemy_buff_count=enemy_buff_count,
            )
            selected = bool(
                run.mission_committed
                and run.selected_mission_code == offer.mission_code
            )
            assisted = (
                run.assisted_mission_code == offer.mission_code
                and not modifier_effects(run.modifiers)['force_hardest_difficulty']
            )
            normal_difficulty, eased_difficulty = (
                self.shop_eased_difficulty_labels(run, offer.mission_code)
            )
            reward_hidden = offer.mission_code in hidden and not selected
            title = mission.get('title') or offer.mission_code
            faction = normalize_faction(str(mission.get('side', '')))
            faction = faction or 'Unknown faction'
            enemy_buff_lines = enemy_buff_breakdown_lines(enemy_entries)
            gap_category = stage_enemy_gap_category(run)
            if gap_category:
                enemy_buff_lines = (*enemy_buff_lines, (
                    'Mobile Gap Generators: disabled for this no-build mission'
                    if self._shop_mission_blocks_enemy_buffs(offer.mission_code)
                    else f'Mobile Gap Generators: enemy {gap_category}, '
                    '10-cell radius (shared friendly types protected)'
                ))
            if card['code'] != offer.mission_code:
                card['details_canvas'].yview_moveto(0)
            card['code'] = offer.mission_code
            card['preconditions'].set_mission(mission)
            precondition_count = len(card['preconditions'].options)
            preconditions_unlocked = (
                offer.mission_code in run.precondition_unlocks
            )
            precondition_cost = self._shop_precondition_unlock_cost(
                run, offer.mission_code
            )
            card['preconditions'].configure_access(
                locked=bool(precondition_count and not preconditions_unlocked),
                editable=bool(
                    preconditions_unlocked
                    and run.status is RunStatus.ACTIVE
                    and not run.mission_committed
                    and not self.shop_launch_active()
                ),
                unlock_cost=precondition_cost,
                can_unlock=bool(
                    precondition_count
                    and not preconditions_unlocked
                    and run.status is RunStatus.ACTIVE
                    and not run.mission_committed
                    and not self.shop_launch_active()
                    and run.run_coins >= precondition_cost
                ),
                unlock_command=(
                    lambda selected=index:
                    self.unlock_shop_preconditions(selected)
                ),
            )
            card['name'].set(f'{title} ({offer.mission_code})')
            card['detail'].set(
                f'Faction: {faction}\n'
                f'Mission type: {mission_build_label(mission)}\n'
                f'Mission class: {definition.display_name}\n'
                f'Run difficulty: +{modifier_difficulty(run.modifiers)}'
            )
            card['buffs'].set('\n'.join(enemy_buff_lines))
            effective_difficulty = (
                eased_difficulty if assisted else normal_difficulty
            )
            card['difficulty'].set(
                f'Game difficulty: {normal_difficulty}'
                + (
                    f' → {eased_difficulty} (Eased)'
                    if assisted else ''
                )
            )
            card['difficulty_label'].configure(
                style=f'Shop.Difficulty.{effective_difficulty}.TLabel'
            )
            card['base_reward'].set(
                '' if reward_hidden else
                f'Base +{definition.run_coins} Ore / '
                f'+{gem_text(definition.meta_coins)}'
            )
            card['reward'].set(
                'Exact reward hidden until mission launch'
                if reward_hidden else
                f'Victory total +{reward.run_coins} Ore / '
                f'+{gem_text(reward.meta_coins)}'
                + ('  •  Full reward retained' if assisted else '')
            )
            card['modifier_rewards'].set(
                'Run modifier rewards:\n' + '\n'.join(
                    modifier_reward_lines
                )
                if modifier_reward_lines and not reward_hidden else ''
            )
            card['effect'].set(
                (
                    f'{"Challenge" if mission_modifier.challenge else "Bonus"}: '
                    f'{mission_modifier.title} — {mission_modifier.description} '
                    f'Reward bonus: {mission_modifier.reward_text}.'
                    + (
                        ' Enemy buff disabled for this no-build mission.'
                        if (
                            mission_modifier.challenge
                            and self._shop_mission_blocks_enemy_buffs(
                                offer.mission_code
                            )
                        ) else ''
                    )
                )
                if mission_modifier is not None else ''
            )
            card['effect_label'].configure(
                style=(
                    'Shop.EnemyBuff.TLabel'
                    if mission_modifier is not None and mission_modifier.challenge
                    else 'Shop.PlayerBuff.TLabel'
                    if mission_modifier is not None
                    else 'Shop.Help.TLabel'
                )
            )
            breakdown = reward_breakdown_lines(
                offer.economy_class,
                victory_coin_bonus_level=self.shop_profile.upgrade_level(
                    'victory_run_coin_bonus'
                ),
                modifiers=run.modifiers,
                run=run,
                mission_modifier=mission_modifier,
                challenge_hunter_level=self.shop_profile.upgrade_level(
                    'challenge_hunter'
                ),
                enemy_buff_count=enemy_buff_count,
            )
            mission_context = self.mission_description_tooltip(mission)
            if reward_hidden:
                card['tooltip'].text = (
                    'Blind Choice hides mission details and rewards until '
                    'mission launch.'
                )
            else:
                reward_context = '\n'.join(breakdown)
                if enemy_entries:
                    reward_context += '\n\n' + '\n'.join(enemy_buff_lines)
                card['tooltip'].text = (
                    mission_context + '\n\nRewards:\n' + reward_context
                )
            card['frame'].configure(
                text=(
                    f'Choice {index + 1}'
                    + (' — In Progress' if selected else '')
                )
            )
            enabled = bool(
                run.status is RunStatus.ACTIVE
                and not run.mission_committed
                and not self.shop_launch_active()
            )
            launchable = bool(
                run.status is RunStatus.ACTIVE
                and not self.shop_launch_active()
                and (
                    not run.mission_committed
                    or run.selected_mission_code == offer.mission_code
                )
            )
            card['launch_button'].configure(
                state='normal' if launchable else 'disabled',
                text=(
                    'Relaunch This Mission'
                    if run.mission_committed and selected
                    else 'Launch This Mission'
                ),
            )
            card['reroll_button'].configure(
                state='normal' if enabled and rerolls_left else 'disabled',
                text=(
                    f'Reroll This Mission ({rerolls_left} left)'
                    if rerolls_left else 'No Rerolls Left'
                ),
            )
            base_difficulty = self.shop_mission_difficulty_value(
                run, offer.mission_code
            )
            can_assist = bool(
                enabled
                and assists_left
                and base_difficulty > 0
                and not run.assisted_mission_code
            )
            if assisted:
                assist_text = (
                    f'Eased: {normal_difficulty} -> {eased_difficulty}'
                )
            elif base_difficulty <= 0:
                assist_text = f'Already {normal_difficulty} (Lowest)'
            elif run.assisted_mission_code:
                assist_text = f'Assist Used for Stage {run.stage}'
            elif assists_left:
                assist_text = f'Ease Difficulty ({assists_left} left)'
            else:
                assist_text = 'No Assists Left'
            card['ease_button'].configure(
                state='normal' if can_assist else 'disabled',
                text=assist_text,
            )
        can_give_up = bool(
            run is not None
            and run.status is RunStatus.ACTIVE
            and not self.shop_launch_active()
        )
        self.shop_give_up_button.configure(
            state='normal' if can_give_up else 'disabled'
        )

    def _entry_ore_price(self, entry, *, current_stacks=0):
        run = self.shop_run
        if run is None:
            return None
        coupon_definition = self.shop_config.permanent_upgrades['coupon_book']
        coupon_discount = (
            self.shop_profile.upgrade_level('coupon_book')
            * int(coupon_definition.effects['ore_per_level'])
            if run.coupon_used_stage != run.stage else 0
        )
        return run_reward_price(
            entry,
            current_stacks=current_stacks,
            shop_discount_level=self.shop_profile.upgrade_level('shop_discount'),
            modifiers=run.modifiers,
            run=run,
            specialization_level=self.shop_profile.upgrade_level(
                'discount_specialization'
            ),
            coupon_discount_ore=coupon_discount,
        )

    def _free_buff_token_available(self, entry):
        run = self.shop_run
        if run is None or entry.reward_type not in {
            ShopRewardType.UNIT_BUFF, ShopRewardType.POWER_BUFF
        }:
            return False
        definition = self.shop_config.permanent_upgrades['free_buff_token']
        capacity = (
            self.shop_profile.upgrade_level('free_buff_token')
            * int(definition.effects['tokens_per_level'])
        )
        return run.free_buff_tokens_used_stage < capacity

    def _entry_price(self, entry, *, current_stacks=0):
        price = self._entry_ore_price(entry, current_stacks=current_stacks)
        return 0 if self._free_buff_token_available(entry) else price

    def _entry_price_text(self, entry, price, stacks):
        if price is None:
            return '—'
        if self._free_buff_token_available(entry):
            ore_price = self._entry_ore_price(entry, current_stacks=stacks)
            return f'FREE TOKEN ({ore_price} Ore)'
        return f'{price} Ore'

    def _selected_shop_catalogue_entries(self, category=None):
        return {
            'Offers': (*self._shop_unit_entries, *self._shop_power_entries),
            'Units': self._shop_unit_entries,
            'Unit Buffs': self._shop_buff_entries,
            'Powers': self._shop_power_entries,
            'Power Buffs': self._shop_power_buff_entries,
        }.get(category or self.shop_category_var.get(), ())

    def _sync_shop_buff_target_selector(
        self, category, candidates, active_tech, active_powers
    ):
        buff_category = category in {'Unit Buffs', 'Power Buffs'}
        if not buff_category:
            self.shop_buff_target_frame.grid_remove()
            self.shop_catalogue_back_button.grid_remove()
            if not self.shop_access_view_frame.winfo_manager():
                self.shop_access_view_frame.grid()
            self._shop_buff_target_ids = {}
            return ''
        self.shop_access_view_frame.grid_remove()
        self.shop_buff_target_frame.grid(
            row=1, column=0, columnspan=2, sticky='ew', pady=(0, 4)
        )
        self.shop_catalogue_back_button.grid(row=0, column=0, sticky='w', pady=(0, 4))
        is_unit = category == 'Unit Buffs'
        self.shop_buff_target_label.configure(
            text='Upgrade unit:' if is_unit else 'Upgrade power:'
        )
        owned = active_tech if is_unit else active_powers
        target_ids = sorted({
            entry.target_id for entry in candidates
            if entry.target_id in owned
        })
        labels = []
        mapping = {}
        for target_id in target_ids:
            name = unit_display_label(target_id) if is_unit else target_id
            label = f'{name} [{target_id}]'
            labels.append(label)
            mapping[label] = target_id
        self._shop_buff_target_ids = mapping
        requested = self.__dict__.pop('_shop_requested_buff_target_id', '')
        current = self.shop_buff_target_var.get()
        if requested:
            current = next(
                (label for label, value in mapping.items() if value == requested),
                '',
            )
        if not requested and current not in mapping:
            current = labels[0] if labels else ''
        self.shop_buff_target_var.set(current)
        return mapping.get(current, '')

    def _shop_catalogue_entry_state(
        self, entry, run, active_tech, active_powers, active_role_tech=None,
        *, rewards=None,
    ):
        active_role_tech = (
            active_tech if active_role_tech is None else active_role_tech
        )
        stacks = role_buff_stack_count(
            active_shop_rewards(run) if rewards is None else rewards,
            canonical_reward_for_id(entry.reward_id),
        )
        price = self._entry_price(entry, current_stacks=stacks)
        locked = (
            entry.reward_type is ShopRewardType.UNIT_BUFF
            and entry.target_id not in active_tech
        ) or (
            entry.reward_type is ShopRewardType.POWER_BUFF
            and entry.target_id not in active_powers
        )
        access_active = (
            entry.reward_type is ShopRewardType.UNIT_ACCESS
            and entry.target_id in active_role_tech
        ) or (
            entry.reward_type is ShopRewardType.POWER_ACCESS
            and entry.target_id in active_powers
        )
        if access_active:
            state = 'Active / Owned'
        elif locked:
            state = 'Requires unit or power access'
        elif entry.stack_limit is not None and stacks >= entry.stack_limit:
            state = 'MAX'
        elif run is None:
            state = 'Start a run first'
        elif run.status is not RunStatus.ACTIVE:
            state = 'Run not active'
        elif run.mission_committed:
            state = 'Locked during mission'
        elif self.shop_launch_active():
            state = 'Previous mission closing'
        elif not modifier_allows_shop_offer(
            entry, canonical_reward_for_id(entry.reward_id), run.modifiers,
        ):
            state = 'Disabled by run modifier'
        elif price is not None and run.run_coins < price:
            state = f'Need {price - run.run_coins} more Ore'
        elif stacks:
            maximum = entry.stack_limit if entry.stack_limit is not None else '∞'
            state = f'Stacks {stacks} / {maximum}'
        else:
            state = 'Available'
        return state, price, locked, stacks

    @staticmethod
    def _shop_catalogue_display_name(entry, state, stacks, *, buff_counts=None):
        if entry.reward_type not in {
            ShopRewardType.UNIT_BUFF,
            ShopRewardType.POWER_BUFF,
        }:
            return entry.reward_id
        reward = canonical_reward_for_id(entry.reward_id)
        active_stacks = (buff_counts or {}).get(reward.get('buff_type'), stacks)
        if state == 'MAX':
            effects = buff_effect_lines(
                reward,
                count=max(1, active_stacks),
                include_label=False,
                include_stack=False,
                buff_counts=buff_counts,
                show_base_values=False,
            )
        else:
            effects = buff_effect_comparison_lines(
                reward, active_stacks, buff_counts=buff_counts
            )
        effect = '; '.join(effects) or reward_display_name(
            reward
        )
        if state == 'MAX':
            return f'{effect} (MAX)'
        return effect

    def refresh_shop_catalogue(self, *_args):
        self._refresh_shop_catalogue_view()

    def _refresh_shop_catalogue_view(self, *, loadout_target=None):
        """Render either purchase tree without changing the other view's filters."""
        if not hasattr(self, 'shop_catalogue_tree'):
            return
        is_loadout = loadout_target is not None
        if not is_loadout:
            self.cancel_shop_search_refresh('catalogue')
        section = 'loadout' if is_loadout else 'catalogue'
        self._shop_dirty_panels.discard(section)
        tree = self.shop_loadout_upgrade_tree if is_loadout else self.shop_catalogue_tree
        previous_rows = (
            self._shop_loadout_upgrade_rows if is_loadout else self._shop_catalogue_rows
        )
        previous_selection = tree.selection()
        selected_reward_id = self.__dict__.pop(
            '_shop_loadout_upgrade_focus_reward_id' if is_loadout
            else '_shop_focus_reward_id', ''
        ) or (
            previous_rows.get(previous_selection[0], '')
            if previous_selection else ''
        )
        tree.delete(*tree.get_children())
        rows, buyable_rows, upgrade_targets, details = {}, {}, {}, {}
        help_var = (
            self.shop_loadout_upgrade_help_var if is_loadout else self.shop_catalogue_help_var
        )
        term = '' if is_loadout else self.shop_search_var.get().strip().casefold()
        run = self.shop_run
        modifier_values = modifier_effects(run.modifiers) if run else None
        rotation_note = ''
        if run is not None and modifier_values['rotate_shop_faction']:
            current_faction = modifier_shop_faction(
                run.modifiers,
                run.stage,
                run_key=f'{run.seed}:{run.run_id}',
            )
            rotation_note = f'Faction: {current_faction}. '
        rewards = active_shop_rewards(run)
        display_rewards = expand_equivalent_role_buffs(rewards, enabled=True)
        buff_counts_by_target = {}
        active_tech = set(active_shop_role_tech_ids(run))
        active_role_tech = active_tech
        active_powers = set(active_shop_power_ids(run))
        visible = []
        category = (
            'Power Buffs' if loadout_target[1] else 'Unit Buffs'
        ) if is_loadout else self.shop_category_var.get()
        access_category = category in {'Offers', 'Units', 'Powers'}
        buff_category = category in {'Unit Buffs', 'Power Buffs'}
        owned_view = bool(
            access_category and self.shop_access_view_var.get() == 'Owned'
        )
        if not is_loadout:
            tree.column(
                'upgrades',
                width=130 if access_category else 0,
                minwidth=75 if access_category else 0,
                stretch=access_category,
            )
            tree.heading('upgrades', text='Upgrades' if access_category else '')
        tree.heading('name', text='Effect' if buff_category else 'Reward')
        entries = self._selected_shop_catalogue_entries(category)
        if is_loadout:
            entries = tuple(
                entry for entry in entries if entry.target_id == loadout_target[0]
            )
        candidates = tuple(
            entry for entry in entries
            if owned_view or self._shop_entry_available(
                entry, run, stock=bool(run and access_category)
            )
        )
        if run is not None and access_category and not owned_view:
            candidates = tuple(
                entry for entry in candidates
                if modifier_allows_shop_offer(
                    entry,
                    canonical_reward_for_id(entry.reward_id),
                    run.modifiers,
                )
            )
        if is_loadout:
            owned = active_powers if loadout_target[1] else active_tech
            selected_target = (
                loadout_target[0]
                if loadout_target[0] in owned
                and any(entry.target_id == loadout_target[0] for entry in candidates)
                else ''
            )
            target_label = (
                f'{selected_target if loadout_target[1] else unit_display_label(selected_target)} '
                f'[{selected_target}]'
            ) if selected_target else ''
            self.shop_loadout_upgrade_target_var.set(target_label)
        else:
            selected_target = self._sync_shop_buff_target_selector(
                category, candidates, active_tech, active_powers
            )
            target_label = self.shop_buff_target_var.get()
        access_candidates = candidates
        stock_definition = self.shop_config.permanent_upgrades[
            'extra_shop_stock'
        ]
        unit_offer_count = (
            self.shop_config.unit_inventory_size
            + self.shop_profile.upgrade_level('extra_shop_stock')
            * int(stock_definition.effects['units_per_level'])
            + (modifier_values['unit_inventory_flat'] if modifier_values else 0)
        )
        base_power_offer_count = self.shop_config.power_inventory_size
        if (
            run is not None
            and modifier_values['cross_faction_power_offers']
        ):
            stock_faction = modifier_shop_faction(
                run.modifiers,
                run.stage,
                self.shop_run_faction_filter(run),
                run_key=f'{run.seed}:{run.run_id}',
            )
            base_power_offer_count = min(
                base_power_offer_count,
                sum(
                    shop_entry_available(
                        entry,
                        campaign_filter=stock_faction,
                        reward_mode=run.reward_mode,
                        strict_faction=True,
                    )
                    for entry in self._shop_power_entries
                ),
            )
        power_offer_count = (
            base_power_offer_count
            + (modifier_values['power_inventory_flat'] if modifier_values else 0)
        )
        if owned_view:
            candidates = tuple(
                entry for entry in candidates
                if (
                    entry.reward_type is ShopRewardType.UNIT_ACCESS
                    and entry.target_id in active_tech
                ) or (
                    entry.reward_type is ShopRewardType.POWER_ACCESS
                    and entry.target_id in active_powers
                )
            )
        elif category == 'Offers':
            unit_candidates = tuple(
                entry for entry in candidates
                if entry.reward_type is ShopRewardType.UNIT_ACCESS
            )
            power_candidates = tuple(
                entry for entry in candidates
                if entry.reward_type is ShopRewardType.POWER_ACCESS
            )
            candidates = (
                (*rotating_unit_inventory(
                    unit_candidates,
                    run_seed=run.seed,
                    stage=run.stage,
                    offer_count=(
                        unit_offer_count
                    ),
                    excluded_target_ids=active_role_tech,
                ), *rotating_power_inventory(
                    power_candidates,
                    run_seed=run.seed,
                    stage=run.stage,
                    offer_count=(
                        power_offer_count
                    ),
                    excluded_target_ids=active_powers,
                ))
                if run is not None else ()
            )
        elif category == 'Units':
            candidates = (
                rotating_unit_inventory(
                    candidates,
                    run_seed=run.seed,
                    stage=run.stage,
                    offer_count=(
                        unit_offer_count
                    ),
                    excluded_target_ids=active_role_tech,
                )
                if run is not None else ()
            )
        elif category == 'Powers':
            candidates = (
                rotating_power_inventory(
                    candidates,
                    run_seed=run.seed,
                    stage=run.stage,
                    offer_count=(
                        power_offer_count
                    ),
                    excluded_target_ids=active_powers,
                )
                if run is not None else ()
            )
        elif buff_category:
            candidates = tuple(
                entry for entry in candidates
                if entry.target_id == selected_target
            )
        if run is not None and access_category and not owned_view:
            locked_entry = self._shop_entry_by_reward_id.get(
                run.stock_lock_reward_id or ''
            )
            if (
                locked_entry is not None
                and run.stock_lock_stage is not None
                and run.stage <= run.stock_lock_stage + 1
                and self._shop_entry_available(locked_entry, run, stock=True)
                and modifier_allows_shop_offer(
                    locked_entry,
                    canonical_reward_for_id(locked_entry.reward_id),
                    run.modifiers,
                )
                and locked_entry.target_id not in active_role_tech
                and locked_entry.target_id not in active_powers
            ):
                candidates = preserve_locked_offer(candidates, locked_entry)
            protected = (
                (locked_entry.reward_id,)
                if locked_entry is not None else ()
            )
            premium = self.shop_config.permanent_upgrades['premium_supplier']
            if self.shop_profile.upgrade_level('premium_supplier'):
                eligible = tuple(
                    entry for entry in access_candidates
                    if entry.target_id not in active_role_tech
                    and entry.target_id not in active_powers
                )
                candidates = guarantee_premium_offer(
                    candidates,
                    eligible,
                    run_seed=run.seed,
                    stage=run.stage,
                    minimum_stage=int(premium.effects['minimum_stage']),
                    protected_reward_ids=protected,
                )
        for entry in candidates:
            if term and term not in (
                entry.reward_id + ' ' + entry.target_id
            ).casefold():
                continue
            detail = self._shop_catalogue_entry_state(
                entry, run, active_tech, active_powers, active_role_tech,
                rewards=rewards,
            )
            if buff_category and detail[2]:
                continue
            visible.append((entry, detail))
        tier_order = {'tier_1': 1, 'tier_2': 2, 'tier_3': 3, None: 0}
        sort_mode = self.shop_sort_var.get()
        key = {
            'Tier': lambda item: (
                tier_order.get(item[0].tier, 99), item[0].reward_id.casefold()
            ),
            'Price': lambda item: (
                item[1][1] if item[1][1] is not None else 10**9,
                item[0].reward_id.casefold(),
            ),
            'Status': lambda item: (
                item[1][0].casefold(), item[0].reward_id.casefold()
            ),
        }.get(
            sort_mode,
            lambda item: item[0].reward_id.casefold(),
        )
        visible.sort(key=key)
        if category == 'Unit Buffs' and modifier_values and modifier_values['random_training_price']:
            help_var.set(
                'Field Training.. for Dummies disables manual unit upgrades. '
                'Use Random Unit Upgrade above to train a random unlocked unit.'
            )
        elif access_category and not owned_view and modifier_values and modifier_values['vibe_unlocking']:
            help_var.set(
                'Vibe-Unlocking disables manual access purchases. '
                'Each victory grants one random new unit or power for free.'
            )
        elif category == 'Powers' and not owned_view and modifier_values and modifier_values['unknown_mutation']:
            help_var.set(
                'Unknown Mutation grants one random power for this stage only. '
                'Check Current Loadout for the active power; manual power unlocks are disabled.'
            )
        elif category == 'Unit Buffs':
            help_var.set(
                f'Buffing {target_label}. '
                'Buy one stack or use Buy Max to spend available Ore up to its listed limit.'
                if visible else
                'Select an owned unit above. No unavailable-unit buffs are shown.'
            )
        elif category == 'Power Buffs':
            help_var.set(
                f'Buffing {target_label}. '
                'Buy one stack or use Buy Max to spend available Ore up to its listed limit.'
                if visible else
                'Select an owned power above. No unavailable-power buffs are shown.'
            )
        elif owned_view:
            unit_count = sum(
                entry.reward_type is ShopRewardType.UNIT_ACCESS
                for entry in candidates
            )
            help_var.set(
                f'{len(candidates)} active purchases and starting unlocks '
                f'({unit_count} units/buildings, '
                f'{len(candidates) - unit_count} powers). Use Open Upgrades '
                'to buy more buff stacks.'
            )
        elif category == 'Offers':
            power_count = sum(
                entry.reward_type is ShopRewardType.POWER_ACCESS
                for entry in candidates
            )
            help_var.set(
                f'{len(candidates)} current offers, including {power_count} '
                f'powers, for stage '
                f'{run.stage if run is not None else "—"}. '
                f'{rotation_note}'
                'Stock changes after each mission victory. Buy an item, then '
                'use its Open Upgrades button.'
            )
        elif category == 'Units':
            help_var.set(
                f'{len(candidates)} units stocked for stage '
                f'{run.stage if run is not None else "—"}. '
                f'{rotation_note}'
                'Stock changes after each mission victory. Buy a unit, then '
                'use its Open Upgrades button.'
            )
        elif category == 'Powers':
            help_var.set(
                f'{len(candidates)} random superweapons and aid powers stocked '
                f'for stage {run.stage if run is not None else "—"}. '
                f'{rotation_note}'
                'Stock changes after each mission victory.'
            )
        else:
            help_var.set(
                'Green rows can be bought now. Grey rows are unavailable; '
                'blue rows are already active.'
            )
        power_reason = self._shop_power_unavailable_reason(None)
        if power_reason and category in {'Offers', 'Powers', 'Power Buffs'}:
            help_var.set(help_var.get() + ' ' + power_reason)
        cameo_images = self._prepare_shop_unit_cameos(
            entry.reward_id for entry, _detail in visible
        )
        restore_iid = ''
        for index, (entry, detail) in enumerate(visible):
            state, price, locked, stacks = detail
            if entry.target_id not in buff_counts_by_target:
                buff_counts_by_target[entry.target_id] = unit_buff_counts(
                    display_rewards, entry.target_id
                )
            counts = buff_counts_by_target[entry.target_id]
            iid = f'shop-{index}'
            buyable = state == 'Available' or state.startswith('Stacks ')
            row_tag = (
                'owned' if state == 'Active / Owned'
                else 'maxed' if state == 'MAX'
                else 'stacked' if state.startswith('Stacks ')
                else 'available' if buyable
                else 'unavailable'
            )
            matching_buffs = (
                self._shop_buff_entries
                if entry.reward_type is ShopRewardType.UNIT_ACCESS
                else self._shop_power_buff_entries
                if entry.reward_type is ShopRewardType.POWER_ACCESS
                else ()
            )
            has_upgrades = any(
                buff.target_id == entry.target_id for buff in matching_buffs
            )
            owns_access = (
                entry.reward_type is ShopRewardType.UNIT_ACCESS
                and entry.target_id in active_tech
            ) or (
                entry.reward_type is ShopRewardType.POWER_ACCESS
                and entry.target_id in active_powers
            )
            upgrade_available = has_upgrades and owns_access
            upgrade_action = (
                ''
                if upgrade_available
                else 'Buy Unit First'
                if has_upgrades and entry.reward_type is ShopRewardType.UNIT_ACCESS
                else 'Buy Power First'
                if has_upgrades and entry.reward_type is ShopRewardType.POWER_ACCESS
                else '—'
            )
            insert_options = {
                'iid': iid,
                'tags': (row_tag,),
                'values': (
                self._shop_catalogue_display_name(
                    entry, state, stacks,
                    buff_counts=counts,
                ),
                (
                    'Power'
                    if entry.reward_type is ShopRewardType.POWER_ACCESS
                    else (entry.tier or '').replace('_', ' ').title()
                ),
                (
                    state + ' • Locked'
                    if run is not None
                    and entry.reward_id == run.stock_lock_reward_id
                    else state
                ),
                self._entry_price_text(entry, price, stacks),
                upgrade_action,
                ),
            }
            cameo = cameo_images.get(entry.reward_id)
            if cameo is not None:
                insert_options['image'] = cameo
            if is_loadout:
                insert_options['values'] = insert_options['values'][:4]
            tree.insert('', 'end', **insert_options)
            rows[iid] = entry.reward_id
            buyable_rows[iid] = buyable
            if upgrade_available:
                upgrade_targets[iid] = (
                    entry.target_id,
                    entry.reward_type is ShopRewardType.POWER_ACCESS,
                )
            reason = (
                'Purchase/unlock this unit first.'
                if locked and entry.reward_type is ShopRewardType.UNIT_BUFF
                else 'Purchase/unlock this power first.'
                if locked else state
            )
            details[iid] = (
                f'{entry.reward_id}\nType: '
                f'{entry.reward_type.value.replace("_", " ").title()}\n'
                f'Target: {entry.target_id or "—"}\n'
                f'Price: {self._entry_price_text(entry, price, stacks)}\n'
                f'State: {reason}'
                + (
                    '\nEffect: '
                    + self._shop_catalogue_display_name(
                    entry, state, stacks,
                    buff_counts=counts,
                )
                    if buff_category else ''
                )
                + (f'\nCurrent stacks: {stacks}' if stacks else '')
                + (
                    '\nStock Lock: preserved through the next stage rotation.'
                    if run is not None
                    and entry.reward_id == run.stock_lock_reward_id
                    else ''
                )
                + (
                    '\n\n' + self._shop_unit_base_stats(entry.target_id)
                    if entry.reward_type in {
                        ShopRewardType.UNIT_ACCESS,
                        ShopRewardType.UNIT_BUFF,
                    }
                    else ''
                )
            )
            if entry.reward_id == selected_reward_id:
                restore_iid = iid
        if restore_iid:
            tree.selection_set(restore_iid)
            tree.see(restore_iid)
        if is_loadout:
            self._shop_loadout_upgrade_rows = rows
            self._shop_loadout_upgrade_buyable = buyable_rows
            self._shop_loadout_upgrade_details = details
            self.refresh_loadout_upgrade_purchase_button()
        else:
            self._shop_catalogue_rows = rows
            self._shop_catalogue_buyable = buyable_rows
            self._shop_catalogue_upgrade_targets = upgrade_targets
            self._shop_catalogue_details = details
            self._rebuild_shop_catalogue_upgrade_buttons()
            self.refresh_shop_purchase_buttons()

    def _refresh_shop_loadout_upgrade_view(self):
        target = self.__dict__.get('_shop_loadout_upgrade_target')
        if not target or not hasattr(self, 'shop_loadout_upgrade_tree'):
            return
        self._refresh_shop_catalogue_view(loadout_target=target)

    def _show_shop_loadout_upgrades(self, target_id, *, power=False):
        if not target_id:
            return
        self._shop_loadout_upgrade_target = (target_id, power)
        self.shop_loadout_overview_frame.grid_remove()
        self.shop_loadout_upgrades_frame.grid()
        self.shop_panels.select(self.shop_loadout_panel)
        self._refresh_shop_loadout_upgrade_view()

    def show_shop_loadout(self):
        self._shop_loadout_upgrade_target = None
        self.shop_loadout_upgrades_frame.grid_remove()
        self.shop_loadout_overview_frame.grid()
        self.shop_panels.select(self.shop_loadout_panel)
        self._shop_dirty_panels.add('loadout')
        self.refresh_visible_shop_panel()

    def refresh_loadout_upgrade_purchase_button(self, _event=None):
        selected = self.shop_loadout_upgrade_tree.selection()
        buyable = bool(
            selected
            and self._shop_loadout_upgrade_buyable.get(selected[0], False)
            and not self.shop_launch_active()
        )
        self.shop_loadout_upgrade_purchase_button.configure(
            state='normal' if buyable else 'disabled'
        )
        self.shop_loadout_upgrade_max_button.configure(
            state='normal' if buyable else 'disabled'
        )

    def buy_selected_loadout_upgrade(self, _event=None, *, buy_max=False):
        selected = self.shop_loadout_upgrade_tree.selection()
        reward_id = (
            self._shop_loadout_upgrade_rows.get(selected[0], '')
            if selected else ''
        )
        if reward_id:
            self._shop_loadout_upgrade_focus_reward_id = reward_id
            self._buy_shop_reward(reward_id, loadout=True, buy_max=buy_max)
        return 'break'

    def shop_loadout_upgrade_tooltip(self, row_id):
        return getattr(self, '_shop_loadout_upgrade_details', {}).get(
            row_id, ''
        )

    def click_shop_catalogue_upgrade_link(self, event):
        if self.shop_catalogue_tree.identify_column(event.x) != '#5':
            return
        iid = self.shop_catalogue_tree.identify_row(event.y)
        target = self._shop_catalogue_upgrade_targets.get(iid)
        if target:
            self.shop_catalogue_tree.selection_set(iid)
            self._show_shop_buffs_for_target(target[0], power=target[1])
            return 'break'

    def update_shop_catalogue_upgrade_cursor(self, event):
        iid = self.shop_catalogue_tree.identify_row(event.y)
        clickable = bool(
            self.shop_catalogue_tree.identify_column(event.x) == '#5'
            and iid in self._shop_catalogue_upgrade_targets
        )
        self.shop_catalogue_tree.configure(
            cursor='hand2' if clickable else ''
        )

    def click_loadout_upgrade_link(self, event):
        if self.shop_loadout_tree.identify_column(event.x) != '#4':
            return
        iid = self.shop_loadout_tree.identify_row(event.y)
        target = self._shop_current_loadout_targets.get(iid)
        if target:
            self.shop_loadout_tree.selection_set(iid)
            self._show_shop_buffs_for_target(target[0], power=target[1])
            return 'break'

    def update_loadout_upgrade_cursor(self, event):
        iid = self.shop_loadout_tree.identify_row(event.y)
        clickable = bool(
            self.shop_loadout_tree.identify_column(event.x) == '#4'
            and iid in self._shop_current_loadout_targets
        )
        self.shop_loadout_tree.configure(
            cursor='hand2' if clickable else ''
        )

    def activate_selected_shop_reward(self, _event=None):
        selected = self.shop_catalogue_tree.selection()
        reward_id = self._shop_catalogue_rows.get(
            selected[0], ''
        ) if selected else ''
        entry = self._shop_entry_by_reward_id.get(reward_id)
        active_tech = set(active_shop_role_tech_ids(self.shop_run))
        active_powers = set(active_shop_power_ids(self.shop_run))
        if (
            entry is not None
            and entry.reward_type in {
                ShopRewardType.UNIT_ACCESS,
                ShopRewardType.POWER_ACCESS,
            }
            and (
                entry.reward_type is ShopRewardType.UNIT_ACCESS
                and entry.target_id in active_tech
                or entry.reward_type is ShopRewardType.POWER_ACCESS
                and entry.target_id in active_powers
            )
        ):
            self.view_selected_shop_buffs()
        else:
            self.buy_selected_shop_reward()
        return 'break'

    def _show_shop_buffs_for_target(self, target_id, *, power=False):
        if not target_id:
            return
        if self.shop_panels.select() == str(self.shop_loadout_panel):
            self._show_shop_loadout_upgrades(target_id, power=power)
            return
        self.shop_category_var.set('Power Buffs' if power else 'Unit Buffs')
        if self.shop_search_var.get():
            self.shop_search_var.set('')
        self._shop_requested_buff_target_id = target_id
        self.refresh_shop_catalogue()
        self.shop_panels.select(self.shop_run_panel)

    def show_shop_offers(self):
        self.shop_catalogue_back_button.configure(text='Back to All Offers')
        self.shop_category_var.set('Offers')
        self.shop_search_var.set('')
        self.refresh_shop_catalogue()
        self.shop_panels.select(self.shop_run_panel)

    def show_shop_owned_access(self):
        self.shop_access_view_var.set('Owned')
        self.shop_category_var.set('Offers')
        self.shop_search_var.set('')
        self.refresh_shop_catalogue()

    def view_selected_shop_buffs(self):
        selected = self.shop_catalogue_tree.selection()
        reward_id = self._shop_catalogue_rows.get(
            selected[0], ''
        ) if selected else ''
        entry = self._shop_entry_by_reward_id.get(reward_id)
        if entry is None:
            self.browse_owned_unit_upgrades(
                power=self.shop_category_var.get() == 'Powers'
            )
            return
        if entry.reward_type is ShopRewardType.UNIT_ACCESS:
            self._show_shop_buffs_for_target(entry.target_id)
        elif entry.reward_type is ShopRewardType.POWER_ACCESS:
            self._show_shop_buffs_for_target(entry.target_id, power=True)

    def browse_owned_unit_upgrades(self, *, power=False):
        run = self.shop_run
        if run is None:
            return
        if self.shop_panels.select() != str(self.shop_loadout_panel):
            self.show_shop_owned_access()
            self.shop_panels.select(self.shop_run_panel)
            return
        owned = (
            set(active_shop_power_ids(run))
            if power else set(active_shop_role_tech_ids(run))
        )
        entries = (
            self._shop_power_buff_entries if power else self._shop_buff_entries
        )
        target_id = next((
            target for target in sorted({entry.target_id for entry in entries})
            if target in owned
        ), '')
        self._show_shop_loadout_upgrades(target_id, power=power)

    def view_selected_loadout_buffs(self, _event=None):
        selected = self.shop_loadout_tree.selection()
        target = self._shop_current_loadout_targets.get(
            selected[0]
        ) if selected else ''
        if target:
            self._show_shop_buffs_for_target(target[0], power=target[1])
        return 'break'

    def refresh_shop_purchase_buttons(self, _event=None):
        if not hasattr(self, 'shop_purchase_button'):
            return
        selected = self.shop_catalogue_tree.selection()
        buyable = bool(
            selected
            and self._shop_catalogue_buyable.get(selected[0], False)
            and not self.shop_launch_active()
        )
        self.shop_purchase_button.configure(
            state='normal' if buyable else 'disabled'
        )
        selected_reward_id = (
            self._shop_catalogue_rows.get(selected[0], '') if selected else ''
        )
        selected_entry = self._shop_entry_by_reward_id.get(selected_reward_id)
        can_buy_max = bool(
            buyable and selected_entry is not None
            and selected_entry.reward_type in {
                ShopRewardType.UNIT_BUFF, ShopRewardType.POWER_BUFF
            }
        )
        self.shop_purchase_max_button.configure(
            state='normal' if can_buy_max else 'disabled'
        )
        if hasattr(self, 'shop_stock_lock_button'):
            reward_id = self._shop_catalogue_rows.get(
                selected[0], ''
            ) if selected else ''
            entry = self._shop_entry_by_reward_id.get(reward_id)
            access_offer = bool(
                entry is not None
                and entry.reward_type in {
                    ShopRewardType.UNIT_ACCESS,
                    ShopRewardType.POWER_ACCESS,
                }
                and selected
                and self._shop_catalogue_buyable.get(selected[0], False)
            )
            has_upgrade = self.shop_profile.upgrade_level('stock_lock') > 0
            already_locked = bool(
                self.shop_run is not None
                and reward_id
                and self.shop_run.stock_lock_reward_id == reward_id
            )
            self.shop_stock_lock_button.configure(
                state=(
                    'normal'
                    if access_offer and has_upgrade and not already_locked
                    and not self.shop_launch_active()
                    else 'disabled'
                ),
                text=(
                    'Locked for Next Stage'
                    if already_locked else 'Lock Selected Offer'
                    if has_upgrade else 'Stock Lock Locked'
                ),
            )
        self.refresh_permanent_purchase_buttons()

    def lock_selected_shop_offer(self):
        selected = self.shop_catalogue_tree.selection()
        reward_id = self._shop_catalogue_rows.get(
            selected[0], ''
        ) if selected else ''
        if not reward_id:
            return
        try:
            self.shop_run = self.shop_service.lock_shop_offer(reward_id)
        except ShopTransitionError as exc:
            self._set_shop_message(exc, error=True)
        else:
            self._shop_focus_reward_id = reward_id
            self._set_shop_message(
                f'Locked {reward_id}; it remains offered next stage.'
            )
        self.refresh_shop_mode()

    def _shop_upgrade_effect_text(self, upgrade_id, definition):
        effects = definition.effects
        templates = {
            'mission_reroll': (
                f'Each level grants +{effects.get("rerolls_per_level", 0)} '
                'single-mission reroll per Shop run.'
            ),
            'mission_difficulty_assist': (
                f'Each level grants +{effects.get("assists_per_level", 0)} '
                'mission assist per Shop run. Assist lowers game difficulty one '
                'step for chosen mission without reducing its reward.'
            ),
            'victory_run_coin_bonus': (
                f'Each level grants +{effects.get("run_coins_per_level", 0)} '
                'Ore after every mission victory.'
            ),
            'starting_capital': (
                f'Each level grants +{effects.get("run_coins_per_level", 0)} '
                f'starting Ore, capped at {self.shop_config.maximum_starting_ore}.'
            ),
            'mission_starting_credits': (
                f'Each level adds '
                f'{effects.get("credits_per_level", 0):,} in-game Credits '
                'at every mission start, capped at 20,000. '
                'This is not Shop Ore.'
            ),
            'shop_discount': (
                f'Each level reduces current-run Shop prices by '
                f'{effects.get("ore_per_level", 0)} Ore, minimum price 1 Ore.'
            ),
            'extra_shop_stock': (
                f'Each level adds +{effects.get("units_per_level", 0)} unit '
                'to every stage stock rotation.'
            ),
            'expanded_loadout': (
                f'Each level adds +{effects.get("slots_per_level", 0)} '
                'permanent unit or power slots to the starting loadout.'
            ),
            'emergency_revival': (
                f'Each level grants {effects.get("revivals_per_run", 0)} '
                'automatic Emergency Revival per Shop run. A failed mission '
                'is replaced; the same stage continues.'
            ),
            'free_buff_token': (
                f'Each level grants +{effects.get("tokens_per_level", 0)} '
                'free current-run Shop buff purchase for every stage. '
                'Tokens are used first.'
            ),
            'challenge_hunter': (
                f'Each level adds +{effects.get("run_coins_per_level", 0)} '
                'Ore to challenge victories; every '
                f'{effects.get("meta_coins_every_levels", 0)} levels also adds '
                f'+{gem_text(1)}.'
            ),
            'recovery_salvage': (
                'When a mission defeat ends the run without an Emergency '
                'Revival, each level '
                f'banks up to {effects.get("ore_per_level", 0)} Ore from '
                'that run\'s unspent balance. Banked Ore is added once to the next '
                'run\'s starting Ore, then consumed. Total bank is capped at '
                f'{effects.get("maximum_saved_ore", 0)} Ore. Giving up or '
                'winning a run does not bank Ore.'
            ),
            'discount_specialization': (
                f'Each level reduces all current-run Shop unit, buff, and '
                'power prices '
                f'by {effects.get("ore_per_level", 0)} Ore, minimum price 1 Ore.'
            ),
            'permanent_challenge_slots': (
                f'Each level guarantees +{effects.get("slots_per_level", 0)} '
                'special mission choice. Stages 1-5 grant player support; '
                'stages 6+ become AI challenges with bonus rewards.'
            ),
            'coupon_book': (
                f'First paid shop purchase each stage costs '
                f'{effects.get("ore_per_level", 0)} less Ore per level.'
            ),
            'stock_lock': (
                'Preserve one selected unit, building, or power offer through '
                'the next mission-victory stock rotation.'
            ),
            'veteran_academy': (
                'Units selected in the permanent starting loadout begin '
                'missions as Veterans.'
            ),
            'gem_dividend': (
                f'Each full {effects.get("ore_per_gem", 0)} Ore pays 1 Gem '
                'per upgrade level. At level 3, each group pays 3 Gems. '
                'No cap.\n'
                'Normal run: paid once on final mission victory or a defeat '
                'that ends the run. Final victory includes its Ore reward; '
                'defeat uses Ore held when you lose.\n'
                'Endless run: paid after every mission victory and on a '
                'run-ending defeat.\n'
                'Emergency Revival and Give Up pay nothing. Dividend does '
                'not deduct Ore.'
            ),
            'premium_supplier': (
                f'From stage {effects.get("minimum_stage", 0)}, guarantee '
                'one higher-tier access offer in each stock rotation.'
            ),
            'random_tier_1_unlock': (
                'Each level grants one deterministic random Tier 1 unit '
                'unlock at run start. Permanent-loadout, mandatory starter, '
                'excluded, and received Archipelago units cannot be selected.'
            ),
            'random_tier_2_unlock': (
                'Each level grants one deterministic random Tier 2 unit '
                'unlock at run start. Permanent-loadout, excluded, and '
                'received Archipelago units cannot be selected.'
            ),
            'random_tier_3_unlock': (
                'Each level grants one deterministic random Tier 3 unit '
                'unlock at run start. Permanent-loadout, excluded, and '
                'received Archipelago units cannot be selected. Low-Tech War '
                'blocks these Tier 3 unlocks.'
            ),
            'global_production_speed': (
                'Production speed: +10% per level, up to +50%. '
                'Applies to player units and buildings in future Shop runs.'
            ),
            'global_cost_reduction': (
                'Unit and building cost: 10% less per level, up to 50% less.'
            ),
            'global_movement_speed': (
                'Movement speed: +10% per level, up to +50%. '
                'Game speed limits and rounding still apply.'
            ),
            'global_armor': (
                'Unit and building durability: +10% per level, up to +50%.'
            ),
            'global_firepower': (
                'Player weapon damage: +10% per level, up to +50%. '
                'Individual damage values are rounded.'
            ),
            'global_reload': (
                'Player weapon fire rate: +10% per level, up to +50%. '
                'Reload delay respects game limits and rounding.'
            ),
        }
        return templates.get(
            upgrade_id,
            ', '.join(
                f'{key.replace("_", " ")}: {value}'
                for key, value in effects.items()
            ),
        )

    def refresh_permanent_purchase_buttons(self, _event=None):
        if not hasattr(self, 'shop_permanent_unit_button'):
            return
        active = bool(
            self.shop_run is not None
            and self.shop_run.status is RunStatus.ACTIVE
        )
        unit_selection = self.shop_permanent_unit_tree.selection()
        unit_allowed = bool(
            not active
            and unit_selection
            and self._shop_permanent_buyable.get(unit_selection[0], False)
        )
        self.shop_permanent_unit_button.configure(
            state='normal' if unit_allowed else 'disabled'
        )
        owned_unit_selected = bool(
            unit_selection
            and (
                unit_selection[0] in self._shop_permanent_always_available_rows
                or self._shop_permanent_rows.get(unit_selection[0], '')
                in self.shop_profile.permanent_unit_unlocks
            )
        )
        self.shop_permanent_unit_buffs_button.configure(
            state='normal' if owned_unit_selected else 'disabled'
        )
        if unit_selection:
            values = self.shop_permanent_unit_tree.item(
                unit_selection[0], 'values'
            )
            if unit_selection[0] in self._shop_permanent_always_available_rows:
                self.shop_permanent_unit_info_var.set(
                    f'{values[0]} • Always unlocked. Permanent buffs are '
                    'available without spending a starting loadout slot.'
                )
                self.shop_permanent_unit_button.configure(
                    text='Always Unlocked'
                )
                return
            reward_id = self._shop_permanent_rows.get(unit_selection[0], '')
            self.shop_permanent_unit_info_var.set(
                f'{values[0]} • {values[1]} • {values[2]} • {values[3]}. '
                'Permanent access can be selected in future starting loadouts.'
            )
            self.shop_permanent_unit_button.configure(
                text=(
                    f'Buy {reward_id} — {values[3]}'
                    if unit_allowed else values[2]
                )
            )
        else:
            self.shop_permanent_unit_info_var.set(
                'Select a unit to see its permanent price and availability.'
            )
            self.shop_permanent_unit_button.configure(text='Select a Unit')
    def shop_catalogue_tooltip(self, row_id):
        return getattr(self, '_shop_catalogue_details', {}).get(row_id, '')

    def shop_loadout_tooltip(self, row_id):
        return getattr(self, '_shop_loadout_details', {}).get(row_id, '')

    def shop_permanent_tooltip(self, row_id):
        reward_id = self._shop_permanent_rows.get(row_id)
        if not reward_id:
            return ''
        entry = self._shop_entry_by_reward_id.get(reward_id)
        stats = self._shop_unit_base_stats(
            entry.target_id if entry is not None else ''
        )
        return (
            f'{reward_id}\nPermanent local entitlement. '
            'Selectable in future Shop run loadouts.'
            + (f'\n\n{stats}' if stats else '')
        )

    def shop_permanent_power_tooltip(self, row_id):
        reward_id = self._shop_permanent_power_rows.get(row_id)
        if not reward_id:
            return ''
        return (
            f'{reward_id}\nPermanent local power entitlement. '
            + (self._shop_power_unavailable_reason(None)
               or 'Selectable in future Shop run starting loadouts.')
        )

    def shop_upgrade_tooltip(self, row_id):
        upgrade_id = self._shop_upgrade_rows.get(row_id)
        definition = self.shop_config.permanent_upgrades.get(upgrade_id)
        if definition is None:
            return ''
        level = self.shop_profile.upgrade_level(upgrade_id)
        effect = self._shop_upgrade_effect_text(upgrade_id, definition)
        if upgrade_id.startswith('global_'):
            direction = '-' if upgrade_id == 'global_cost_reduction' else '+'
            current = f'{direction if level else ""}{level * 10}%'
            next_value = (
                f'{direction}{(level + 1) * 10}%'
                if level < definition.max_level else 'MAX'
            )
            effect = f'Current: {current}. Next: {next_value}. {effect}'
        return (
            f'{definition.display_name}\n'
            f'Current level: {level} / {definition.max_level}\n'
            f'{effect}'
        )

    def _refresh_shop_history(self):
        self._shop_dirty_panels.discard('history')
        tree = self.shop_history_tree
        tree.delete(*tree.get_children())
        if self.shop_run is not None:
            for stage, code in enumerate(
                self.shop_run.completed_missions, start=1
            ):
                mission = self._shop_mission(code)
                tree.insert(
                    '', 'end',
                    values=(stage, mission.get('title') or code),
                )
        self.refresh_shop_summary()

    def refresh_shop_summary(self):
        titles = {
            code: mission.get('title') or code
            for code, mission in self._mission_by_code.items()
        }
        self.shop_summary_var.set('\n'.join(run_summary_lines(
            self.shop_profile, self.shop_run, titles
        )))

    def show_shop_victory_result(self, source, code, previous_run, transition):
        offer = next(
            item for item in previous_run.mission_offers
            if item.mission_code == code
        )
        lines = reward_breakdown_lines(
            offer.economy_class,
            victory_coin_bonus_level=self.shop_profile.upgrade_level(
                'victory_run_coin_bonus'
            ),
            modifiers=previous_run.modifiers,
            run=previous_run,
            mission_modifier=mission_modifier_for_run_offer(
                previous_run,
                offer,
                mission=self._shop_mission(code),
                challenge_slots=self._shop_challenge_slots(),
            ),
            challenge_hunter_level=self.shop_profile.upgrade_level(
                'challenge_hunter'
            ),
            enemy_buff_count=len(
                self._shop_enemy_scaling_entries_for_offer(
                    previous_run, offer
                )
            ),
        )
        if transition.unlocked_reward_id:
            lines += (f'Vibe-Unlocking: {transition.unlocked_reward_id} (free)',)
        dividend = transition.reward.gem_dividend_meta_coins
        if transition.mystery_box_reward_id:
            lines += (f'Mystery Box: {transition.mystery_box_reward_id} (free)',)
        completion_bonus = transition.reward.run_completion_meta_coins
        modifier_completion_gems = (
            len(tuple(dict.fromkeys(previous_run.modifiers)))
            * self.shop_config.run_completion_modifier_meta_coins
            if completion_bonus else 0
        )
        base_completion_gems = completion_bonus - modifier_completion_gems
        self._set_shop_message(
            f'{source}: {code} victory. ' + ' | '.join(lines)
            + (
                f' | Run Victory: +{gem_text(base_completion_gems)}'
                if completion_bonus else ''
            )
            + (
                f' | Run modifier bonus: '
                f'+{gem_text(modifier_completion_gems)}'
                if modifier_completion_gems else ''
            )
            + (
                f' | Gem Dividend: +{gem_text(dividend)}'
                if dividend else ''
            )
        )
        if transition.run.status is RunStatus.COMPLETED:
            self.shop_panels.select(self.shop_summary_panel)

    def show_shop_failure_result(self, source, code, transition):
        if transition.revived:
            self._set_shop_message(
                f'{source}: {code} failed. Emergency Revival used; stage '
                f'{transition.run.stage} continues with new mission choices.'
            )
            self.shop_panels.select(0)
            return
        self._set_shop_message(
            f'{source}: {code} failed at stage '
            f'{transition.run.failed_stage}. Shop run ended.'
            + (
                f' Gem Dividend: +'
                f'{gem_text(transition.gem_dividend_meta_coins)}.'
                if transition.gem_dividend_meta_coins else ''
            )
            + (
                f' Recovery Salvage saved {transition.salvaged_run_coins} Ore '
                'for the next run.'
                if transition.salvaged_run_coins else ''
            ),
            error=True,
        )
        self.shop_panels.select(self.shop_summary_panel)
