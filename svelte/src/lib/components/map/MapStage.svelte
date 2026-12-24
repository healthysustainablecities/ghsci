<script lang="ts">
	// The home of the map the project pages share (`mapStage`). While a page has it, its
	// element stands in the page's slot; between pages it waits here, unseen and at the
	// same size, so nothing is loaded or drawn again.
	import type { Map as MlMap } from 'maplibre-gl';
	import { onDestroy, onMount, tick, untrack } from 'svelte';
	import { beforeNavigate } from '$app/navigation';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import BaseMap from './BaseMap.svelte';
	import { mapStage } from './mapStage.svelte.js';

	/** From one page's framing to the next one's. */
	const GLIDE_MS = 600;
	/** A map out of sight for longer than this comes back already framed. */
	const GLIDE_WITHIN_MS = 300;

	let home = $state<HTMLElement>();
	let stage = $state<HTMLElement>();
	const tenant = $derived(mapStage.tenant);

	/** The map is made once it stands somewhere, so that it is never framed at another size. */
	let placed = $state(false);
	let gliding = $state(false);
	/** Counts the pages: each one frames the map anew. */
	let visit = $state(0);
	/** One map for each place. Another is made too when this one is no use: it failed,
	 *  or its basemap never came, without which MapLibre draws nothing at all. */
	let making = $state(0);
	/** By its number: the one that leaves is not taken for the one that comes. */
	const maps = $state<Record<number, MlMap | undefined>>({});
	/** Off while one map takes another's place: what a page put on a map can only come off
	 *  it while that map is there, so it goes first, and the map after it. */
	let bearing = $state(true);
	const map = $derived(bearing ? maps[making] : undefined);
	let place = '';
	let styled = false;
	/** Where the map last stood, and when it was taken from there. */
	let last: { rect: DOMRect; until: number } | null = null;
	const standing = () => {
		if (stage && mapStage.tenant) last = { rect: stage.getBoundingClientRect(), until: Infinity };
	};
	// Its place is read before the page changes: by the time its slot is gone it has none.
	beforeNavigate(standing);

	// Before the map's own effects, which frame it for the size it has by then.
	$effect.pre(() => {
		const next = tenant;
		if (!stage || !home) return;
		const element = stage;
		const parking = home;
		untrack(() => {
			if (!next) {
				if (last) {
					parking.style.width = `${last.rect.width}px`;
					parking.style.height = `${last.rect.height}px`;
					last.until = performance.now();
				}
				parking.append(element);
				return;
			}
			next.slot.append(element);
			visit += 1;
			const from = last;
			last = null;
			const sameMap = !!map && styled && next.props.place === place;
			if (placed && !sameMap) {
				bearing = false;
				void tick().then(() => {
					making += 1;
					bearing = true;
				});
			}
			place = next.props.place;
			gliding =
				sameMap &&
				!!from &&
				performance.now() - from.until < GLIDE_WITHIN_MS &&
				from.rect.bottom > 0 &&
				from.rect.top < innerHeight;
			if (map && from && gliding) {
				// Each street stays where it was on the screen; the glide starts from there.
				const now = element.getBoundingClientRect();
				const centre = map.unproject([
					now.x + now.width / 2 - from.rect.x,
					now.y + now.height / 2 - from.rect.y
				]);
				map.resize();
				map.jumpTo({ center: centre });
			} else map?.resize();
			placed = true;
		});
	});
	$effect(() => {
		styled = false;
		map?.once('style.load', () => (styled = true));
	});
	$effect(() => {
		const owner = tenant;
		owner?.setMap(map);
		return () => owner?.setMap(undefined);
	});
	// It can stand in a page's slot, out of reach of this component's own removal.
	// eslint-disable-next-line svelte/no-dom-manipulating
	onDestroy(() => stage?.remove());

	// What the pages put on the map, once the browser has nothing better to do: a page
	// opened for the first time then has the map in its first frame.
	onMount(() => {
		const warm = () => {
			for (const load of [
				() => import('#lib/components/project/home/ProfileMapImplementation.svelte'),
				() => import('#lib/components/results/ResultsMapImplementation.svelte')
			])
				load().catch(() => {}); // The page that needs it asks again, and says so.
		};
		// Safari has no requestIdleCallback.
		if (!('requestIdleCallback' in window)) {
			const timer = setTimeout(warm, 1000);
			return () => clearTimeout(timer);
		}
		const idle = requestIdleCallback(warm);
		return () => cancelIdleCallback(idle);
	});

	const shown = $derived.by(() => {
		if (!tenant || !bearing) return { autoFit: false, interactive: false }; // No controls, no open menu.
		const { fitKey, autoFitOptions, ...props } = tenant.props;
		return {
			...props,
			fitKey: `${visit}:${fitKey ?? ''}`,
			autoFitOptions: gliding
				? { ...autoFitOptions, animate: true, linear: true, duration: GLIDE_MS }
				: autoFitOptions
		};
	});
</script>

<!-- See-through as well as invisible: MapLibre's credits set their own visibility. -->
<div
	bind:this={home}
	class="pointer-events-none invisible fixed top-0 left-0 h-full w-full overflow-hidden opacity-0"
	aria-hidden="true"
	inert
>
	<div bind:this={stage} class="h-full w-full">
		{#if placed}
			{#each [making] as id (id)}
				<svelte:boundary onerror={(error) => console.error('The map failed:', error)}>
					<BaseMap bind:map={maps[id]} {...shown}>
						{#if bearing}{#key tenant}{@render tenant?.props.children?.()}{/key}{/if}
					</BaseMap>
					{#snippet failed(error, reset)}
						<RenderFailure title={m.boundary_map_failed()} {error} {reset} />
					{/snippet}
				</svelte:boundary>
			{/each}
		{/if}
	</div>
</div>
