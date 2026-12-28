<script lang="ts">
	// Settings › Report: the PDF report's languages, the city's own text in each,
	// the photographs, the publication details and the study area map's layers
	// (backend ReportingConfig + documentation.authors). An absent `reporting`
	// block is the backend's default (the spatial report, in English); it is
	// written on the first edit, never on a visit.
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { REPORT_LANGUAGES } from '#lib/report/languages.js';
	import { offerUndo, withdrawUndo } from '#lib/settings/undo.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import type {
		BoundaryLayerKind,
		ReportingCfg,
		ReportTextField
	} from '#lib/stores/project/types.js';
	import { languageName } from '#lib/utils.js';

	type Photo = 'cover_image' | 'introduction_image';

	function reporting(): ReportingCfg {
		projectStore.config.reporting ??= { templates: ['spatial'], languages: { en: {} } };
		return projectStore.config.reporting;
	}

	const saved = $derived(projectStore.config.reporting);
	const enabled = $derived((saved?.templates ?? ['spatial']).includes('spatial'));
	const languages = $derived(saved?.languages ?? { en: {} });
	const selected = $derived<string[]>(REPORT_LANGUAGES.filter((tag) => tag in languages));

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

	function placeholder(field: ReportTextField, tag: string): string | undefined {
		if (field === 'name') return projectStore.config.name;
		const code = projectStore.config.country?.code;
		if (field === 'country' && code) {
			return new Intl.DisplayNames([tag], { type: 'region' }).of(code);
		}
	}

	type TextField = {
		value: string | null | undefined;
		set: (value: string) => void;
		help?: string;
		/** Its height, for a field of more than one line. */
		rows?: number;
		disabled?: boolean;
		required?: boolean;
		lang?: string;
		placeholder?: string;
	};

	function setText(tag: string, field: ReportTextField, value: string): void {
		languagesCfg()[tag] ??= {};
		const text = languagesCfg()[tag];
		if (value === '') delete text[field];
		else text[field] = value;
	}

	// The upload field keeps its own state; a removal remounts it empty.
	let removals = $state({ cover_image: 0, introduction_image: 0, administrative: 0, urban: 0 });
	const basename = (path: string) => path.split('/').pop() ?? path;

	function removePhoto(which: Photo): void {
		const removed = $state.snapshot(reporting()[which]);
		const put = (image: typeof removed) => {
			reporting()[which] = image;
			removals[which] += 1;
		};
		put(null);
		offerUndo(m.report_settings_photo_removed(), () => put(removed));
	}

	function setPhoto(which: Photo, path: string): void {
		withdrawUndo();
		const before = reporting()[which];
		reporting()[which] = {
			path,
			credit: before?.credit ?? '',
			description: before?.description ?? ''
		};
	}

	function removeLayer(kind: BoundaryLayerKind): void {
		const removed = $state.snapshot(reporting().boundary_layers?.[kind]);
		delete reporting().boundary_layers?.[kind];
		removals[kind] += 1;
		offerUndo(m.report_settings_layer_removed(), () => {
			reporting().boundary_layers ??= {};
			reporting().boundary_layers![kind] = removed;
			removals[kind] += 1;
		});
	}

	function setLayer(kind: BoundaryLayerKind, path: string, filename: string): void {
		withdrawUndo();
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

{#snippet textField(id: string, label: string, { value, set, help, ...attrs }: TextField)}
	{@const Field = attrs.rows ? Textarea : Input}
	<div class="space-y-1.5">
		<Label for={id}>{label}</Label>
		<Field
			{id}
			aria-describedby={help ? `${id}-hint` : undefined}
			value={value ?? ''}
			oninput={(e: Event & { currentTarget: HTMLInputElement | HTMLTextAreaElement }) =>
				set(e.currentTarget.value)}
			{...attrs}
		/>
		{#if help}{@render hint(`${id}-hint`, help)}{/if}
	</div>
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
			{@render textField(`report-${which}-credit`, m.report_settings_photo_credit(), {
				value: image?.credit,
				set: (value) => (reporting()[which]!.credit = value),
				help: m.report_settings_photo_credit_hint(),
				disabled: !image
			})}
			{@render textField(`report-${which}-description`, m.report_settings_photo_description(), {
				value: image?.description,
				set: (value) => (reporting()[which]!.description = value),
				help: m.report_settings_photo_description_hint(),
				disabled: !image
			})}
		</div>
		{#if image}
			<Button variant="ghost" size="sm" onclick={() => removePhoto(which)}>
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
				{@render textField(`report-${kind}-source`, m.report_settings_layer_source(), {
					value: current.source,
					set: (value) => (current.source = value),
					required: true
				})}
				{@render textField(`report-${kind}-where`, m.report_settings_layer_filter(), {
					value: current.where,
					set: (value) => (current.where = value || null),
					help: m.report_settings_layer_filter_hint()
				})}
			</div>
			{@render textField(`report-${kind}-citation`, m.report_settings_layer_citation(), {
				value: current.citation,
				set: (value) => (current.citation = value),
				rows: 2
			})}
			<Button variant="ghost" size="sm" onclick={() => removeLayer(kind)}>
				{m.report_settings_layer_remove()}
			</Button>
		{/if}
	</div>
{/snippet}

<ConfigSection title={m.report_settings_title()} description={m.report_settings_description()}>
	<div class="max-w-2xl space-y-6">
		<Card as="div" class="flex items-start gap-3 space-y-0">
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
		</Card>

		<fieldset disabled={!enabled} class="space-y-6 disabled:opacity-60">
			<Card as="div" class="space-y-3">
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
			</Card>

			<Card as="div">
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
				{#each TEXT as [field, label, help, rows] (field)}
					{@render textField(`report-text-${field}`, label(), {
						value: languages[editingTag]?.[field],
						set: (value) => setText(editingTag, field, value),
						help: help(),
						rows,
						lang: editingTag,
						placeholder: placeholder(field, editingTag)
					})}
				{/each}
			</Card>

			<Card as="div" class="space-y-5">
				<h2 class="text-sm font-semibold tracking-wide">{m.report_settings_photos()}</h2>
				{@render hint('report-photos-hint', m.report_settings_photos_hint())}
				{@render photo('cover_image', m.report_settings_cover())}
				{@render photo('introduction_image', m.report_settings_introduction())}
			</Card>

			<Card as="div">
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
				{@render textField('report-doi', m.report_settings_doi(), {
					value: saved?.doi,
					set: (value) => (reporting().doi = value || null),
					help: m.report_settings_doi_hint()
				})}
				{@render textField('report-authors', m.report_settings_authors(), {
					value: authors,
					set: setAuthors,
					help: m.report_settings_authors_hint(),
					rows: 3
				})}
			</Card>

			<Card as="div" class="space-y-5">
				<h2 class="text-sm font-semibold tracking-wide">{m.report_settings_map()}</h2>
				{@render hint('report-map-hint', m.report_settings_map_hint())}
				{@render textField('report-boundary-citation', m.report_settings_boundary_citation(), {
					value: saved?.boundary_citation,
					set: (value) => (reporting().boundary_citation = value),
					help: m.report_settings_boundary_citation_hint(),
					rows: 2
				})}
				{@render layer('administrative', m.report_settings_layer_administrative())}
				{@render layer('urban', m.report_settings_layer_urban())}
			</Card>
		</fieldset>
	</div>
</ConfigSection>
