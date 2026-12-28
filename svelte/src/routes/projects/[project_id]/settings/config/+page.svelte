<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { projectStore, type ProjectDraftConfig } from '#lib/stores/project.svelte.js';
	import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
	import { projectPath } from '#lib/nav/paths.js';
	import { configSchemaQuery } from '#lib/api/queries.js';
	import { api } from '#lib/api/client.js';
	import { problemMessage } from '#lib/api/submit.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { settingsGuideForConfigPath, type SettingsGuide } from '#lib/settings/readiness.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { StatusPill } from '#lib/components/ui/status-pill/index.js';
	import { FileDropzone } from '#lib/components/ui/file-dropzone/index.js';
	import {
		YamlEditor,
		type YamlResult,
		type YamlIssue
	} from '#lib/components/ui/yaml-editor/index.js';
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

	let parseError = $state<string | null>(null);
	let schemaErrors = $state<YamlIssue[]>([]);
	let serverResult = $state<{ ok: boolean; message: string } | null>(null);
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
	});
	function onEditorChange(result: YamlResult & { text: string }): void {
		serverResult = null;
		if (result.parseError) {
			parseError = result.errors[0]?.message ?? m.config_invalid_yaml();
			return; // never write un-parseable text into the draft
		}
		clearTimeout(applyTimer);
		typed = null;
		parseError = structureProblem(result.value);
		if (parseError || !isSection(result.value)) return;
		schemaErrors = result.errors; // advisory — the draft is permissive
		// A section left out comes back as its default, as it does when the draft is read.
		typed = { ...defaultProjectDraft(), ...result.value } as ProjectDraftConfig;
		applyTimer = setTimeout(applyTyped, 300);
	}

	async function download(): Promise<void> {
		downloading = true;
		try {
			const yamlText = await fetchAnnotated(); // same render the editor shows
			const blob = new Blob([yamlText], { type: 'application/yaml' });
			const url = URL.createObjectURL(blob);
			const anchor = document.createElement('a');
			anchor.href = url;
			anchor.download = `${projectStore.config.codename || 'project'}.yaml`;
			anchor.click();
			URL.revokeObjectURL(url);
		} catch (e) {
			serverResult = {
				ok: false,
				message: e instanceof Error ? e.message : m.config_download_failed()
			};
		} finally {
			downloading = false;
		}
	}

	async function uploadFile(file: File): Promise<void> {
		uploadError = null;
		try {
			editorValue = await file.text(); // flows through the editor → onchange → draft
		} catch {
			uploadError = m.config_read_failed();
		}
	}

	async function validateOnServer(): Promise<void> {
		validating = true;
		serverResult = null;
		try {
			const { error } = await api.POST('/api/v1/config/validate', {
				body: projectStore.config
			});
			serverResult = error
				? { ok: false, message: problemMessage(error) }
				: { ok: true, message: m.config_valid() };
		} finally {
			validating = false;
		}
	}

	const sections = $derived.by(() => {
		const seenKeys: string[] = [];
		const guides: SettingsGuide[] = [];
		for (const issue of schemaErrors) {
			const guide = settingsGuideForConfigPath(issue.path);
			const key = guide.slug;
			if (!seenKeys.includes(key)) {
				seenKeys.push(key);
				guides.push(guide);
			}
		}
		return guides;
	});

	const status = $derived.by(() => {
		if (parseError) return { variant: 'error', label: m.config_invalid_yaml() } as const;
		if (sections.length)
			return {
				variant: 'pending',
				label: m.config_sections_to_complete({ count: sections.length })
			} as const;
		// Client-advisory only (ajv over the served schema). It catches missing
		// required fields + union branches, but not Pydantic's cross-field
		// validators — so it says "no issues found", not "valid". The Validate
		// button (and apply) are the authoritative completeness check.
		return { variant: 'saved', label: m.config_no_issues() } as const;
	});
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.settings_section_config() })}</title>
</svelte:head>

<ConfigSection title={m.settings_section_config()} description={m.config_description()}>
	<div class="flex flex-wrap items-center gap-3">
		<Button variant="outline" onclick={download} disabled={downloading} loading={downloading}>
			{downloading ? m.config_preparing() : m.config_download()}
		</Button>
		<Button variant="outline" onclick={validateOnServer} disabled={validating} loading={validating}>
			{validating ? m.config_validating() : m.config_validate()}
		</Button>
		<StatusPill variant={status.variant} label={status.label} />
	</div>

	{#if schema.error}
		<p class="text-muted-foreground text-sm">
			{m.config_schema_unavailable()}
		</p>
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

	{#if parseError}
		<p class="text-destructive text-sm" role="alert">{parseError}</p>
	{/if}

	{#if sections.length}
		<div class="space-y-2 text-sm">
			<p class="font-medium">{m.config_to_finish()}</p>
			<ul class="space-y-1.5">
				{#each sections as g, i (i)}
					<li class="flex flex-wrap items-baseline gap-x-2">
						<span class="text-foreground font-medium">{g.label}</span>
						<span class="text-muted-foreground">— {g.hint}</span>
						<!-- `g.href` is RELATIVE by contract (readiness.ts) — the consumer scopes
						 it. Raw, the browser resolved it against this page and produced
						 /projects/{id}/settings/settings/region. -->
						<a href={projectPath(projectStore.id, g.href)} class="text-primary hover:underline">
							{m.config_fix()}
						</a>
					</li>
				{/each}
			</ul>
		</div>
	{/if}

	{#if serverResult}
		<p
			class={serverResult.ok ? 'text-sm text-emerald-600' : 'text-destructive text-sm'}
			role="status"
		>
			{serverResult.message}
		</p>
	{/if}

	<div class="space-y-1.5">
		<p class="text-muted-foreground text-xs font-medium">{m.config_replace()}</p>
		<FileDropzone accept=".yaml,.yml" hint={m.config_replace_hint()} onselect={uploadFile} />
		{#if uploadError}
			<p class="text-destructive text-sm" role="alert">{uploadError}</p>
		{/if}
	</div>
</ConfigSection>
