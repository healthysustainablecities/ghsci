<script lang="ts">
	import type { HTMLAttributes } from 'svelte/elements';
	import { cn } from '#lib/utils.js';
	import type { Condition } from '#lib/workflow/vocabulary.js';
	import { conditionDotClass } from './conditionClasses';

	// The mark of a state. Decorative beside words that say it; alone, pass a `label`.
	let {
		condition,
		label,
		class: className,
		...rest
	}: HTMLAttributes<HTMLSpanElement> & { condition: Condition; label?: string } = $props();
</script>

<span
	data-slot="status-dot"
	role={label ? 'img' : undefined}
	aria-label={label}
	aria-hidden={label ? undefined : 'true'}
	class={cn('inline-block size-2 shrink-0 rounded-full', conditionDotClass(condition), className)}
	{...rest}
></span>
