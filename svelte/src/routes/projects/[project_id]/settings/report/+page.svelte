<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { UploadKind } from '#lib/api/uploads.js';
	import Setting from '#lib/components/settings/Setting.svelte';
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import SettingsPage from '#lib/components/settings/SettingsPage.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { FileField, type StoredFile, type UploadedFile } from '#lib/components/upload/index.js';
	import { TextField } from '#lib/components/ui/text-field/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { REPORT_LANGUAGES } from '#lib/report/languages.js';
	import { namesOf, storedFile } from '#lib/settings/files.js';
	import { offerUndo, withdrawUndo } from '#lib/settings/undo.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import type {
		BoundaryLayerKind,
		ReportingCfg,
		ReportTextField
	} from '#lib/stores/project/types.js';
	import { languageName } from '#lib/utils.js';

	type Photo = 'cover_image' | 'introduction_image';

	const saved = $derived(projectStore.config.reporting);
	const languages = $derived(saved?.languages ?? { en: {} });
	const selected = $derived<string[]>(REPORT_LANGUAGES.filter((tag) => tag in languages));
	const made = $derived((saved?.templates ?? ['spatial']).includes('spatial'));

	// Written on the first edit, never on a visit. Each reads back through the store:
	// `a ??= b` gives the plain `b`, not what the store keeps.
	function reporting(): ReportingCfg {
		projectStore.config.reporting ??= {};
		return projectStore.config.reporting;
	}
	function texts(): NonNullable<ReportingCfg['languages']> {
		reporting().languages ??= { en: {} };
		return reporting().languages!;
	}

	function setLanguage(tag: string, on: boolean): void {
		if (on) return void (texts()[tag] ??= {});
		const removed = $state.snapshot(texts()[tag]);
		delete texts()[tag];
		if (Object.keys(removed ?? {}).length)
			offerUndo(
				m.report_settings_language_removed({ language: languageName(tag) }),
				() => (texts()[tag] = removed)
			);
	}

	let editing = $state('en');
	const shown = $derived(selected.includes(editing) ? editing : (selected[0] ?? 'en'));

	/** Field, label, hint, and its lines when it takes more than one. */
	const TEXT: [ReportTextField, () => string, () => string, number?][] = [
		['name', m.report_settings_city_name, m.report_settings_city_name_hint],
		['country', m.report_settings_country, m.report_settings_country_hint],
		['summary_spatial', m.report_settings_summary, m.report_settings_summary_hint, 4],
		['city_context', m.report_settings_city_context, m.report_settings_city_context_hint, 4],
		[
			'demographics_and_health_equity',
			m.report_settings_demographics,
			m.report_settings_demographics_hint,
			4
		],
		[
			'environmental_disaster_context',
			m.report_settings_hazards,
			m.report_settings_hazards_hint,
			4
		],
		['additional_context', m.report_settings_additional, m.report_settings_additional_hint, 4]
	];

	function placeholder(field: ReportTextField): string | undefined {
		if (field === 'name') return projectStore.config.name;
		const code = projectStore.config.country?.code;
		if (field === 'country' && /^[A-Z]{2}$/.test(code ?? ''))
			return new Intl.DisplayNames([shown], { type: 'region' }).of(code!);
	}

	function setText(field: ReportTextField, value: string): void {
		texts()[shown] ??= {};
		if (value) texts()[shown][field] = value;
		else delete texts()[shown][field];
	}

	function setPhoto(which: Photo, file: UploadedFile): void {
		withdrawUndo();
		reporting()[which] = { ...saved?.[which], path: file.path, ...namesOf(file) };
	}
	function removePhoto(which: Photo): void {
		const removed = $state.snapshot(reporting()[which]);
		reporting()[which] = null;
		offerUndo(m.report_settings_photo_removed(), () => (reporting()[which] = removed));
	}

	function layers(): NonNullable<ReportingCfg['boundary_layers']> {
		reporting().boundary_layers ??= {};
		return reporting().boundary_layers!;
	}
	function setLayer(kind: BoundaryLayerKind, file: UploadedFile): void {
		withdrawUndo();
		const before = layers()[kind];
		layers()[kind] = {
			...before,
			path: file.path,
			...namesOf(file),
			// The legend needs a name: the file's until one is written.
			source: before?.source || file.filename.replace(/\.[^.]+$/, '')
		};
	}
	function removeLayer(kind: BoundaryLayerKind): void {
		const removed = $state.snapshot(layers()[kind]);
		delete layers()[kind];
		offerUndo(m.report_settings_layer_removed(), () => (layers()[kind] = removed));
	}

	/** Fields under the name of their group. */
	const NESTED = 'space-y-5 border-l pl-4';
</script>

