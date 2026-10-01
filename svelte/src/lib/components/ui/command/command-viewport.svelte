<script lang="ts">
	import { Command as CommandPrimitive } from 'bits-ui';
	import type { Snippet } from 'svelte';

	let { children, ...restProps }: { children: Snippet; [key: string]: unknown } = $props();

	// Not decoration: bits-ui resolves BOTH `aria-controls` and `aria-activedescendant`
	// through this node — the latter by querying for the active option INSIDE it
	// (`root.viewportNode?.querySelector(...)`). With no Viewport mounted, the input
	// carries no `aria-controls` and can never announce an active option at all.
	// It must sit inside `Command.List` (its state reads the list context and throws
	// without one) and wrap the items. `role="listbox"` stays on `Command.List` one
	// level up, so what `aria-controls` names is the options container, not the
	// listbox element — bits-ui's wiring, not ours.
</script>

<CommandPrimitive.Viewport data-slot="command-viewport" {...restProps}>
	{@render children()}
</CommandPrimitive.Viewport>
