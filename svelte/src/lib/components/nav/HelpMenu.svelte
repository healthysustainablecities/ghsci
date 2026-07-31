<script lang="ts">
	// Always-reachable help entry point in the top bar. Reuses the same bits-ui
	// DropdownMenu as the project switcher.
	import { DropdownMenu } from 'bits-ui';
	import { page } from '$app/state';
	import { CircleHelp, Compass, Sparkles } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import * as m from '$lib/paraglide/messages';
	import { onboardingStore } from '$lib/stores/onboarding.svelte';
	import { startExploreTour } from '$lib/onboarding/exploreTour';

	// One tour today (Explore). Gating on the route id needs no registry (R5);
	// add a 2nd entry here when a 2nd page tour exists.
	const tourRoute = $derived(page.route.id === '/projects/[project_id]/analysis');

	function gettingStarted() {
		onboardingStore.replay(); // clears welcomeSeen + checklistDismissed → both reappear
	}

	function tourThisPage() {
		if (!startExploreTour()) {
			toast.info('Open the Explore map first, then start the tour.');
		}
	}
</script>

<DropdownMenu.Root>
	<DropdownMenu.Trigger
		aria-label={m.help_menu()}
		title={m.help_menu()}
		class="text-muted-foreground hover:bg-muted hover:text-foreground data-[state=open]:bg-muted focus-visible:ring-ring/50 inline-flex size-7 items-center justify-center rounded-md outline-none focus-visible:ring-2"
	>
		<CircleHelp class="size-4" />
	</DropdownMenu.Trigger>
	<DropdownMenu.Portal>
		<DropdownMenu.Content
			align="end"
			sideOffset={6}
			class="bg-popover text-popover-foreground z-50 min-w-[14rem] rounded-lg border p-1 shadow-md outline-none"
		>
			<DropdownMenu.Item
				onSelect={gettingStarted}
				class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
			>
				<Sparkles class="size-3.5" />
				<span>{m.help_getting_started()}</span>
			</DropdownMenu.Item>
			{#if tourRoute}
				<DropdownMenu.Item
					onSelect={tourThisPage}
					class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
				>
					<Compass class="size-3.5" />
					<span>{m.help_tour_page()}</span>
				</DropdownMenu.Item>
			{/if}
		</DropdownMenu.Content>
	</DropdownMenu.Portal>
</DropdownMenu.Root>
