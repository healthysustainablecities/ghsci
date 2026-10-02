<script lang="ts">
	// The shared `failed` snippet body for <svelte:boundary> wraps. In an
	// ssr=false SPA one uncaught render error otherwise blanks the whole app
	// with nothing to click; this keeps the failure local to the region that
	// threw and offers the one honest remedy (re-render). MapLibre's
	// style/tile edge cases are the motivating throwers.
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		title,
		error,
		reset
	}: {
		title: string;
		error: unknown;
		reset: () => void;
	} = $props();

	// A thrown Error, or the App.Error SvelteKit makes of it for a boundary.
	const description = $derived(
		typeof error === 'object' && error !== null && 'message' in error
			? String(error.message)
			: String(error)
	);
</script>

<div class="p-3">
	<InlineMessage
		variant="error"
		{title}
		{description}
		actionLabel={m.render_failure_retry()}
		onAction={reset}
	/>
</div>
