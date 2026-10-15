<script lang="ts">
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import Loader2Icon from '@lucide/svelte/icons/loader-2';
	import type { SVGAttributes } from 'svelte/elements';

	let {
		class: className,
		role = 'status',
		// name, color and stroke are accepted for compatibility with other icon
		// libraries' props, and forwarded only when set: the icon spreads its props
		// last, so `stroke={undefined}` replaced its `currentColor` and every
		// spinner drew nothing.
		name,
		color,
		stroke,
		'aria-label': ariaLabel = m.spinner_loading(),
		...restProps
	}: SVGAttributes<SVGSVGElement> = $props();
</script>

<Loader2Icon
	{role}
	{...name != null ? { name } : {}}
	{...color != null ? { color } : {}}
	{...stroke != null ? { stroke } : {}}
	aria-label={ariaLabel}
	class={cn('size-4 animate-spin', className)}
	{...restProps}
/>
