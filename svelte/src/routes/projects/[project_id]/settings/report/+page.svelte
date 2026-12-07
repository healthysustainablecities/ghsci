<script lang="ts">
	// Settings › Report: the PDF report's languages, the city's own text in each,
	// the photographs, the publication details and the study area map's layers
	// (backend ReportingConfig + documentation.authors). An absent `reporting`
	// block is the backend's default (the spatial report, in English); it is
	// written on the first edit, never on a visit.
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { getLocale } from '#lib/paraglide/runtime.js';
	import { REPORT_LANGUAGES } from '#lib/report/languages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import type {
		BoundaryLayerKind,
		ReportingCfg,
		ReportTextField
	} from '#lib/stores/project/types.js';

	type Photo = 'cover_image' | 'introduction_image';

	function reporting(): ReportingCfg {
		projectStore.config.reporting ??= { templates: ['spatial'], languages: { en: {} } };
		return projectStore.config.reporting;
	}

	const saved = $derived(projectStore.config.reporting);
	const enabled = $derived((saved?.templates ?? ['spatial']).includes('spatial'));
	const languages = $derived(saved?.languages ?? { en: {} });
	const selected = $derived<string[]>(REPORT_LANGUAGES.filter((tag) => tag in languages));

	const languageNames = new Intl.DisplayNames([getLocale()], { type: 'language' });
	const languageName = (tag: string) => languageNames.of(tag) ?? tag;

	// Each helper assigns, then reads back through the store: `a ??= b` evaluates
	// to the plain `b`, not the reactive object the store keeps.
	function languagesCfg(): NonNullable<ReportingCfg['languages']> {
		reporting().languages ??= { en: {} };
		return reporting().languages!;
	}

	function setLanguage(tag: string, on: boolean): void {
		if (on) languagesCfg()[tag] ??= {};
		else delete languagesCfg()[tag];
	}

	let editing = $state('en');
	const editingTag = $derived(selected.includes(editing) ? editing : selected[0]);

	const TEXT: [ReportTextField, () => string, () => string, boolean][] = [
		['name', m.report_settings_city_name, m.report_settings_city_name_hint, false],
		['country', m.report_settings_country, m.report_settings_country_hint, false],
		['summary_spatial', m.report_settings_summary, m.report_settings_summary_hint, true],
		['city_context', m.report_settings_city_context, m.report_settings_city_context_hint, true],
		[
			'demographics_and_health_equity',
			m.report_settings_demographics,
			m.report_settings_demographics_hint,
			true
		],
		[
			'environmental_disaster_context',
			m.report_settings_hazards,
			m.report_settings_hazards_hint,
			true
		],
		['additional_context', m.report_settings_additional, m.report_settings_additional_hint, true]
	];

	function placeholder(field: ReportTextField, tag: string): string {
		if (field === 'name') return projectStore.config.name;
		const code = projectStore.config.country?.code;
		if (field === 'country' && code) {
			return new Intl.DisplayNames([tag], { type: 'region' }).of(code) ?? '';
		}
		return '';
	}

	function setText(tag: string, field: ReportTextField, value: string): void {
		languagesCfg()[tag] ??= {};
		const text = languagesCfg()[tag];
		if (value === '') delete text[field];
		else text[field] = value;
	}

	// The upload field keeps its own state; a removal remounts it empty.
	let removals = $state({ cover_image: 0, introduction_image: 0, administrative: 0, urban: 0 });
	const basename = (path: string) => path.split('/').pop() ?? path;

	function setPhoto(which: Photo, path: string): void {
		const before = reporting()[which];
		reporting()[which] = {
			path,
			credit: before?.credit ?? '',
			description: before?.description ?? ''
		};
	}

	function setLayer(kind: BoundaryLayerKind, path: string, filename: string): void {
		reporting().boundary_layers ??= {};
		const layers = reporting().boundary_layers!;
		const before = layers[kind];
		layers[kind] = {
			path,
			// the legend needs a name: the file's until one is written
			source: before?.source || filename.replace(/\.[^.]+$/, ''),
			citation: before?.citation ?? '',
			where: before?.where ?? null
		};
	}

	let authors = $state((projectStore.config.documentation?.authors ?? []).join('\n'));
	function setAuthors(value: string): void {
		authors = value;
		projectStore.config.documentation ??= {};
		projectStore.config.documentation.authors = value
			.split('\n')
			.map((line) => line.trim())
			.filter(Boolean);
	}
</script>

<svelte:head>
	<title>{m.report_settings_page_title()}</title>
</svelte:head>

