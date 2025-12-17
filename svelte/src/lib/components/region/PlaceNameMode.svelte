<script lang="ts">
	import { getPlaceDetails, searchPlaces } from '$lib/services/geocoding';
	import type { components } from '$lib/types/api';
	import { Search } from 'carbon-components-svelte';
	import type { RegionData } from './RegionSelector.svelte';

	type PlaceSearchResult = components['schemas']['SearchItem'];

	let {
		value,
		onchange
	}: {
		value?: RegionData | undefined;
		onchange?: (newValue: RegionData | undefined) => void;
	} = $props();

	// Initialize searchQuery from value.place if it exists
	let searchQuery = $state(value?.type === 'place' ? value.place || '' : '');
	let placeOptions = $state<PlaceSearchResult[]>([]);
	let isLoading = $state(false);
	let error = $state<string | null>(null);

	// Track the last synced value.place to detect external changes
	let lastSyncedPlace = $state(value?.type === 'place' ? value.place : undefined);

	$effect(() => {
		const currentPlace = value?.type === 'place' ? value.place : undefined;

		// Only sync if value.place changed externally (not from our own updates)
		if (currentPlace !== lastSyncedPlace) {
			lastSyncedPlace = currentPlace;
			// Only update searchQuery if it's different (avoid unnecessary updates)
			if (currentPlace !== searchQuery) {
				searchQuery = currentPlace || '';
			}
		}
	});

	// Debounced search
	$effect(() => {
		const query = searchQuery.trim();

		// Clear options if query too short
		if (query.length < 3) {
			placeOptions = [];
			return;
		}

		const controller = new AbortController();
		const timeout = setTimeout(async () => {
			// Check if still valid (query might have changed)
			if (controller.signal.aborted || searchQuery.trim() !== query) {
				return;
			}

			isLoading = true;
			error = null;

			try {
				const { data, error: err } = await searchPlaces({
					query,
					limit: 5,
					signal: controller.signal
				});

				// Check again if still valid
				if (!controller.signal.aborted && searchQuery.trim() === query) {
					placeOptions = data?.places || [];
					error = err;
				}
			} catch (err) {
				if (!controller.signal.aborted && searchQuery.trim() === query) {
					error = err instanceof Error ? err.message : 'Search failed';
					placeOptions = [];
				}
			} finally {
				if (!controller.signal.aborted && searchQuery.trim() === query) {
					isLoading = false;
				}
			}
		}, 400);

		return () => {
			clearTimeout(timeout);
			controller.abort();
		};
	});

	// Initialize geometry on mount if missing
	$effect(() => {
		if (value?.type !== 'place' || !value.place || value.geometry) return;

		const controller = new AbortController();

		(async () => {
			const { data: places } = await searchPlaces({
				query: value.place!,
				limit: 1,
				signal: controller.signal
			});

			if (controller.signal.aborted || !places?.places?.[0]?.id) return;

			const { data: geometry } = await getPlaceDetails(places.places[0].id, controller.signal);

			if (!controller.signal.aborted && geometry && value?.type === 'place') {
				// Update value with geometry, preserving other fields
				const updatedValue = {
					...value,
					geometry
				};
				onchange?.(updatedValue);
				// Update lastSyncedPlace to prevent sync effect from interfering
				lastSyncedPlace = value.place;
			}
		})();

		return () => controller.abort();
	});

	async function handleSelect(place: PlaceSearchResult) {
		const placeName = place.display_name || '';
		searchQuery = placeName;
		placeOptions = [];
		isLoading = true;
		error = null;

		try {
			const { data: geometry } = place.id ? await getPlaceDetails(place.id) : { data: null };

			const updatedValue: RegionData = {
				type: 'place',
				place: placeName,
				crs: 'EPSG:4326',
				geometry: geometry || undefined,
				name: value?.name
			};
			onchange?.(updatedValue);
			// Update lastSyncedPlace to prevent sync effect from interfering
			lastSyncedPlace = placeName;
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to load details';
		} finally {
			isLoading = false;
		}
	}
</script>

<div class="place-search">
	<Search
		placeholder="Type at least 3 characters (e.g., Turin, Italy)"
		bind:value={searchQuery}
		disabled={isLoading}
		light={false}
	/>

	{#if error}
		<div class="error">{error}</div>
	{/if}

	{#if isLoading}
		<div class="status">Loading...</div>
	{/if}

	{#if placeOptions.length > 0 && !isLoading && searchQuery.trim() !== (value?.type === 'place' ? value.place || '' : '')}
		<ul class="results" role="listbox">
			{#each placeOptions as place (place.id)}
				<li
					role="option"
					aria-selected="false"
					tabindex="0"
					onclick={() => handleSelect(place)}
					onkeydown={(e) => {
						if (e.key === 'Enter' || e.key === ' ') {
							e.preventDefault();
							handleSelect(place);
						}
					}}
				>
					{place.display_name}
				</li>
			{/each}
		</ul>
	{/if}
</div>

<style>
	.place-search {
		position: relative;
	}

	.results {
		position: absolute;
		top: 100%;
		left: 0;
		right: 0;
		z-index: 1000;
		background: #161616; /* g100 background */
		border: 1px solid #393939; /* g100 border */
		border-top: none;
		border-radius: 0 0 4px 4px;
		box-shadow: 0 4px 8px rgba(0, 0, 0, 0.3);
		margin: 0;
		padding: 0;
		list-style: none;
		max-height: 200px;
		overflow-y: auto;
	}

	.results li {
		padding: 0.75rem 1rem;
		cursor: pointer;
		border-bottom: 1px solid #393939;
		color: #f4f4f4;
		background-color: #161616;
		transition: background-color 0.15s;
	}

	.results li:hover,
	.results li:focus {
		background-color: #262626;
		color: #f4f4f4;
		outline: none;
	}

	.results li:last-child {
		border-bottom: none;
	}

	.error {
		padding: 1rem;
		color: var(--cds-text-error);
		font-size: 1rem;
	}

	.status {
		position: absolute;
		top: 100%;
		left: 0;
		right: 0;
		z-index: 999;
		padding: 0.75rem 1rem;
		background: #161616;
		border: 1px solid #393939;
		color: var(--cds-text-secondary, #8d8d8d);
		font-size: 0.875rem;
		box-shadow: 0 2px 4px rgba(0, 0, 0, 0.2);
	}
</style>