<!-- A file, and what is said about it once it is there. -->
{#snippet described(
	id: string,
	label: string,
	kind: UploadKind,
	stored: StoredFile | null,
	onfile: (file: UploadedFile) => void,
	onremove: () => void,
	about: Snippet
)}
	<div class="space-y-3">
		<Field {id} {label}>
			{#snippet children(field)}
				<FileField {...field} {kind} {stored} {onfile} {onremove} />
			{/snippet}
		</Field>
		{#if stored}{@render about()}{/if}
	</div>
{/snippet}

{#snippet photo(which: Photo, label: string)}
	{const image = $derived(saved?.[which])}
	{#snippet about()}
		<TextField
			label={m.report_settings_photo_description()}
			hint={m.report_settings_photo_description_hint()}
			value={image?.description}
			onvalue={(value) => (image!.description = value)}
		/>
		<TextField
			label={m.report_settings_photo_credit()}
			hint={m.report_settings_photo_credit_hint()}
			value={image?.credit}
			onvalue={(value) => (image!.credit = value)}
		/>
	{/snippet}
	{@render described(
		`report-${which}`,
		label,
		'report_image',
		storedFile(image?.path, image),
		(file) => setPhoto(which, file),
		() => removePhoto(which),
		about
	)}
{/snippet}

{#snippet layer(kind: BoundaryLayerKind, label: string)}
	{const current = $derived(saved?.boundary_layers?.[kind])}
	{#snippet about()}
		<TextField
			label={m.report_settings_layer_source()}
			value={current?.source}
			onvalue={(value) => (current!.source = value)}
			required
		/>
		<TextField
			label={m.report_settings_layer_filter()}
			hint={m.report_settings_layer_filter_hint()}
			value={current?.where}
			onvalue={(value) => (current!.where = value || null)}
		/>
		<TextField
			label={m.report_settings_layer_citation()}
			value={current?.citation}
			onvalue={(value) => (current!.citation = value)}
			rows={2}
		/>
	{/snippet}
	{@render described(
		`report-${kind}`,
		label,
		'region_boundary',
		storedFile(current?.path, current),
		(file) => setLayer(kind, file),
		() => removeLayer(kind),
		about
	)}
{/snippet}

<SettingsPage page="report">
	<SettingsGroup settings={['report-made']} />

	<fieldset disabled={!made} class="space-y-6 disabled:opacity-60">
		<SettingsGroup>
			<Setting id="report-languages">
				<ul class="grid gap-1 sm:grid-cols-2" aria-labelledby="report-languages-label">
					{#each REPORT_LANGUAGES as tag (tag)}
						{const on = $derived(selected.includes(tag))}
						<li>
							<Checkbox
								checked={on}
								disabled={on && selected.length === 1}
								onCheckedChange={(value) => setLanguage(tag, value)}
								label={languageName(tag)}
								lang={tag}
							/>
						</li>
					{/each}
				</ul>
			</Setting>
			<Setting id="report-text">
				{#if selected.length > 1}
					<div
						role="group"
						aria-label={m.report_settings_text_language()}
						class="flex flex-wrap gap-2"
					>
						{#each selected as tag (tag)}
							<Button
								variant={tag === shown ? 'default' : 'outline'}
								size="sm"
								aria-pressed={tag === shown}
								onclick={() => (editing = tag)}
							>
								{languageName(tag)}
							</Button>
						{/each}
					</div>
				{/if}
				<div class={NESTED}>
					{#each TEXT as [field, label, hint, rows] (field)}
						<TextField
							label={label()}
							hint={hint()}
							value={languages[shown]?.[field]}
							onvalue={(value) => setText(field, value)}
							{rows}
							lang={shown}
							placeholder={placeholder(field)}
						/>
					{/each}
				</div>
			</Setting>
		</SettingsGroup>

		<SettingsGroup settings={['report-authors', 'report-doi', 'report-final']} />

		<SettingsGroup>
			<Setting id="report-photos">
				<div class={NESTED}>
					{@render photo('cover_image', m.report_settings_cover())}
					{@render photo('introduction_image', m.report_settings_introduction())}
				</div>
			</Setting>
		</SettingsGroup>

		<SettingsGroup>
			<Setting id="report-boundaries">
				<div class={NESTED}>
					{@render layer('administrative', m.report_settings_layer_administrative())}
					{@render layer('urban', m.report_settings_layer_urban())}
					<TextField
						label={m.report_settings_boundary_citation()}
						hint={m.report_settings_boundary_citation_hint()}
						value={saved?.boundary_citation}
						onvalue={(value) => (reporting().boundary_citation = value)}
						rows={2}
					/>
				</div>
			</Setting>
		</SettingsGroup>
	</fieldset>
</SettingsPage>
