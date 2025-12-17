<script lang="ts">
	import { indicatorsStore } from '$lib/stores/indicators.svelte';
	import type { components } from '$lib/types/api';
	import { Button, DataTableSkeleton, InlineNotification, Tile } from 'carbon-components-svelte';

	import IndicatorSummary from './IndicatorSummary.svelte';

	type IndicatorSchema = components['schemas']['IndicatorSchema'];

	let {
		onSelectionChange
	}: {
		onSelectionChange?: (selectedIds: string[]) => void;
	} = $props();

	let loading = $state(true);
	let error = $state<string | null>(null);
	let searchTerm = $state('');
	let categoryFilter = $state('all');

	$effect.pre(() => {
		const controller = new AbortController();

		(async () => {
			try {
				loading = true;
				error = null;
				const result = await indicatorsStore.fetchAllSchemas();

				if (controller.signal.aborted) return;

				if (result.error) {
					error = result.error;
				} else if (result.data.length > 0) {
					const storeState = indicatorsStore.state;
					const hasAnySelected = result.data.some((ind) => storeState[ind.id]?.selected === true);

					if (!hasAnySelected) {
						indicatorsStore.selectAll(result.data.map((ind) => ind.id));
						onSelectionChange?.(indicatorsStore.getSelectedIds());
					}
				}
			} catch (err) {
				if (!controller.signal.aborted) {
					error = err instanceof Error ? err.message : 'Failed to load indicators';
				}
			} finally {
				if (!controller.signal.aborted) {
					loading = false;
				}
			}
		})();

		return () => {
			controller.abort();
		};
	});

	const indicators = $derived.by(() => indicatorsStore.getAllSchemas());

	const filteredIndicators = $derived.by(() => {
		let result = indicators;

		if (searchTerm.trim()) {
			const term = searchTerm.toLowerCase().trim();
			result = result.filter(
				(indicator) =>
					indicator.name?.toLowerCase().includes(term) ||
					indicator.id.toLowerCase().includes(term) ||
					indicator.description?.toLowerCase().includes(term)
			);
		}

		if (categoryFilter !== 'all') {
			result = result.filter((indicator) => indicator.category === categoryFilter);
		}

		return result;
	});

	const categories = $derived.by(() => {
		const cats = new Set<string>();
		for (const indicator of indicators) {
			if (indicator.category) {
				cats.add(indicator.category);
			}
		}
		return Array.from(cats).sort();
	});

	const selectedIndicators = $derived.by(() => indicatorsStore.getSelectedIds());
	const allFilteredSelected = $derived.by(() => {
		if (filteredIndicators.length === 0) return false;
		return filteredIndicators.every((ind) => indicatorsStore.isSelected(ind.id));
	});

	function handleSelect(indicatorId: string, selected: boolean): void {
		indicatorsStore.setSelected(indicatorId, selected);
		onSelectionChange?.(indicatorsStore.getSelectedIds());
	}

	function selectFiltered(): void {
		indicatorsStore.selectAll(filteredIndicators.map((indicator) => indicator.id));
		onSelectionChange?.(indicatorsStore.getSelectedIds());
	}

	function deselectFiltered(): void {
		indicatorsStore.deselectAll(filteredIndicators.map((indicator) => indicator.id));
		onSelectionChange?.(indicatorsStore.getSelectedIds());
	}

	function clearFilters(): void {
		searchTerm = '';
		categoryFilter = 'all';
	}
</script>

