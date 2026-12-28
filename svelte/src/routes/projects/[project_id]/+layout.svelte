<script module lang="ts">
	const loadRunHost = () => import('#lib/workflow/RunHost.svelte');
</script>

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
	import { toast } from 'svelte-sonner';
	import { projectRouteOf, settingsHref } from '#lib/nav/paths.js';
	import { atMost, warmPage } from '#lib/nav/warm.js';
	import { projectsQueryOptions } from '#lib/api/queries.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { projectWorkspaceOptions } from '#lib/api/workspace.js';
	import { statusOf } from '#lib/api/submit.js';
	import { createQuery, useQueryClient } from '@tanstack/svelte-query';

	let { children } = $props();

	let opening = $state(false);
	let failed = $state<string | null>(null);
	/** The project left has settings the server did not take: `failed` says so, and it
	 *  stays open until the reader chooses. */
	let unsaved = $state(false);
	let attempts = $state(0);
	// Non-reactive on purpose: writing it must never re-run the effect that owns it.
	// Cleared when the request settles — a sticky "have I ever asked for this id"
	// sentinel is what made the old code stop reacting after one open.
	let inFlight: string | null = null;
	// The id the store has ALREADY been seen holding at this address — whether this
	// layout opened it or the selector did before navigating. Also non-reactive: it
	// exists only to tell a deliberate close apart from a cold load, which both
	// leave the store empty while the address still names a project.
	let opened: string | null = null;

	const queryClient = useQueryClient();
	const routeProjectId = $derived(page.params.project_id ?? '');

	// Observe the existing workspace read without starting another poll. Refetch
	// errors can leave data cached, so unmount the entire project on access loss.
	const access = createQuery(() => ({
		...projectWorkspaceOptions(routeProjectId),
		enabled: false
	}));
	$effect.pre(() => {
		const id = routeProjectId;
		if (!id || id !== projectStore.id || ![401, 403, 404].includes(statusOf(access.error) ?? 0))
			return;
		inFlight = null;
		opened = id;
		failed = 'This project is no longer available.';
		unsaved = false;
		projectStore.close();
		queryClient.removeQueries({ predicate: ({ queryKey }) => queryKey.includes(id) });
		queryClient.removeQueries({ queryKey: projectsQueryOptions().queryKey });
	});

	/** The open project's page comes whole, in place of one loading state after another. */
	async function settle(id: string) {
		inFlight = id;
		opening = true;
		const { section } = projectRouteOf(page.url.pathname);
		await atMost(warmPage(queryClient, id, section, Promise.resolve(projectStore.config)));
		if (inFlight !== id) return; // superseded by a newer switch
		inFlight = null;
		opening = false;
	}

	// Before the pages update: a project the root layout already read (`standBy`) opens
	// in the very frame its page appears.
	$effect.pre(() => {
		const id = routeProjectId;
		void attempts;
		if (!id) return;
		// The settings on hand are an old copy until the server's arrive.
		if (projectStore.resuming && id === projectStore.id) return;
		const stood = id !== projectStore.id && projectStore.openStanding(id);
		if (stood || id === projectStore.id) {
			if (id === inFlight) return; // `settle` is still to come
			// What was on its way before has no say any more.
			projectStore.giveUpOpening();
			inFlight = null;
			opening = false;
			failed = null;
			unsaved = false;
			if (!opened && !stood) void settle(id); // The first page after a reload.
			opened = id;
			return;
		}
		if (id === inFlight) return;
		// Emptied AFTER the store held it = someone closed this project (the top
		// bar's "Close project", or the identity switch in the root layout) and the
		// navigation away is still in flight. Re-opening here undid it: it rewrote
		// the resume pointer, so `/` resumed straight back into the project and the
		// first click looked dead. A mismatch against a DIFFERENT project is the
		// straggler case below — still re-open.
		if (!projectStore.id && opened === id) return;
		inFlight = id;
		failed = null;
		unsaved = false;
		opening = true;
		// Resolve the row BEFORE opening, and fetch the list if it isn't cached yet.
		//
		// Two things ride on this, because `open()` falls back to PUT /draft, which
		// is an upsert:
		//
		//   1. An id that no longer exists must NOT be opened. The upsert would
		//      recreate it from the blank default draft — a deleted project comes
		//      back as "Untitled project" instead of the address being a dead end.
		//      That is what a stale resume pointer does after the database is reset.
		//   2. `identity` is what lets open() seed a real name for a project that
		//      has a row but neither a draft nor a snapshot. Without it that project
		//      is adopted as "Untitled project" and the rename is SAVED.
		//
		// This used to read `getQueryData` — cache-only — so a cold load straight to
		// a project URL saw no list at all and hit BOTH failure modes. `ensureQueryData`
		// is cached-or-fetch, so the answer is always real. It resolves immediately on
		// the warm path the switcher takes.
		void (async () => {
			let row;
			try {
				row = (await queryClient.ensureQueryData(projectsQueryOptions())).find(
					(p) => p.project_id === id
				);
			} catch {
				// The list is unreachable (offline, API down). Opening blind risks the
				// upsert; refusing is recoverable, and the message says to retry.
				if (inFlight !== id) return;
				inFlight = null;
				opening = false;
				failed = 'Could not reach the server to confirm this project. Check your connection.';
				return;
			}
			if (inFlight !== id) return; // superseded by a newer switch

			if (!row) {
				inFlight = null;
				opening = false;
				failed = 'This project no longer exists. It may have been deleted.';
				// Drop the resume pointer when it is the thing that sent us here, or
				// `/` bounces straight back to this dead id on every visit.
				if (projectStore.id === id) projectStore.close();
				return;
			}

			const res = await projectStore.open(id, { name: row.name, codename: row.codename });
			if (inFlight !== id) return; // superseded by a newer switch
			if (res.ok) {
				opened = id;
				await settle(id);
				return;
			}
			inFlight = null;
			opening = false;
			// A bad id in the URL is a dead end, not a blank workspace: say so and
			// offer the picker rather than rendering a project that isn't open.
			failed = res.message;
			unsaved = res.unsaved ?? false;
		})();
	});

	/** Give up the settings the server did not take, and go on. */
	async function discard() {
		if (await projectStore.reload()) tryAgain();
		else toast.error(m.settings_outdated_load_failed());
	}

	function tryAgain() {
		failed = null;
		attempts += 1;
	}
