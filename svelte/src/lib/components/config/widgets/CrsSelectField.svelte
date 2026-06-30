<script lang="ts">
	import type { ComponentProps } from '@sjsf/form';

	import { Select } from '$lib/components/ui/select';
	import { catalogEnumsQuery } from '$lib/api/queries';

	// Custom OBJECT field for a `CRSReference` ({id}). The allowed CRS list is catalog data from
	// /catalog/enums (a short, curated set), so it renders the app's styled Select over that list
	// and writes the whole `{id}` object back (empty = unset, since CRS fields are optional).
	let { value = $bindable() }: ComponentProps['objectField'] = $props();

	const enums = catalogEnumsQuery();
	const crs = $derived(
		(enums.data as { crs?: Array<{ id: string; name: string; units?: string }> } | undefined)
			?.crs ?? []
	);
	const id = $derived((value as { id?: string } | undefined)?.id ?? '');

	function choose(next: string): void {
		value = (next ? { id: next } : undefined) as unknown as typeof value;
	}
</script>

<Select value={id} onchange={(e) => choose((e.currentTarget as HTMLSelectElement).value)}>
	<option value="">— none —</option>
	{#each crs as c (c.id)}
		<option value={c.id}>{c.name} ({c.id})</option>
	{/each}
</Select>
