<script lang="ts">
	// The app's one turning ring, in the current text colour. Bare, it is for a button or
	// a field that already says what is happening; everywhere else use `LoadingState`.
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import type { SVGAttributes } from 'svelte/elements';

	let {
		class: className,
		role = 'status',
		'aria-label': ariaLabel = m.spinner_loading(),
		...restProps
	}: SVGAttributes<SVGSVGElement> = $props();
</script>

<svg
	viewBox="0 0 24 24"
	fill="none"
	stroke="currentColor"
	stroke-width="3.2"
	stroke-linecap="round"
	{role}
	aria-label={ariaLabel}
	class={cn('size-4 animate-spin', className)}
	{...restProps}
>
	<circle cx="12" cy="12" r="9.5" opacity="0.22" />
	<path d="M12 2.5a9.5 9.5 0 0 1 9.5 9.5" />
</svg>
