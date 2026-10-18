<script lang="ts">
	// The run card in a bottom sheet, for a phone. Loaded on the first tap, so the
	// dialog and the card stay out of the page's first download.
	import * as Sheet from '#lib/components/ui/sheet/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import RunCard from './RunCard.svelte';
	import type { RunView } from './runView';

	let {
		view,
		heading,
		cancelLabel,
		cancelDisabled = false,
		onCancel,
		action,
		onClose
	}: {
		view: RunView;
		heading: string;
		cancelLabel?: string;
		cancelDisabled?: boolean;
		onCancel?: () => void;
		action?: { label: string; run: () => void };
		onClose: () => void;
	} = $props();
</script>

<Sheet.Root open onOpenChange={(open) => !open && onClose()}>
	<Sheet.Content>
		<Sheet.Title class="sr-only">{m.run_card_title()}</Sheet.Title>
		<RunCard {view} {cancelLabel} {cancelDisabled} {onCancel} {action}>
			{#snippet title()}{heading}{/snippet}
		</RunCard>
	</Sheet.Content>
</Sheet.Root>
