<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import { Monitor, Moon, Sun } from '@lucide/svelte';
	import { themeStore, type ThemeMode } from '#lib/stores/theme.svelte.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import PreferenceSection from './PreferenceSection.svelte';
	import PreferenceRow from './PreferenceRow.svelte';

	// A radio group, not three toggle buttons: this is one-of-N, so screen readers
	// should announce "selected, 2 of 3" and arrow keys should move within the
	// group. `aria-pressed` buttons would announce as independent toggles, and
	// their selected state (a background tint) disappears in forced-colors mode.
	const OPTIONS = [
		{ value: 'light', label: m.theme_light(), icon: Sun },
		{ value: 'dark', label: m.theme_dark(), icon: Moon },
		{ value: 'system', label: m.theme_system(), icon: Monitor }
	] as const;
</script>

<ConfigSection title={m.appearance_title()} description={m.appearance_description()}>
	<PreferenceSection class="max-w-2xl">
		<PreferenceRow label={m.theme_title()} description={m.theme_description()}>
			<div class="flex items-center">
				<RadioGroup.Root
					value={themeStore.mode}
					onValueChange={(v) => themeStore.setMode(v as ThemeMode)}
					orientation="horizontal"
					aria-label={m.theme_title()}
					class="bg-muted/50 inline-flex gap-1 rounded-lg border p-1"
				>
					{#each OPTIONS as option (option.value)}
						{@const Icon = option.icon}
						<RadioGroup.Item value={option.value}>
							{#snippet child({ props, checked })}
								<button
									{...props}
									class={cn(
										'focus-visible:ring-ring inline-flex items-center gap-2 rounded-md px-3 py-1.5 text-sm transition-colors focus-visible:ring-2 focus-visible:outline-none',
										checked
											? 'bg-accent text-accent-foreground'
											: 'text-muted-foreground hover:text-foreground'
									)}
								>
									<Icon class="size-4" aria-hidden="true" />
									{option.label}
								</button>
							{/snippet}
						</RadioGroup.Item>
					{/each}
				</RadioGroup.Root>
			</div>
		</PreferenceRow>
	</PreferenceSection>
</ConfigSection>
