<script lang="ts">
	import { catalogEnumsQuery } from '#lib/api/queries.js';
	import Setting from '#lib/components/settings/Setting.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import CountryCodeCombobox, { type CountryOption } from './CountryCodeCombobox.svelte';

	const enums = catalogEnumsQuery();
	const code = $derived((projectStore.config.country?.code ?? '').trim().toUpperCase());
	const countries = $derived(
		(enums.data as { countries?: CountryOption[] } | undefined)?.countries ?? []
	);
	const failed = $derived(!enums.data && enums.isError);
	const unknown = $derived(
		!!enums.data && !!code && !countries.some((country) => country.code.toUpperCase() === code)
	);

	function choose(next: string): void {
		if (next === code) return;
		projectStore.config.country = { code: next };
		const { region } = projectStore.config;
		if (region.kind === 'place') region.country_code = next;
	}
</script>

<Setting
	id="country"
	error={failed ? m.general_countries_failed() : unknown ? m.create_country_required() : null}
>
	{#snippet children(field)}
		<CountryCodeCombobox
			id={field.id}
			aria-describedby={field['aria-describedby']}
			value={code}
			onchange={choose}
			{countries}
			notice={failed
				? m.general_countries_failed()
				: enums.data
					? null
					: m.general_countries_loading()}
		/>
		{#if failed}
			<Button variant="link" size="xs" class="px-0" onclick={() => enums.refetch()}>
				{m.try_again()}
			</Button>
		{/if}
	{/snippet}
</Setting>