</script>

{#if failed}
	<div class="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
		<p class="text-foreground text-sm font-medium">Could not open this project</p>
		<p class="text-muted-foreground max-w-md text-xs">{failed}</p>
		<div class="flex flex-wrap justify-center gap-4">
			{#if unsaved}
				<a
					href={settingsHref(projectStore.id, 'general')}
					class="text-foreground text-xs font-medium underline"
				>
					{m.project_unsaved_back()}
				</a>
				<button
					type="button"
					class="text-foreground text-xs font-medium underline"
					onclick={discard}
				>
					{m.project_unsaved_discard()}
				</button>
			{:else}
				<a href="/" class="text-foreground text-xs font-medium underline">Choose a project</a>
			{/if}
			<button
				type="button"
				class="text-foreground text-xs font-medium underline"
				onclick={tryAgain}
			>
				{m.try_again()}
			</button>
		</div>
	</div>
{:else if opening || projectStore.resuming || projectStore.id !== routeProjectId}
	<LoadingState message={m.project_opening()} />
{:else}
	<!-- Remount on a switch: page state seeded once at init (Settings → Config's
		 editor, Settings → Region's committed region) would otherwise keep showing
		 the previous project — SvelteKit reuses components across param-only
		 navigations. -->
	{#key routeProjectId}
		<DeferredComponent
			load={loadRunHost}
			props={{ projectId: routeProjectId }}
			failureTitle={m.run_status_failed()}
		>
			{#snippet pending()}{/snippet}
		</DeferredComponent>
		{@render children?.()}
	{/key}
{/if}
