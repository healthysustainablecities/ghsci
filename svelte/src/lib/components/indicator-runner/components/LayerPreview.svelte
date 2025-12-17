<script lang="ts">
	import { Tile, Tag, InlineNotification } from 'carbon-components-svelte';
	import { Information } from 'carbon-icons-svelte';
	import type { LayerPreviewProps } from '../types/local.types';
	import {
		resolveLayersForDisplay,
		getLayerResolutionStatus
	} from '../utils/layer-resolution.utils';

	// Props using Svelte 5 runes
	let { indicator, settings }: LayerPreviewProps = $props();

	// Reactive computations using Svelte 5 runes
	let resolvedLayers = $derived(resolveLayersForDisplay(indicator, settings));
	let resolutionStatus = $derived(getLayerResolutionStatus(indicator, settings));
	let hasLayers = $derived(resolvedLayers.length > 0);

	// Get icon for source type
	function getSourceIcon(sourceType: string): string {
		switch (sourceType) {
			case 'file':
				return '📁';
			case 'database':
				return '🗄️';
			case 'service':
				return '🌐';
			default:
				return '❓';
		}
	}

	// Get tag type for source type
	function getSourceTagType(sourceType: string): string {
		switch (sourceType) {
			case 'file':
				return 'blue';
			case 'database':
				return 'purple';
			case 'service':
				return 'green';
			default:
				return 'gray';
		}
	}
</script>

{#if hasLayers}
	<div class="layer-preview">
		<div class="layer-preview-header">
			<h4 class="layer-preview-title">
				<Information size={16} />
				Data Sources
			</h4>
			<Tag type={resolutionStatus.hasErrors ? 'red' : 'green'} size="sm">
				{resolutionStatus.statusMessage}
			</Tag>
		</div>

		{#if resolutionStatus.hasErrors}
			<InlineNotification
				kind="warning"
				title="Layer Configuration"
				subtitle="Some layers may need additional configuration in project settings."
				hideCloseButton
			/>
		{/if}

		<div class="layers-grid">
			{#each resolvedLayers as layer (layer.name)}
				<Tile class="layer-tile" light>
					<div class="layer-header">
						<span class="layer-icon">{getSourceIcon(layer.sourceType)}</span>
						<div class="layer-info">
							<h5 class="layer-name">{layer.name}</h5>
							<Tag type={getSourceTagType(layer.sourceType)} size="sm">
								{layer.sourceType}
							</Tag>
						</div>
					</div>

					<p class="layer-description">{layer.description}</p>

					{#if layer.details}
						<div class="layer-details">
							<small class="layer-details-text">{layer.details}</small>
						</div>
					{/if}
				</Tile>
			{/each}
		</div>
	</div>
{:else}
	<Tile light>
		<div class="no-layers">
			<Information size={20} />
			<p>This indicator doesn't require any input data layers.</p>
			<small>It will run using only the provided parameters.</small>
		</div>
	</Tile>
{/if}

<style>
	.layer-preview {
		width: 100%;
	}

	.layer-preview-header {
		display: flex;
		align-items: center;
		justify-content: space-between;
		margin-bottom: 1rem;
		padding-bottom: 0.5rem;
		border-bottom: 1px solid var(--cds-border-subtle);
	}

	.layer-preview-title {
		display: flex;
		align-items: center;
		gap: 0.5rem;
		margin: 0;
		font-size: 1rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

	.layers-grid {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
		gap: 1rem;
	}

	.layer-tile {
		padding: 1rem;
		transition: border-color 0.2s ease;
	}

	.layer-tile:hover {
		border-color: var(--cds-border-strong);
	}

	.layer-header {
		display: flex;
		align-items: flex-start;
		gap: 0.75rem;
		margin-bottom: 0.75rem;
	}

	.layer-icon {
		font-size: 1.25rem;
		flex-shrink: 0;
	}

	.layer-info {
		flex: 1;
		min-width: 0;
	}

	.layer-name {
		margin: 0 0 0.25rem 0;
		font-size: 0.875rem;
		font-weight: 600;
		color: var(--cds-text-primary);
		word-break: break-word;
	}

	.layer-description {
		margin: 0 0 0.75rem 0;
		font-size: 0.875rem;
		color: var(--cds-text-secondary);
		line-height: 1.4;
	}

	.layer-details {
		padding-top: 0.5rem;
		border-top: 1px solid var(--cds-border-subtle);
	}

	.layer-details-text {
		color: var(--cds-text-helper);
		font-style: italic;
	}

	.no-layers {
		display: flex;
		flex-direction: column;
		align-items: center;
		text-align: center;
		gap: 0.75rem;
		padding: 2rem;
		color: var(--cds-text-secondary);
	}

	.no-layers p {
		margin: 0;
		font-weight: 500;
	}

	.no-layers small {
		color: var(--cds-text-helper);
	}

	/* Responsive adjustments */
	@media (max-width: 640px) {
		.layers-grid {
			grid-template-columns: 1fr;
		}

		.layer-preview-header {
			flex-direction: column;
			align-items: flex-start;
			gap: 0.5rem;
		}
	}
</style>
