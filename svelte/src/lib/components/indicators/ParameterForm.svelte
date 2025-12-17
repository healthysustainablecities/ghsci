<script lang="ts">
	import type { IndicatorSchema } from './index';

	import { Checkbox, FormGroup, NumberInput, TextInput, Tile } from 'carbon-components-svelte';

	export interface ParameterFormProps {
		schema: IndicatorSchema;
		values?: Record<string, unknown>;
		onChange?: (indicatorId: string, value: Record<string, unknown>) => void;
	}
	let { schema, values, onChange }: ParameterFormProps = $props();

	// Internal state
	let formValues = $state<Record<string, unknown>>({});

	const hasParameters = $derived(() => Object.keys(schema.parameters ?? {}).length > 0);
</script>

<div>
	{#if !hasParameters}
		<Tile>
			<h4>Parameters</h4>
			<p>No configurable parameters available.</p>
		</Tile>
	{:else}
		<Tile>
			<div class="form-container">
				{#if schema.parameters}
					{#each Object.entries(schema.parameters ?? {}) as [key, paramSchema]}
						{@const fieldName = key}
						{@const fieldType = paramSchema?.type}
						{@const fieldValue = values?.[key]}

						<FormGroup>
							{#if fieldType && fieldType === 'number'}
								<NumberInput
									id={fieldName}
									label={fieldName}
									value={fieldValue}
									on:change={(e: CustomEvent<number>) => {
										console.log('change', e.detail);
										onChange?.(schema.id, { [fieldName]: e.detail });
									}}
								/>
							{/if}
							{#if fieldType && fieldType === 'string'}
								<TextInput
									id={fieldName}
									labelText={fieldName}
									value={fieldValue}
									on:change={(e: CustomEvent<string>) => {
										console.log('change', e.detail);
										onChange?.(schema.id, { [fieldName]: e.detail });
									}}
									on:input={(e: CustomEvent<boolean>) => {
										console.log('input', e.detail);
										onChange?.(schema.id, { [fieldName]: e.detail });
									}}
								/>
							{/if}
							{#if fieldType && fieldType === 'boolean'}
								<Checkbox
									id={fieldName}
									label={fieldName}
									value={fieldValue}
									on:change={(e: CustomEvent<boolean>) => {
										console.log('change', e.detail);
										onChange?.(schema.id, { [fieldName]: e.detail });
									}}
								/>
							{/if}
						</FormGroup>
					{/each}
				{/if}
			</div>
		</Tile>
	{/if}
</div>

<style>
	.form-container {
		display: flex;
		flex-direction: column;
		gap: var(--cds-spacing-05);
		margin-bottom: var(--cds-spacing-06);
	}
</style>
