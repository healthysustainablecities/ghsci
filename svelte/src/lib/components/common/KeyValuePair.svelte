<script lang="ts">
	interface Props {
		label: string;
		value?: string | number;
	}

	let { label, value = '' }: Props = $props();
</script>

<div class="key-value-pair">
	<div class="label">{label}</div>
	<div class="value">{value || 'N/A'}</div>
</div>

<style>
	.key-value-pair {
		margin-bottom: 1rem;
	}

	.label {
		font-size: 0.875rem;
		color: var(--cds-text-secondary);
		margin-bottom: 0.25rem;
		font-weight: 600;
	}

	.value {
		font-size: 0.875rem;
		color: var(--cds-text-primary);
		margin: 0;
	}
</style>
