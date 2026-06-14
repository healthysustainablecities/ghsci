<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { projectStore, type ProjectDraftConfig } from '$lib/stores/project.svelte';
	import { configSchemaQuery } from '$lib/api/queries';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import { Button } from '$lib/components/ui/button';
	import { StatusPill } from '$lib/components/ui/status-pill';
	import { FileDropzone } from '$lib/components/ui/file-dropzone';
	import {
		YamlEditor,
		toYaml,
		type YamlResult,
		type YamlIssue
	} from '$lib/components/ui/yaml-editor';

	// Edit the whole project draft as YAML — a view over the SAME draft the forms
	// edit (single source of truth). On a valid parse the editor writes the parsed
	// object to `projectStore.config`; the store's existing autosave persists it,
	// so the form sections reflect YAML edits and vice-versa. Client validation is
	// advisory; `Validate` (and apply) run the authoritative server check.

	const schema = configSchemaQuery();

	// Seed instantly with a plain client dump (no network wait), then replace it
	// on mount with the server-rendered ANNOTATED YAML (blank-line section spacing
	// + the single comment catalog). The annotate endpoint renders the CURRENT
	// config, so what you see == what you download — no draft-lag.
	let editorValue = $state(untrack(() => toYaml(projectStore.config)));

	async function fetchAnnotated(): Promise<string> {
		const { data, error } = await api.POST('/api/v1/config/annotate', {
			body: projectStore.config as never,
			parseAs: 'text'
		});
		if (error || data == null) throw new Error(problemMessage(error));
		return data as string;
	}

	onMount(async () => {
		try {
			editorValue = await fetchAnnotated();
		} catch {
			/* keep the instant plain dump if the render endpoint is unreachable */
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

	// Apply parsed edits to the draft, debounced (the store's autosave debounces
	// the network write; this just throttles the per-keystroke reassignment).
	let applyTimer: ReturnType<typeof setTimeout> | undefined;
	function onEditorChange(result: YamlResult & { text: string }): void {
		serverResult = null;
		if (result.parseError) {
			parseError = result.errors[0]?.message ?? 'Invalid YAML';
			return; // never write un-parseable text into the draft
		}
		parseError = null;
		schemaErrors = result.errors; // advisory — the draft is permissive
		const value = result.value;
		clearTimeout(applyTimer);
		applyTimer = setTimeout(() => {
			// Only write when the content actually differs — skips the spurious
			// autosave from re-rendering the same config on mount (key-order only).
			if (
				value &&
				typeof value === 'object' &&
				canonicalJson(value) !== canonicalJson(projectStore.config)
			) {
				projectStore.config = value as ProjectDraftConfig;
			}
		}, 300);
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
			serverResult = { ok: false, message: e instanceof Error ? e.message : 'Download failed' };
		} finally {
			downloading = false;
		}
	}

	async function uploadFile(file: File): Promise<void> {
		uploadError = null;
		try {
			editorValue = await file.text(); // flows through the editor → onchange → draft
		} catch {
			uploadError = 'Could not read the file.';
		}
	}

	async function validateOnServer(): Promise<void> {
		validating = true;
		serverResult = null;
		try {
			const { error } = await api.POST('/api/v1/config/validate', {
				body: projectStore.config as never
			});
			serverResult = error
				? { ok: false, message: problemMessage(error) }
				: { ok: true, message: 'Valid — this config is complete and apply-ready.' };
		} finally {
			validating = false;
		}
	}

	// Group issues by top-level section, so a discriminated-union's many branch
	// errors collapse to one entry (a bounds region with no bbox → one "Region"),
	// then map each to an actionable hint + a link to where to fix it.
	type Guide = { label: string; hint: string; href: string };
	const SECTION_GUIDE: Record<string, Guide> = {
		region: {
			label: 'Region',
			hint: 'Set the study area — a bounding box, a place name, WKT/GeoJSON, or a boundary file.',
			href: '/settings/region'
		},
		country: {
			label: 'Country',
			hint: 'Country is derived from the resolved region where possible; use YAML only for an explicit override.',
			href: '/settings/region'
		},
		metric_crs: {
			label: 'Metric CRS',
			hint: 'Metric CRS is auto-picked from the study area where possible; use YAML only for an explicit override.',
			href: '/settings/config'
		},
		target_year: {
			label: 'Target year',
			hint: 'Set the analysis target year.',
			href: '/settings/general'
		},
		sources: {
			label: 'Sources',
			hint: 'Configure the data sources — the population grid and the OSM extract.',
			href: '/settings/osm'
		},
		general: {
			label: 'Project details',
			hint: 'Fill in the project name and codename.',
			href: '/settings/general'
		}
	};

	const sections = $derived.by(() => {
		const seenKeys: string[] = [];
		const guides: Guide[] = [];
		for (const issue of schemaErrors) {
			const key = issue.path.replace(/^\//, '').split('/')[0] || 'general';
			if (!seenKeys.includes(key)) {
				seenKeys.push(key);
				guides.push(
					SECTION_GUIDE[key] ?? { label: key, hint: 'Needs attention.', href: '/settings/general' }
				);
			}
		}
		return guides;
	});

	const status = $derived.by(() => {
		if (parseError) return { variant: 'error', label: 'Invalid YAML' } as const;
		if (sections.length)
			return {
				variant: 'pending',
				label: `${sections.length} section${sections.length > 1 ? 's' : ''} to complete`
			} as const;
		// Client-advisory only (ajv over the served schema). It catches missing
		// required fields + union branches, but not Pydantic's cross-field
		// validators — so it says "no issues found", not "valid". The Validate
		// button (and apply) are the authoritative completeness check.
		return { variant: 'saved', label: 'No issues found' } as const;
	});
</script>

<ConfigSection
	title="Config (YAML)"
	description="View and edit the whole project configuration as YAML. Edits sync with the form sections; download a documented .yaml for version control, or upload one to load it."
>
	<div class="flex flex-wrap items-center gap-3">
		<Button variant="outline" onclick={download} disabled={downloading}>
			{downloading ? 'Preparing…' : 'Download YAML'}
		</Button>
		<Button variant="outline" onclick={validateOnServer} disabled={validating}>
			{validating ? 'Validating…' : 'Validate'}
		</Button>
		<StatusPill variant={status.variant} label={status.label} />
	</div>

	{#if schema.error}
		<p class="text-muted-foreground text-sm">
			Schema unavailable — editing without inline validation.
		</p>
	{/if}

	<YamlEditor value={editorValue} schema={schema.data} onchange={onEditorChange} />

	{#if parseError}
		<p class="text-destructive text-sm" role="alert">{parseError}</p>
	{/if}

	{#if sections.length}
		<div class="space-y-2 text-sm">
			<p class="font-medium">To finish this project:</p>
			<ul class="space-y-1.5">
				{#each sections as g, i (i)}
					<li class="flex flex-wrap items-baseline gap-x-2">
						<span class="text-foreground font-medium">{g.label}</span>
						<span class="text-muted-foreground">— {g.hint}</span>
						<a href={g.href} class="text-primary hover:underline">Fix →</a>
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
		<p class="text-muted-foreground text-xs font-medium">Replace from a YAML file</p>
		<FileDropzone
			accept=".yaml,.yml"
			hint=".yaml / .yml — replaces the editor contents"
			onselect={uploadFile}
			onreject={(reason) => (uploadError = reason)}
		/>
		{#if uploadError}
			<p class="text-destructive text-sm" role="alert">{uploadError}</p>
		{/if}
	</div>
</ConfigSection>
