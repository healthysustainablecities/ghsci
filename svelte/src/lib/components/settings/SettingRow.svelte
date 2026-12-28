<script lang="ts">
	import type { Snippet } from 'svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Field, type FieldControl } from '#lib/components/ui/field/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// One setting on its page: a field, and under it, once it is changed, what the default
	// is, what the change means and the way back.
	let {
		id,
		label,
		hint,
		error,
		inline,
		group,
		needed = false,
		changedFrom = null,
		affects,
		onreset,
		children
	}: {
		id: string;
		label: string;
		hint?: string;
		error?: string | null;
		inline?: boolean;
		group?: boolean;
		/** No run can start without it. */
		needed?: boolean;
		/** The default in words, of a setting that is not at it; '' where words do not help. */
		changedFrom?: string | null;
		affects?: string;
		onreset?: () => void;
		children: Snippet<[FieldControl]>;
	} = $props();
</script>

<Field {id} {label} {hint} {error} {inline} {group} class="scroll-mt-20" {children}>
	{#snippet notes()}
		{#if needed && !error}
			<p class="text-attention-foreground text-xs font-medium">{m.setting_needed()}</p>
		{/if}
		{#if changedFrom !== null}
			<div class="text-muted-foreground text-xs">
				<p class="flex flex-wrap items-center gap-x-2">
					{#if changedFrom}{m.setting_default({ value: changedFrom })}{/if}
					<Button
						variant="link"
						size="xs"
						class="touch-area h-auto px-0"
						aria-label={m.setting_reset_label({ setting: label })}
						onclick={onreset}
					>
						{m.setting_reset()}
					</Button>
				</p>
				{#if affects}<p>{m.setting_not_comparable({ results: affects })}</p>{/if}
			</div>
		{/if}
	{/snippet}
</Field>
