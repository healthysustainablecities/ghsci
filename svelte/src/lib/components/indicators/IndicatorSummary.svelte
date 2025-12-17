<script lang="ts">
	import { indicatorsStore } from '$lib/stores/indicators.svelte';
	import type { components } from '$lib/types/api';
	import { Button, Checkbox, Modal, Tag } from 'carbon-components-svelte';
	import { Information, Settings } from 'carbon-icons-svelte';

	import ParameterForm from './ParameterForm.svelte';

	type IndicatorSchema = components['schemas']['IndicatorSchema'];
	type ParameterSchema = components['schemas']['ParameterSchema'];

	// Props
	let {
		indicator,
		onSelect,
		selected = false
	}: {
		indicator: IndicatorSchema;
		onSelect?: (indicatorId: string, selected: boolean) => void;
		selected?: boolean;
	} = $props();

	// Internal state
	let showInfoModal = $state(false);
	let showSettingsModal = $state(false);
	let loadingSchema = $state(false);
	let schemaError = $state<string | null>(null);

	// Store state - direct access using Svelte 5 pattern
	const storeState = $derived(indicatorsStore.state);

	// Get registry from store (contains both schema and params)
	const registry = $derived(() => storeState[indicator.id]);

	// Get schema from store or indicator - this is our single source of truth
	const currentSchema = $derived(() => {
		const reg = registry();
		return reg?.schema || indicator;
	});

	// Get params from store
	const storedParams = $derived(() => registry()?.params || {});

	// Check if indicator has parameters - based on current schema (consistent!)
	const hasParameters = $derived(() => {
		const schema = currentSchema();
		return schema.parameters && Object.keys(schema.parameters).length > 0;
	});

	// Get parameter values with defaults applied - schema-driven approach
	const parameterValues = $derived(() => {
		const schema = currentSchema();
		if (!schema.parameters) {
			return {};
		}

		const params = storedParams();
		const result: Record<string, unknown> = {};

		// Iterate over schema parameters (source of truth)
		for (const [key, paramSchema] of Object.entries(schema.parameters)) {
			// Use stored param if it exists, otherwise fall back to schema default
			result[key] = params[key] ?? paramSchema.default ?? null;
		}

		return result;
	});

	// Handle info click - open info modal
	async function handleInfoClick() {
		// Fetch full schema if we need input_layers for the info modal
		const schema = currentSchema();
		if (!schema.input_layers) {
			loadingSchema = true;
			schemaError = null;
			try {
				await indicatorsStore.fetchSchema(indicator.id);
			} catch (err) {
				schemaError = err instanceof Error ? err.message : 'Failed to fetch indicator schema';
			} finally {
				loadingSchema = false;
			}
		}
		showInfoModal = true;
	}

	// Handle settings click - fetch full schema and open settings modal
	async function handleSettingsClick() {
		loadingSchema = true;
		schemaError = null;

		try {
			// Fetch schema if not cached
			await indicatorsStore.fetchSchema(indicator.id);
			showSettingsModal = true;
		} catch (err) {
			schemaError = err instanceof Error ? err.message : 'Failed to fetch indicator schema';
		} finally {
			loadingSchema = false;
		}
	}

	// Handle parameters change from ParameterForm - update store immediately
	function handleParametersChange(_indicatorId: string, param: Record<string, unknown>) {
		indicatorsStore.setParams(indicator.id, param);
	}

	// Close modals
	function closeInfoModal() {
		showInfoModal = false;
	}

	function closeSettingsModal() {
		// Store is already updated via handleParametersChange when form values change
		showSettingsModal = false;
	}

	// Handle selection checkbox change
	function handleSelectChange(e: Event) {
		const target = e.target as HTMLInputElement;
		onSelect?.(indicator.id, target.checked);
	}
</script>

