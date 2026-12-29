<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { projectStore, type ProjectDraftConfig } from '#lib/stores/project.svelte.js';
	import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
	import { settingsHref } from '#lib/nav/paths.js';
	import { configSchemaQuery } from '#lib/api/queries.js';
	import { api } from '#lib/api/client.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { problems } from '#lib/settings/draft.svelte.js';
	import { settingForPath, settingLink, settingOf } from '#lib/settings/registry.js';
	import { unknownKeys, type JsonSchema } from '#lib/settings/schema.js';
	import SectionPage from '#lib/components/settings/SectionPage.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { StatusPill } from '#lib/components/ui/status-pill/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { FileDropzone } from '#lib/components/ui/file-dropzone/index.js';
	import {
		YamlEditor,
		type YamlResult,
		type YamlIssue
	} from '#lib/components/ui/yaml-editor/index.js';
	import { saveFile } from '#lib/saveFile.js';
	import * as m from '#lib/paraglide/messages.js';

	// Edit the whole project draft as YAML — a view over the SAME draft the forms
	// edit (single source of truth). On a valid parse the editor writes the parsed
	// object to `projectStore.config`; the store's existing autosave persists it,
	// so the form sections reflect YAML edits and vice-versa. Client validation is
	// advisory; `Validate` (and apply) run the authoritative server check.

	const schema = configSchemaQuery();

	// The server-rendered ANNOTATED YAML (blank-line section spacing + the single
	// comment catalog); null while it is on its way. The annotate endpoint renders the
	// CURRENT config, so what you see == what you download — no draft-lag. When it
	// cannot be had, a plain dump: JSON is valid YAML 1.2, so it is editable too.
	let editorValue = $state<string | null>(null);

	async function fetchAnnotated(): Promise<string> {
		const { data, error } = await api.POST('/api/v1/config/annotate', {
			body: projectStore.config,
			parseAs: 'text'
		});
		if (error || data == null) throw new Error(problemMessage(error));
		return data as string;
	}

	onMount(async () => {
		try {
			const text = await fetchAnnotated();
			editorValue ??= text; // Unless a file was uploaded meanwhile.
		} catch {
			editorValue ??= JSON.stringify(projectStore.config, null, 2);
		}
	});

	// Kept with what the pages could not save, so that leaving asks first.
	const parseError = $derived(problems.get('file'));
	const say = (said: string | null) =>
		said ? problems.set('file', said) : problems.delete('file');
	let schemaErrors = $state.raw<YamlIssue[]>([]);
	let serverResult = $state.raw<{ ok: boolean; message: string } | null>(null);
	let uploadError = $state<string | null>(null);
	let downloading = $state(false);
	let validating = $state(false);

	// Order-insensitive JSON, so re-rendering the same config in a different key
	// order (the annotate endpoint emits model order) isn't seen as a change.
	function canonicalJson(v: unknown): string {
		return JSON.stringify(v, (_key, val) =>
			val && typeof val === 'object' && !Array.isArray(val)
				? Object.fromEntries(Object.entries(val).sort(([a], [b]) => a.localeCompare(b)))
				: val
		);
	}

	// What the document must keep for the pages to read it: a mapping whose sections
	// are mappings. `sources:` with nothing under it is YAML for null, and every page
	// reads `config.sources.population` without asking.
	const isSection = (v: unknown): v is Record<string, unknown> =>
		!!v && typeof v === 'object' && !Array.isArray(v);
	function structureProblem(value: unknown): string | null {
		if (value == null) return null; // an empty editor: nothing to write
		if (!isSection(value)) return m.config_not_a_project();
		const sections = Object.entries(defaultProjectDraft()).filter(([, held]) => isSection(held));
		const emptied = sections.find(([key]) => key in value && !isSection(value[key]));
		return emptied ? m.config_section_emptied({ section: emptied[0] }) : null;
	}

	// Apply parsed edits to the draft, debounced (the store's autosave debounces
	// the network write; this just throttles the per-keystroke reassignment).
	let applyTimer: ReturnType<typeof setTimeout> | undefined;
	let typed: ProjectDraftConfig | null = null;
	function applyTyped(): void {
		clearTimeout(applyTimer);
		const value = typed;
		typed = null;
		// Only write when the content actually differs — skips the spurious
		// autosave from re-rendering the same config on mount (key-order only).
		if (value && canonicalJson(value) !== canonicalJson(projectStore.config)) {
			projectStore.config = value;
		}
	}
	const forget = projectStore.holdBack(applyTyped);
	onDestroy(() => {
		forget();
		applyTyped();
		say(null);
	});
	function onEditorChange(result: YamlResult & { text: string }): void {
		editorValue = result.text; // So that the same file, loaded again, replaces the edits.
		serverResult = null;
		if (result.parseError) {
			say(result.errors[0]?.message ?? m.config_invalid_yaml());
			return; // never write un-parseable text into the draft
		}
		clearTimeout(applyTimer);
		typed = null;
		const problem = structureProblem(result.value);
		say(problem);
		if (problem || !isSection(result.value)) return;
		schemaErrors = result.errors; // advisory — the draft is permissive
		// A section left out comes back as its default, as it does when the draft is read.
		typed = { ...defaultProjectDraft(), ...result.value } as ProjectDraftConfig;
		applyTimer = setTimeout(applyTyped, 300);
	}

	async function download(): Promise<void> {
		applyTyped();
		downloading = true;
		try {
			const yamlText = await fetchAnnotated(); // same render the editor shows
			saveFile(
				new Blob([yamlText], { type: 'application/yaml' }),
				`${projectStore.config.codename || 'project'}.yaml`
			);
		} catch (e) {
			serverResult = {
				ok: false,
				message: e instanceof Error ? e.message : m.config_download_failed()
			};
		} finally {
			downloading = false;
		}
	}

	// Its text goes through the editor, which writes it to the draft.
	let loaded = $state<string | null>(null);
	async function readFile(file: File): Promise<void> {
		uploadError = null;
		try {
			loaded = await file.text();
		} catch {
			uploadError = m.config_read_failed();
		}
	}

	async function validateOnServer(): Promise<void> {
		applyTyped();
		validating = true;
		serverResult = null;
		const { error } = await settled(
			api.POST('/api/v1/config/validate', { body: projectStore.config })
		);
		serverResult = error
			? { ok: false, message: problemMessage(error) }
			: { ok: true, message: m.config_valid() };
		validating = false;
	}

	/** The settings to correct, by name. */
	const wrong = $derived(
		[...new Set(schemaErrors.map(({ path }) => settingForPath(path)))].filter((id) => id !== null)
	);

	/** Names no setting has, which a run leaves out: misspelt, or of a setting since removed. */
	const ignored = $derived(
		schema.data ? unknownKeys(schema.data as JsonSchema, projectStore.config) : []
	);

	const status = $derived.by(() => {
		if (parseError) return { variant: 'error', label: m.config_invalid_yaml() } as const;
		if (wrong.length)
			return {
				variant: 'pending',
				label: m.config_sections_to_complete({ count: wrong.length })
			} as const;
		if (ignored.length) return { variant: 'pending', label: m.config_unknown() } as const;
		// Client-advisory only (cfworker over the served schema). It catches missing
		// required fields + union branches, but not Pydantic's cross-field
		// validators — so it says "no issues found", not "valid". The Validate
		// button (and apply) are the authoritative completeness check.
		return { variant: 'saved', label: m.config_no_issues() } as const;
	});
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.project_file_title() })}</title>
</svelte:head>

