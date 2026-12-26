<script lang="ts">
	// A state's icon: a shape of its own for each one, not only a colour.
	import { Circle, CircleCheck, CircleX, Clock, CloudOff, TriangleAlert } from '@lucide/svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import type { RunStatus } from '#lib/workflow/runStatus.js';
	import type { Condition } from '#lib/workflow/vocabulary.js';

	let { condition, icon = null }: { condition: Condition; icon?: RunStatus['icon'] } = $props();

	const RESTING = {
		ok: CircleCheck,
		error: CircleX,
		attention: TriangleAlert,
		busy: Circle,
		none: Circle
	} as const;
	const Icon = $derived(
		icon === 'clock' ? Clock : icon === 'offline' ? CloudOff : RESTING[condition]
	);
	const tone = $derived(conditionTextClass(condition));
</script>

{#if icon === 'spinner' || (condition === 'busy' && !icon)}
	<Spinner class="size-4 shrink-0 {tone}" aria-hidden="true" />
{:else}
	<Icon class="size-4 shrink-0 {tone}" aria-hidden="true" />
{/if}
