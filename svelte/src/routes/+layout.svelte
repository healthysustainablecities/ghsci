<script lang="ts">
	import '../app.css';
	import type { Snippet } from 'svelte';
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import { Toaster } from '$lib/components/ui/sonner';
	import AppTopBar from '$lib/components/nav/AppTopBar.svelte';
	import WelcomeDialog from '$lib/components/onboarding/WelcomeDialog.svelte';
	import { onboardingStore } from '$lib/stores/onboarding.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { activeRun } from '$lib/stores/activeRun.svelte';
	import { queryKeys } from '$lib/api/queryKeys';

	let { children }: { children: Snippet } = $props();

	// Created in component scope (NOT a module singleton) so SSR doesn't share a
	// cache across requests. Client-side it's created once for the app shell.
	// Queries are gated to the browser in lib/api/queries.ts, so nothing fetches
	// during SSR. Cross-reload persistence is handled server-side by the file
	// cache, so the client cache stays in-memory by design.
	const queryClient = new QueryClient({
		defaultOptions: {
			queries: {
				staleTime: 30_000,
				gcTime: 5 * 60_000,
				refetchOnWindowFocus: false,
				retry: 1
			}
		}
	});

	// Cross-route run tracking lives in the app shell so it survives navigation.
	// Re-attach to any run already in flight for the open project (covers a fresh
	// page / hard refresh while a compute is running in the background).
	$effect(() => {
		void activeRun.attachForProject(projectStore.id || null);
	});

	// When a tracked run finishes, refresh the data the result affects so whatever
	// route is open updates (Results gets new values; the map/manifest re-reads).
	let handledFinish: string | null = null;
	$effect(() => {
		const finished = activeRun.lastFinished;
		if (!finished || finished.runId === handledFinish) return;
		handledFinish = finished.runId;
		const pid = finished.projectId;
		for (const key of [
			queryKeys.analysisState(pid),
			queryKeys.layers(pid),
			queryKeys.layerGeojsonForProject(pid),
			queryKeys.projectIndicators(pid),
			queryKeys.resultValuesForProject(pid),
			queryKeys.projectAssets(pid)
		]) {
			// Prefix-match (e.g. ['layer-geojson', pid] covers every grain's 3-element key)
			// so a finished apply refreshes geometry too, not just the manifest/values.
			void queryClient.invalidateQueries({ queryKey: key });
		}
	});

	// When the draft is saved (settings changed), the computed RESULTS don't change
	// — they just become stale. So refresh ONLY the shared staleness verdict
	// (analysis-state), the single oracle every result page derives its "stale"
	// presentation from. We deliberately do NOT invalidate result/layer caches
	// here: pages keep showing prior values under a "needs updating" banner until a
	// run actually recomputes them (that's what the run-finish effect above is for).
	// `lastSavedJson` advances only on a successful PUT …/draft, so this is already
	// debounced; the sentinel skips the initial/hydrate value.
	let lastSeenSaved: string | null = null;
	$effect(() => {
		const saved = projectStore.lastSavedJson;
		const pid = projectStore.id;
		if (lastSeenSaved === null) {
			lastSeenSaved = saved;
			return;
		}
		if (saved === lastSeenSaved) return;
		lastSeenSaved = saved;
		if (pid) void queryClient.invalidateQueries({ queryKey: queryKeys.analysisState(pid) });
	});

	// First-run welcome: open while the flag is unset (the dialog sets it on
	// close). Help → "Getting started" clears the flag, which reopens it here.
	let welcomeOpen = $state(false);
	$effect(() => {
		if (!onboardingStore.welcomeSeen) welcomeOpen = true;
	});
</script>

<QueryClientProvider client={queryClient}>
	<!-- App shell: a fixed top bar over a single scroll/fill region. The content
		 wrapper is `flex-1 min-h-0 overflow-auto` so full-viewport map pages (root
		 `h-full`) fill exactly with no page scroll, while tall pages scroll inside
		 it — the bar stays pinned either way (the `min-h-0` is load-bearing). -->
	<div class="bg-background fixed inset-0 flex flex-col overflow-hidden">
		<AppTopBar />
		<div class="min-h-0 flex-1 overflow-auto overscroll-contain">
			{@render children()}
		</div>
	</div>
	<WelcomeDialog bind:open={welcomeOpen} />
	<Toaster position="bottom-right" closeButton />
</QueryClientProvider>