<SectionPage
	wide
	title={m.project_file_title()}
	back={{ href: settingsHref(projectStore.id, 'project'), label: m.settings_page_project() }}
>
	<div class="flex flex-wrap items-center gap-3">
		<Button variant="outline" onclick={download} disabled={downloading} loading={downloading}>
			{downloading ? m.config_preparing() : m.config_download()}
		</Button>
		<Button
			variant="outline"
			onclick={validateOnServer}
			disabled={validating || !!parseError}
			loading={validating}
		>
			{validating ? m.config_validating() : m.config_validate()}
		</Button>
		<StatusPill variant={status.variant} label={status.label} />
	</div>

	{#if schema.error}
		<p class="text-muted-foreground text-sm">{m.config_schema_unavailable()}</p>
	{/if}

	{#if editorValue === null}
		<Skeleton class="h-[420px] w-full rounded-lg" />
	{:else}
		<YamlEditor
			value={editorValue}
			schema={schema.data}
			label={m.config_editor_label()}
			onchange={onEditorChange}
		/>
	{/if}

	<FieldError message={parseError} />

	{#if wrong.length}
		<p class="text-sm">
			{m.config_to_finish()}
			{#each wrong as id, index (id)}{index ? ', ' : ' '}<a
					href={settingLink(projectStore.id, id)}
					class="text-primary underline"
				>
					{settingOf(id).label()}
				</a>{/each}
		</p>
	{/if}

	{#if ignored.length}
		<InlineMessage
			variant="warning"
			title={m.config_unknown_title({ names: ignored.join(', ') })}
			description={m.config_unknown_hint()}
		/>
	{/if}

	{#if serverResult}
		<InlineMessage variant={serverResult.ok ? 'success' : 'error'} title={serverResult.message} />
	{/if}

	<Field label={m.project_file_load()} hint={m.project_file_load_hint()}>
		{#snippet children(field)}
			<FileDropzone {...field} accept=".yaml,.yml" error={uploadError} onselect={readFile} />
		{/snippet}
	</Field>
</SectionPage>

<ConfirmDialog
	bind:open={() => loaded !== null, (open) => !open && (loaded = null)}
	title={m.project_file_load_title()}
	description={m.project_file_load_hint()}
	confirmLabel={m.project_file_load_confirm()}
	onconfirm={() => (editorValue = loaded)}
/>
