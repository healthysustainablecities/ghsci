<script lang="ts">
	// Always-reachable help entry point in the top bar.
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { Accessibility, Bug, CircleHelp, Compass, ExternalLink } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import * as m from '#lib/paraglide/messages.js';
	import { onboardingStore } from '#lib/stores/onboarding.svelte.js';
	import { startAnalysisTour } from '#lib/onboarding/analysisTour.js';
	import { betaReportUrl, contextDetails, emailReportUrl } from '#lib/beta/report.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	// One tour today (Analysis). Gating on the route id needs no registry (R5);
	// add a 2nd entry here when a 2nd page tour exists.
	const tourRoute = $derived(page.route.id === '/projects/[project_id]/analysis');

	// The running tour's teardown. Held as a value rather than imported, so this
	// menu — which sits in the top bar of every page — never statically imports
	// driver.js and undoes the tour module's lazy load.
	let stopTour: (() => void) | null = $state(null);

	// driver.js paints into document.body and binds its own window listeners, so
	// nothing about a client-side navigation removes it. Keyed on the PATHNAME,
	// not `page.route.id`: switching projects keeps the same route id while the
	// page remounts underneath, and an overlay pinned to the old project's
	// elements is exactly as wrong there as on a different route.
	$effect(() => {
		void page.url.pathname;
		return () => stopTour?.();
	});

	async function tourThisPage() {
		stopTour = await startAnalysisTour();
		if (!stopTour) toast.info(m.tour_unavailable());
	}

	// Awaits the health call before opening, so the report carries the deployed
	// revision rather than "unknown" — a report that cannot name its build is the
	// one thing an incident record exists to prevent.
	//
	// Two destinations, not one primary and one buried: the repository is private,
	// so the GitHub route is a 404 for any tester who is not a collaborator, and a
	// dead end at the moment someone finally decided to report is how you lose the
	// report and the tester.
	async function report(destination: (details: string[]) => string) {
		const details = await contextDetails(page.route.id, projectStore.id || null);
		window.open(destination(details), '_blank', 'noopener');
	}
</script>

<DropdownMenu.Root>
	<DropdownMenu.Trigger
		aria-label={m.help_menu()}
		title={m.help_menu()}
		class="text-muted-foreground hover:bg-accent hover:text-accent-foreground data-[state=open]:bg-accent focus-visible:ring-ring inline-flex size-7 items-center justify-center rounded-md outline-hidden touch-area pointer-coarse:min-h-7 pointer-coarse:min-w-7 focus-visible:ring-2"
	>
		<CircleHelp class="size-4" />
	</DropdownMenu.Trigger>
	<DropdownMenu.Content
		align="end"
		sideOffset={6}
		class="bg-popover text-popover-foreground z-50 min-w-[14rem] rounded-lg border p-1 shadow-md outline-hidden"
	>
		{#if tourRoute}
			<DropdownMenu.Item
				onSelect={tourThisPage}
				class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
			>
				<Compass class="size-3.5" />
				<span>{onboardingStore.analysisTourSeen ? m.help_tour_replay() : m.help_tour_page()}</span>
			</DropdownMenu.Item>
		{/if}
		<DropdownMenu.Item
			onSelect={() => report(emailReportUrl)}
			class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
		>
			<Bug class="size-3.5" />
			<span>{m.help_report_problem()}</span>
		</DropdownMenu.Item>
		<DropdownMenu.Item
			onSelect={() => report(betaReportUrl)}
			class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
		>
			<ExternalLink class="size-3.5" />
			<span>{m.help_report_github()}</span>
		</DropdownMenu.Item>
		<DropdownMenu.Item
			onSelect={() => void goto('/accessibility')}
			class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
		>
			<Accessibility class="size-3.5" />
			<span>{m.a11y_title()}</span>
		</DropdownMenu.Item>
	</DropdownMenu.Content>
</DropdownMenu.Root>
