<script lang="ts" module>
	export type StatusVariant = 'idle' | 'saved' | 'pending' | 'working' | 'error';
</script>

<script lang="ts">
	import { cn } from '$lib/utils';

	// One status indicator (colored dot + label) used everywhere we show state —
	// the settings sync indicator, the region status — so they look identical.
	let { variant, label }: { variant: StatusVariant; label: string } = $props();

	const dot: Record<StatusVariant, string> = {
		idle: 'bg-muted-foreground',
		saved: 'bg-emerald-500 animate-pulse',
		pending: 'bg-amber-500',
		working: 'bg-amber-500 animate-ping',
		error: 'bg-destructive'
	};
</script>

<div class="flex items-center gap-2 text-xs" role="status" aria-live="polite">
	<span class={cn('h-2 w-2 shrink-0 rounded-full', dot[variant])}></span>
	<span class={variant === 'error' ? 'text-destructive font-medium' : 'text-muted-foreground'}>
		{label}
	</span>
</div>
