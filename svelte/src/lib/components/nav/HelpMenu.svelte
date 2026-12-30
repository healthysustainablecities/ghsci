<script lang="ts">
	// Always-reachable help entry point in the top bar. On a phone it is the "More" menu,
	// with Preferences over the same help items.
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		Accessibility,
		Bug,
		CircleHelp,
		Compass,
		Ellipsis,
		ExternalLink,
		SlidersHorizontal
	} from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import * as m from '#lib/paraglide/messages.js';
	import { onboardingStore } from '#lib/stores/onboarding.svelte.js';
	import { startAnalysisTour } from '#lib/onboarding/analysisTour.js';
	import { betaReportUrl, contextDetails, emailReportUrl } from '#lib/beta/report.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { cn } from '#lib/utils.js';

	let { more = false }: { more?: boolean } = $props();

	// Analysis is the only page with a tour.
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

{#snippet help()}
	{#if tourRoute}
		<DropdownMenu.Item onSelect={tourThisPage}>
			<Compass class="size-3.5" />
			<span>
				{onboardingStore.analysisTourSeen ? m.help_tour_replay() : m.help_tour_page()}
			</span>
		</DropdownMenu.Item>
	{/if}
	<DropdownMenu.Item onSelect={() => report(emailReportUrl)}>
		<Bug class="size-3.5" />
		<span>{m.help_report_problem()}</span>
	</DropdownMenu.Item>
	<DropdownMenu.Item onSelect={() => report(betaReportUrl)}>
		<ExternalLink class="size-3.5" />
		<span>{m.help_report_github()}</span>
	</DropdownMenu.Item>
	<DropdownMenu.Item onSelect={() => void goto('/accessibility')}>
		<Accessibility class="size-3.5" />
		<span>{m.a11y_title()}</span>
	</DropdownMenu.Item>
{/snippet}

<DropdownMenu.Root>
	<DropdownMenu.Trigger
		aria-label={more ? m.topbar_more() : m.help_menu()}
		title={more ? m.topbar_more() : m.help_menu()}
		class={cn(
			'text-muted-foreground sm:touch-area pointer-coarse:min-h-7 pointer-coarse:min-w-7',
			more && 'max-sm:pointer-coarse:size-11'
		)}
	>
		{#if more}<Ellipsis class="size-4" />{:else}<CircleHelp class="size-4" />{/if}
	</DropdownMenu.Trigger>
	<DropdownMenu.Content align="end">
		{#if more}
			<DropdownMenu.Item
				href="/preferences"
				aria-current={page.url.pathname.startsWith('/preferences') ? 'page' : undefined}
			>
				<SlidersHorizontal class="size-3.5" />
				<span>{m.preferences_title()}</span>
			</DropdownMenu.Item>
			<DropdownMenu.Separator />
			<DropdownMenu.Group>
				<!-- Names the items, which were behind a button of this name. -->
				<DropdownMenu.GroupHeading class="text-muted-foreground px-2 py-1.5 text-xs">
					{m.help_menu()}
				</DropdownMenu.GroupHeading>
				{@render help()}
			</DropdownMenu.Group>
		{:else}
			{@render help()}
		{/if}
	</DropdownMenu.Content>
</DropdownMenu.Root>
