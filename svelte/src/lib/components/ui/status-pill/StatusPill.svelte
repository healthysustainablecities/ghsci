<script lang="ts" module>
	export type StatusVariant = 'idle' | 'saved' | 'pending' | 'working' | 'error';
</script>

<script lang="ts">
	import { cn } from '#lib/utils.js';
	import type { Condition } from '#lib/workflow/vocabulary.js';
	// Only the dot takes the condition colour here; the label stays muted (except
	// error). This pill sits in a settings sidebar reporting save state — colouring
	// the word too would make routine autosave shout.
	import { conditionDotClass } from './conditionClasses';

	// One status indicator (colored dot + label) used everywhere we show state —
	// the settings sync indicator, the region status — so they look identical.
	//
	// The variants name a SAVE state, which is a different axis from workflow
	// freshness; they are kept, and only the paint is shared. Two things were
	// wrong before and are fixed by the mapping: `saved` pulsed forever even
	// though it is a settled state, and `working` used the attention colour with
	// an `animate-ping`, so the settled state moved and the busy one alarmed.
	let { variant, label }: { variant: StatusVariant; label: string } = $props();

	const CONDITION: Record<StatusVariant, Condition> = {
		idle: 'none',
		saved: 'ok',
		pending: 'attention',
		working: 'busy',
		error: 'error'
	};

	const condition = $derived(CONDITION[variant]);
</script>

<div class="flex items-center gap-2 text-xs" role="status" aria-live="polite">
	<span
		class={cn(
			'h-2 w-2 shrink-0 rounded-full',
			conditionDotClass(condition),
			variant === 'working' && 'animate-pulse'
		)}
	></span>
	<span class={variant === 'error' ? 'text-destructive font-medium' : 'text-muted-foreground'}>
		{label}
	</span>
</div>