{#snippet hint(id: string, text: string)}
	<p {id} class="text-muted-foreground text-xs">{text}</p>
{/snippet}

{#snippet photo(which: Photo, label: string)}
	{@const image = saved?.[which] ?? null}
	<div class="space-y-3">
		<p class="text-sm font-semibold">{label}</p>
		{#key removals[which]}
			<FileUploadField
				kind="report_image"
				initialFilename={image ? basename(image.path) : null}
				onuploaded={({ path }) => setPhoto(which, path)}
			/>
		{/key}
		<div class="grid gap-3 sm:grid-cols-2">
			<div class="space-y-1.5">
				<Label for="report-{which}-credit">{m.report_settings_photo_credit()}</Label>
				<Input
					id="report-{which}-credit"
					aria-describedby="report-{which}-credit-hint"
					disabled={!image}
					value={image?.credit ?? ''}
					oninput={(e) => (reporting()[which]!.credit = e.currentTarget.value)}
				/>
				{@render hint(`report-${which}-credit-hint`, m.report_settings_photo_credit_hint())}
			</div>
			<div class="space-y-1.5">
				<Label for="report-{which}-description">{m.report_settings_photo_description()}</Label>
				<Input
					id="report-{which}-description"
					aria-describedby="report-{which}-description-hint"
					disabled={!image}
					value={image?.description ?? ''}
					oninput={(e) => (reporting()[which]!.description = e.currentTarget.value)}
				/>
				{@render hint(
					`report-${which}-description-hint`,
					m.report_settings_photo_description_hint()
				)}
			</div>
		</div>
		{#if image}
			<Button
				variant="ghost"
				size="sm"
				onclick={() => {
					reporting()[which] = null;
					removals[which] += 1;
				}}
			>
				{m.report_settings_photo_remove()}
			</Button>
		{/if}
	</div>
{/snippet}

{#snippet layer(kind: BoundaryLayerKind, label: string)}
	{@const current = saved?.boundary_layers?.[kind]}
	<div class="space-y-3">
		<p class="text-sm font-semibold">{label}</p>
		{#key removals[kind]}
			<FileUploadField
				kind="region_boundary"
				initialFilename={current ? basename(current.path) : null}
				onuploaded={({ path, filename }) => setLayer(kind, path, filename)}
			/>
		{/key}
		{#if current}
			<div class="grid gap-3 sm:grid-cols-2">
				<div class="space-y-1.5">
					<Label for="report-{kind}-source">{m.report_settings_layer_source()}</Label>
					<Input
						id="report-{kind}-source"
						required
						value={current.source}
						oninput={(e) => (current.source = e.currentTarget.value)}
					/>
				</div>
				<div class="space-y-1.5">
					<Label for="report-{kind}-where">{m.report_settings_layer_filter()}</Label>
					<Input
						id="report-{kind}-where"
						aria-describedby="report-{kind}-where-hint"
						value={current.where ?? ''}
						oninput={(e) => (current.where = e.currentTarget.value || null)}
					/>
					{@render hint(`report-${kind}-where-hint`, m.report_settings_layer_filter_hint())}
				</div>
			</div>
			<div class="space-y-1.5">
				<Label for="report-{kind}-citation">{m.report_settings_layer_citation()}</Label>
				<Textarea
					id="report-{kind}-citation"
					rows={2}
					value={current.citation ?? ''}
					oninput={(e) => (current.citation = e.currentTarget.value)}
				/>
			</div>
			<Button
				variant="ghost"
				size="sm"
				onclick={() => {
					delete reporting().boundary_layers?.[kind];
					removals[kind] += 1;
				}}
			>
				{m.report_settings_layer_remove()}
			</Button>
		{/if}
	</div>
{/snippet}

<ConfigSection title={m.report_settings_title()} description={m.report_settings_description()}>
	<div class="max-w-2xl space-y-6">
		<div
			class="bg-card text-card-foreground flex items-start gap-3 rounded-xl border p-6 shadow-sm"
		>
			<Switch
				id="report-enabled"
				aria-labelledby="report-enabled-label"
				aria-describedby="report-enabled-hint"
				checked={enabled}
				onCheckedChange={(on) => (reporting().templates = on ? ['spatial'] : [])}
			/>
			<div class="space-y-1">
				<Label id="report-enabled-label" for="report-enabled" class="text-sm font-semibold">
					{m.report_settings_make()}
				</Label>
				{@render hint('report-enabled-hint', m.report_settings_make_hint())}
			</div>
		</div>

		<fieldset disabled={!enabled} class="space-y-6 disabled:opacity-60">
			<div class="bg-card text-card-foreground space-y-3 rounded-xl border p-6 shadow-sm">
				<h2 class="text-sm font-semibold tracking-wide">{m.report_settings_languages()}</h2>
				{@render hint('report-languages-hint', m.report_settings_languages_hint())}
				<ul class="grid gap-1 sm:grid-cols-2">
					{#each REPORT_LANGUAGES as tag (tag)}
						{@const on = selected.includes(tag)}
						<li>
							<label
								class="hover:bg-accent flex items-center gap-3 rounded-md px-1.5 py-1.5 text-sm"
							>
								<Checkbox
									checked={on}
									disabled={on && selected.length === 1}
									onCheckedChange={(value) => setLanguage(tag, value)}
								/>
								<span lang={tag}>{languageName(tag)}</span>
							</label>
						</li>
					{/each}
				</ul>
			</div>

			<div class="bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm">
				<h2 class="text-sm font-semibold tracking-wide">{m.report_settings_text()}</h2>
				{@render hint('report-text-hint', m.report_settings_text_hint())}
				{#if selected.length > 1}
					<div
						role="group"
						aria-label={m.report_settings_text_language()}
						class="flex flex-wrap gap-2"
					>
						{#each selected as tag (tag)}
							<Button
								variant={tag === editingTag ? 'default' : 'outline'}
								size="sm"
								aria-pressed={tag === editingTag}
								onclick={() => (editing = tag)}
							>
								{languageName(tag)}
							</Button>
						{/each}
					</div>
				{/if}
				{#each TEXT as [field, label, help, multiline] (field)}
					{@const id = `report-text-${field}`}
					{@const value = languages[editingTag]?.[field] ?? ''}
					<div class="space-y-1.5">
						<Label for={id}>{label()}</Label>
						{#if multiline}
							<Textarea
								{id}
								lang={editingTag}
								rows={4}
								aria-describedby="{id}-hint"
								{value}
								oninput={(e) => setText(editingTag, field, e.currentTarget.value)}
							/>
						{:else}
							<Input
								{id}
								lang={editingTag}
								aria-describedby="{id}-hint"
								placeholder={placeholder(field, editingTag)}
								{value}
								oninput={(e) => setText(editingTag, field, e.currentTarget.value)}
							/>
						{/if}
						{@render hint(`${id}-hint`, help())}
					</div>
				{/each}
			</div>

			<div class="bg-card text-card-foreground space-y-5 rounded-xl border p-6 shadow-sm">
				<h2 class="text-sm font-semibold tracking-wide">{m.report_settings_photos()}</h2>
				{@render hint('report-photos-hint', m.report_settings_photos_hint())}
				{@render photo('cover_image', m.report_settings_cover())}
				{@render photo('introduction_image', m.report_settings_introduction())}
			</div>

			<div class="bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm">
				<h2 class="text-sm font-semibold tracking-wide">{m.report_settings_publication()}</h2>
				<div class="flex items-start gap-3">
					<Checkbox
						id="report-ready"
						aria-describedby="report-ready-hint"
						checked={saved?.publication_ready ?? false}
						onCheckedChange={(value) => (reporting().publication_ready = value)}
					/>
					<div class="space-y-1">
						<Label for="report-ready">{m.report_settings_ready()}</Label>
						{@render hint('report-ready-hint', m.report_settings_ready_hint())}
					</div>
				</div>
				<div class="space-y-1.5">
					<Label for="report-doi">{m.report_settings_doi()}</Label>
					<Input
						id="report-doi"
						aria-describedby="report-doi-hint"
						value={saved?.doi ?? ''}
						oninput={(e) => (reporting().doi = e.currentTarget.value || null)}
					/>
					{@render hint('report-doi-hint', m.report_settings_doi_hint())}
				</div>
				<div class="space-y-1.5">
					<Label for="report-authors">{m.report_settings_authors()}</Label>
					<Textarea
						id="report-authors"
						rows={3}
						aria-describedby="report-authors-hint"
						value={authors}
						oninput={(e) => setAuthors(e.currentTarget.value)}
					/>
					{@render hint('report-authors-hint', m.report_settings_authors_hint())}
				</div>
			</div>

			<div class="bg-card text-card-foreground space-y-5 rounded-xl border p-6 shadow-sm">
				<h2 class="text-sm font-semibold tracking-wide">{m.report_settings_map()}</h2>
				{@render hint('report-map-hint', m.report_settings_map_hint())}
				<div class="space-y-1.5">
					<Label for="report-boundary-citation">{m.report_settings_boundary_citation()}</Label>
					<Textarea
						id="report-boundary-citation"
						rows={2}
						aria-describedby="report-boundary-citation-hint"
						value={saved?.boundary_citation ?? ''}
						oninput={(e) => (reporting().boundary_citation = e.currentTarget.value)}
					/>
					{@render hint(
						'report-boundary-citation-hint',
						m.report_settings_boundary_citation_hint()
					)}
				</div>
				{@render layer('administrative', m.report_settings_layer_administrative())}
				{@render layer('urban', m.report_settings_layer_urban())}
			</div>
		</fieldset>
	</div>
</ConfigSection>
