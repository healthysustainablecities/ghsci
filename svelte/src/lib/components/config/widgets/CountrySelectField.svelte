<script lang="ts">
	import type { ComponentProps } from '@sjsf/form';

	import CountryCodeCombobox from '#lib/components/country/CountryCodeCombobox.svelte';
	import { catalogEnumsQuery } from '#lib/api/queries.js';

	// Custom OBJECT field for a `CountryReference` ({code}). Its allowed values are catalog data
	// (249 countries from /catalog/enums), not static schema enum values — so it wraps the app's
	// existing searchable CountryCodeCombobox rather than a generated select. Writes the whole
	// `{code}` object back so SJSF's value binding (and the draft autosave) fires.
	let { value = $bindable() }: ComponentProps['objectField'] = $props();

	const enums = catalogEnumsQuery();
	const countries = $derived(
		(enums.data as { countries?: Array<{ code: string; name: string }> } | undefined)?.countries ??
			[]
	);
	const code = $derived((value as { code?: string } | undefined)?.code ?? '');

	function choose(next: string): void {
		value = (next ? { code: next } : undefined) as unknown as typeof value;
	}
</script>

<CountryCodeCombobox value={code} {countries} onchange={choose} />