<div class="indicator-list">
	{#if loading}
		<DataTableSkeleton
			showToolbar={false}
			zebra={true}
			headers={['Name', 'ID', 'Description', 'Version', 'Category', 'Units']}
		/>
	{:else if error}
		<InlineNotification
			title="Error loading indicators"
			subtitle={error}
			kind="error"
			lowContrast
		/>
	{:else if indicators.length === 0}
		<Tile>
			<h3>No indicators available</h3>
			<p>There are no indicators configured in the system.</p>
		</Tile>
	{:else}
		<!-- Toolbar with search and filters -->
		<div class="toolbar" role="toolbar">
			<div class="search-section">
				<label for="indicator-search" class="sr-only">Search indicators</label>
				<input
					id="indicator-search"
					type="search"
					placeholder="Search indicators..."
					bind:value={searchTerm}
					class="search-input"
					aria-label="Search indicators by name, ID, or description"
				/>
				{#if categories.length > 0}
					<label for="category-filter" class="sr-only">Filter by category</label>
					<select
						id="category-filter"
						bind:value={categoryFilter}
						class="category-select"
						aria-label="Filter indicators by category"
					>
						<option value="all">All Categories</option>
						{#each categories as category}
							<option value={category}>{category}</option>
						{/each}
					</select>
				{/if}
			</div>

			<div class="actions">
				<div class="selection-info" role="status" aria-live="polite" aria-atomic="true">
					<p>
						<strong>{selectedIndicators.length}</strong> of
						<strong>{filteredIndicators.length}</strong> selected
					</p>
				</div>
				<Button
					kind="secondary"
					size="small"
					on:click={selectFiltered}
					disabled={allFilteredSelected || filteredIndicators.length === 0}
					aria-label="Select all {filteredIndicators.length} filtered indicators"
				>
					Select All
				</Button>
				<Button
					kind="secondary"
					size="small"
					on:click={deselectFiltered}
					disabled={selectedIndicators.length === 0}
					aria-label="Deselect all filtered indicators"
				>
					Deselect All
				</Button>
			</div>
		</div>

		<!-- Indicators Grid -->
		<div class="indicators-grid" role="list">
			{#each filteredIndicators as indicator (indicator.id)}
				<IndicatorSummary
					{indicator}
					selected={indicatorsStore.isSelected(indicator.id)}
					onSelect={handleSelect}
				/>
			{/each}
		</div>

		{#if filteredIndicators.length === 0 && (searchTerm || categoryFilter !== 'all')}
			<div class="no-results">
				<p>No indicators match your search criteria.</p>
				<Button
					kind="tertiary"
					size="small"
					on:click={clearFilters}
					aria-label="Clear search and category filters"
				>
					Clear Filters
				</Button>
			</div>
		{/if}
	{/if}
</div>

<style>
	.indicator-list {
		display: flex;
		flex-direction: column;
		gap: 1rem;
		flex: 1; /* Fill available space */
		min-height: 0; /* Allow shrinking */
	}

	.toolbar {
		display: flex;
		justify-content: space-between;
		align-items: center;
		padding: 1rem;
		background: var(--cds-layer-01);
		border: 1px solid var(--cds-border-subtle-01);
		border-radius: 4px;
		gap: 1rem;
	}

	.search-section {
		display: flex;
		gap: 1rem;
		align-items: center;
		flex: 1;
	}

	.search-input {
		padding: 0.5rem;
		border: 1px solid var(--cds-border-subtle-01);
		border-radius: 4px;
		background: var(--cds-field-01);
		color: var(--cds-text-primary);
		min-width: 200px;
	}

	.category-select {
		padding: 0.5rem;
		border: 1px solid var(--cds-border-subtle-01);
		border-radius: 4px;
		background: var(--cds-field-01);
		color: var(--cds-text-primary);
	}

	.actions {
		gap: 1rem;
		display: flex;
		align-items: center;
	}

	.selection-info {
		flex: 1;
	}

	.selection-info p {
		margin: 0;
		font-size: 0.875rem;
		color: var(--cds-text-secondary);
	}

	.indicators-grid {
		display: flex;
		flex-direction: column;
		gap: 1rem;
		align-items: stretch; /* Stretch items to fill available height */
		flex: 1; /* Fill available space */
		min-height: 0; /* Allow shrinking */
	}

	.no-results {
		text-align: center;
		padding: 3rem 1rem;
		color: var(--cds-text-secondary);
	}

	.no-results p {
		margin-bottom: 1rem;
		font-size: 1.125rem;
	}

	.sr-only {
		position: absolute;
		width: 1px;
		height: 1px;
		padding: 0;
		margin: -1px;
		overflow: hidden;
		clip: rect(0, 0, 0, 0);
		white-space: nowrap;
		border-width: 0;
	}

	/* Responsive adjustments */
	@media (max-width: 1024px) {
		.indicators-grid {
			grid-template-columns: repeat(auto-fill, minmax(350px, 1fr));
		}
	}

	@media (max-width: 768px) {
		.toolbar {
			flex-direction: column;
			align-items: stretch;
			gap: 1rem;
		}

		.search-section {
			flex-direction: column;
			gap: 0.75rem;
		}

		.search-input,
		.category-select {
			min-width: unset;
			width: 100%;
		}

		.actions {
			justify-content: space-between;
		}

		.indicators-grid {
			grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
		}
	}

	@media (max-width: 480px) {
		.indicators-grid {
			grid-template-columns: 1fr;
			gap: 0.75rem;
		}
	}
</style>
