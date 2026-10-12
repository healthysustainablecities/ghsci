<script lang="ts">
	// The app's language: each language in its own words, "follow the browser"
	// first, a language not yet fully reviewed marked as such. A choice is saved
	// to the account when signed in and on this device always, then the page
	// reloads into it (`#lib/i18n/locale.ts`).
	import { catalogLanguagesQuery } from '#lib/api/queries.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { browserLanguage, chooseLanguage, storedChoice } from '#lib/i18n/locale.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import PreferenceRow from './PreferenceRow.svelte';
	import PreferenceSection from './PreferenceSection.svelte';

	const languages = catalogLanguagesQuery();
	const items = $derived(languages.data?.items ?? []);
	const status = { beta: m.language_beta(), preview: m.language_preview() };

	// In its own words, as CLDR names it mid-sentence ("español") but with the
	// capital a menu starts with; "Español · Preview" when not stable.
	function nameOf(tag: string): string {
		const item = items.find((language) => language.tag === tag);
		const own = item?.name ?? tag;
		const name = own.charAt(0).toLocaleUpperCase(tag) + own.slice(1);
		return !item || item.status === 'stable'
			? name
			: m.language_option_status({ language: name, status: status[item.status] });
	}

	const options = $derived([
		{ value: '', label: m.language_browser({ language: nameOf(browserLanguage()) }) },
		...items.map((item) => ({ value: item.tag, label: nameOf(item.tag) }))
	]);

	// '' follows the browser.
	let value = $state(storedChoice() ?? '');
	let saving = $state(false);
	let failed = $state(false);

	async function choose(next: string): Promise<void> {
		const tag = next || null;
		failed = false;
		if (authStore.user) {
			saving = true;
			if (!(await authStore.saveLanguage(tag))) {
				saving = false;
				failed = true;
				value = storedChoice() ?? '';
				return;
			}
		}
		chooseLanguage(tag);
	}
</script>

<ConfigSection
	title={m.language_title()}
	description={authStore.user ? m.language_saved_account() : m.language_saved_browser()}
>
	<PreferenceSection class="max-w-2xl">
		<PreferenceRow label={m.language_label()} description={m.language_description()}>
			<Select
				bind:value
				{options}
				onvalue={choose}
				disabled={saving}
				aria-label={m.language_label()}
				class="w-80 max-w-full"
			/>
		</PreferenceRow>
		{#if failed}
			<InlineMessage variant="error" title={m.language_save_failed()} />
		{/if}
		<div class="text-muted-foreground space-y-1 border-t pt-3 text-xs">
			<p>{m.language_reports_note()}</p>
			{#if items.some((item) => item.status === 'beta')}
				<p>{m.language_beta_note()}</p>
			{/if}
			{#if items.some((item) => item.status === 'preview')}
				<p>{m.language_preview_note()}</p>
			{/if}
		</div>
	</PreferenceSection>
</ConfigSection>