<div class="indicator-summary">
	<div class="summary-header">
		<div class="indicator-left">
			<!-- Selection checkbox -->
			<Checkbox
				checked={selected}
				on:change={handleSelectChange}
				aria-label="Select {indicator.name}"
			/>
		</div>

		<div>
			<div class="indicator-id">
				<code>{indicator.id}</code>
			</div>

			<div class="parameter-summary-container">
				{#if hasParameters()}
					{#each Object.entries(parameterValues()) as [key, value]}
						<div class="parameter-summary">
							<span>{key}</span>
							<span>{value ?? '-'}</span>
						</div>
					{/each}
				{/if}
			</div>
		</div>

		<div class="indicator-right">
			{#if indicator.category}
				<Tag type="blue" size="md">
					{indicator.category}
				</Tag>
			{/if}

			<div class="summary-actions">
				<!-- Info icon - always show -->
				<Button
					kind="ghost"
					size="sm"
					on:click={handleInfoClick}
					iconDescription="View indicator details"
				>
					<Information slot="icon" size="18px" />
				</Button>

				<!-- Settings icon - only show if indicator has parameters -->
				{#if hasParameters()}
					<Button
						kind="ghost"
						size="sm"
						on:click={handleSettingsClick}
						iconDescription="Configure parameters"
					>
						<Settings slot="icon" size="18px" />
					</Button>
				{/if}
			</div>
		</div>
	</div>
</div>

<!-- Info Modal -->
{#if showInfoModal}
	<Modal
		bind:open={showInfoModal}
		modalHeading="Indicator Details"
		primaryButtonText="Close"
		on:click:button--primary={closeInfoModal}
		on:close={closeInfoModal}
		size="lg"
	>
		<div class="modal-content">
			<div class="info-section">
				<h4>{currentSchema().name}</h4>
				<p><strong>ID:</strong> <code>{currentSchema().id}</code></p>
				{#if currentSchema().category}
					<p><strong>Category:</strong> {currentSchema().category}</p>
				{/if}
				{#if currentSchema().version}
					<p><strong>Version:</strong> v{currentSchema().version}</p>
				{/if}
				{#if currentSchema().units}
					<p><strong>Units:</strong> {currentSchema().units}</p>
				{/if}
			</div>

			{#if currentSchema().description}
				<div class="description-section">
					<h5>Description</h5>
					<p>{currentSchema().description}</p>
				</div>
			{/if}

			{#if currentSchema().input_layers}
				<div class="layers-section">
					<h5>Input Layers</h5>
					<ul>
						{#each Object.entries(currentSchema().input_layers || {}) as [name, spec]}
							<li>
								<strong>{name}:</strong>
								{spec.data_type}
								{#if spec.crs}
									(CRS: {spec.crs})
								{/if}
								{#if spec.description}
									- {spec.description}
								{/if}
							</li>
						{/each}
					</ul>
				</div>
			{/if}
		</div>
	</Modal>
{/if}

<!-- Settings Modal -->
{#if showSettingsModal}
	<Modal
		bind:open={showSettingsModal}
		modalHeading="Configure Parameters - {currentSchema().name}"
		primaryButtonText="Done"
		on:click:button--primary={closeSettingsModal}
		on:close={closeSettingsModal}
		size="lg"
	>
		{#if loadingSchema}
			<div class="loading-container">
				<p>Loading indicator schema...</p>
			</div>
		{:else if schemaError}
			<div class="error-container">
				<p><strong>Error:</strong> {schemaError}</p>
			</div>
		{:else if currentSchema().parameters}
			{@const schema = currentSchema()}
			<ParameterForm {schema} values={parameterValues()} onChange={handleParametersChange} />
		{/if}
	</Modal>
{/if}

<style>
	.indicator-summary {
		transition: all 0.2s ease;
		display: flex;
		flex-direction: column;
	}

	.indicator-summary:hover {
		background-color: var(--cds-background-hover);
		border-color: var(--cds-border-subtle-01);
	}

	.summary-header {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 1rem;
	}

	.indicator-left {
		display: flex;
		align-items: center;
		gap: 0.75rem;
		flex-shrink: 0;
	}

	.indicator-right {
		display: flex;
		align-items: center;
		gap: 0.75rem;
		margin-left: auto;
	}

	.indicator-id {
		flex-shrink: 0;
	}

	.indicator-id code {
		font-family:
			ui-monospace, SFMono-Regular, 'SF Mono', Consolas, 'Liberation Mono', Menlo, monospace;
		font-size: 0.875rem;
		color: var(--cds-text-primary);
		background: var(--cds-layer-02);
		border-radius: 4px;
		border: 1px solid var(--cds-border-subtle-01);
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}

	.summary-actions {
		display: flex;
		gap: 0.25rem;
		flex-shrink: 0;
	}

	.parameter-summary {
		font-size: 0.75rem;
		font-weight: bold;
		display: flex;
		gap: 0.25rem;
		flex-shrink: 0;
	}

	/* Modal styles */
	.modal-content {
		max-height: 60vh;
		overflow-y: auto;
	}

	.info-section {
		margin-bottom: 1.5rem;
	}

	.info-section h4 {
		margin: 0 0 1rem 0;
		color: var(--cds-text-primary);
		font-size: 1.25rem;
		font-weight: 600;
	}

	.info-section p {
		margin: 0.5rem 0;
		color: var(--cds-text-secondary);
	}

	.info-section code {
		background: var(--cds-layer-02);
		padding: 0.125rem 0.375rem;
		border-radius: 2px;
		font-family:
			ui-monospace, SFMono-Regular, 'SF Mono', Consolas, 'Liberation Mono', Menlo, monospace;
		font-size: 0.875rem;
	}

	.description-section,
	.layers-section {
		margin-bottom: 1.5rem;
		padding: 1rem;
		background: var(--cds-layer-02);
		border-radius: 4px;
	}

	.description-section h5,
	.layers-section h5 {
		margin: 0 0 0.75rem 0;
		color: var(--cds-text-primary);
		font-size: 1rem;
		font-weight: 600;
	}

	.description-section p {
		margin: 0;
		color: var(--cds-text-secondary);
		line-height: 1.5;
	}

	.layers-section ul {
		margin: 0;
		padding-left: 1.5rem;
		color: var(--cds-text-secondary);
	}

	.layers-section li {
		margin-bottom: 0.5rem;
	}

	.loading-container,
	.error-container {
		padding: 2rem;
		text-align: center;
	}

	.error-container {
		color: var(--cds-support-error);
	}
</style>
