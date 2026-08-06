<script lang="ts">
	// Everything under a project. The URL is the INPUT; the store stays the state
	// holder.
	//
	// It used to be the other way round: the store held the open project and the
	// routes were flat, so a deep link opened whichever project the store happened
	// to have resumed, and two tabs on two projects fought over one localStorage
	// pointer. Now the id is in the address, this layout syncs the store to it, and
	// the pointer demotes to a resume hint used only by `/`.
	//
	// `open()` is already fetch-before-mutate and already writes the pointer, so
	// there is no new load path here — just one place that calls it, replacing the
	// five per-page "no project → bounce home" guards.
	//
	// The sync is ONE-directional on purpose. A second effect used to follow the
	// store back into the address, for a top bar that switched project by mutating
	// the store without navigating. Both effects read `projectStore.id`, so they
	// raced: on a switch this effect saw the address still naming the OLD project
	// and re-opened it — undoing the switch — while the follower sat blocked on
	// `opening`. The switcher navigates now; one direction, no cycle to arbitrate.
	import { page } from '$app/state';
	import { fetchProjects } from '$lib/api/queries';
	import { queryKeys } from '$lib/api/queryKeys';
	import { projectStore } from '$lib/stores/project.svelte';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { useQueryClient } from '@tanstack/svelte-query';

	let { children } = $props();

	let opening = $state(false);
	let failed = $state<string | null>(null);
	// Non-reactive on purpose: writing it must never re-run the effect that owns it.
	// Cleared when the request settles — a sticky "have I ever asked for this id"
	// sentinel is what made the old code stop reacting after one open.
	let inFlight: string | null = null;

	const queryClient = useQueryClient();
	const routeProjectId = $derived(page.params.project_id ?? '');

	$effect(() => {
		const id = routeProjectId;
		if (!id || id === projectStore.id || id === inFlight) return;
		inFlight = id;
		failed = null;
		opening = true;
		// `identity` is what lets open() seed a real name for a project that has a row
		// but neither a draft nor a snapshot — without it that project is adopted as
		// "Untitled project" and the rename is SAVED. The switcher's list is already
		// cached; read it as a snapshot, not a subscription, so this effect depends on
		// the address and the store and nothing else.
		const row = queryClient
			.getQueryData<Awaited<ReturnType<typeof fetchProjects>>>(queryKeys.projects())
			?.find((p) => p.project_id === id);
		void projectStore
			.open(id, row ? { name: row.name, codename: row.codename } : undefined)
			.then((res) => {
				if (inFlight !== id) return; // superseded by a newer switch
				inFlight = null;
				opening = false;
				// A bad id in the URL is a dead end, not a blank workspace: say so and
				// offer the picker rather than rendering a project that isn't open.
				if (!res.ok) failed = res.message;
			});
	});
</script>

{#if failed}
	<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
		<p class="text-foreground text-sm font-medium">Could not open this project</p>
		<p class="text-muted-foreground max-w-md text-xs">{failed}</p>
		<a href="/" class="text-foreground text-xs font-medium underline">Choose a project</a>
	</div>
{:else if opening || (!projectStore.id && routeProjectId)}
	<LoadingState message="Opening project…" />
{:else}
	<!-- Remount on a switch: page state seeded once at init (Settings → Config's
		 editor, Settings → Region's committed region) would otherwise keep showing
		 the previous project — SvelteKit reuses components across param-only
		 navigations. -->
	{#key routeProjectId}{@render children?.()}{/key}
{/if}
