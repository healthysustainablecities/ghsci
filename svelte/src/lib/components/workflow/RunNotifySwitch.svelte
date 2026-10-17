<script lang="ts">
	// The run card's "Notify me when it finishes" row. Absent where the browser
	// cannot notify from the page.
	import { Bell } from '@lucide/svelte';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { runNotify } from '#lib/workflow/notify.svelte.js';

	const id = $props.id();
	const blocked = $derived(
		runNotify.supported && !runNotify.wanted && Notification.permission === 'denied'
	);
</script>

{#if runNotify.supported}
	<div class="flex flex-col gap-1 border-t pt-3">
		<div class="flex items-center gap-2.5 text-sm">
			<Bell class="text-muted-foreground size-4" aria-hidden="true" />
			<span id="{id}-label" class="flex-1">{m.run_notify()}</span>
			<Switch
				aria-labelledby="{id}-label"
				bind:checked={() => runNotify.on, (next) => void runNotify.set(next)}
			/>
		</div>
		{#if blocked}
			<p class="text-muted-foreground pl-6.5 text-xs">{m.run_notify_blocked()}</p>
		{/if}
	</div>
{/if}
