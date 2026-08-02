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
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { projectStore } from '$lib/stores/project.svelte';
	import { LoadingState } from '$lib/components/ui/loading-state';

	let { children } = $props();

	let opening = $state(false);
	let failed = $state<string | null>(null);
	let lastRequested: string | null = null;

	const routeProjectId = $derived(page.params.project_id ?? '');

	$effect(() => {
		const id = routeProjectId;
		if (!id || id === projectStore.id || id === lastRequested) return;
		lastRequested = id;
		failed = null;
		opening = true;
		void projectStore.open(id).then((res) => {
			opening = false;
			// A bad id in the URL is a dead end, not a blank workspace: say so and
			// offer the picker rather than rendering a project that isn't open.
			if (!res.ok) failed = res.message;
		});
	});

	// The store resolved to a DIFFERENT project (the top-bar switcher changes the
	// store, not the URL) — follow it so the address never lies about what is open.
	// Guarded on `opening` and the in-flight request: while a URL-driven open()
	// is still awaiting its fetch the store legitimately holds the PREVIOUS id,
	// and following it here bounced every deep link back to the old project
	// before snapping forward — two spurious history entries and a wrong-project
	// flash per switch.
	$effect(() => {
		if (opening || lastRequested === routeProjectId) return;
		if (projectStore.id && routeProjectId && projectStore.id !== routeProjectId) {
			const rest = page.url.pathname.split('/').slice(3).join('/');
			lastRequested = projectStore.id;
			goto(`/projects/${projectStore.id}${rest ? `/${rest}` : ''}`, { replaceState: true });
		}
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
	{@render children?.()}
{/if}
