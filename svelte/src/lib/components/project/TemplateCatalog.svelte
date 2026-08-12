<script lang="ts">
	import { Loader2 } from '@lucide/svelte';
	import { templatesQuery } from '$lib/api/queries';
	import { Button } from '$lib/components/ui/button';
	import { takeTemplateIntent } from '$lib/stores/templateIntent';
	import { LoadingState } from '$lib/components/ui/loading-state';

	// The template catalog: packaged definitions, never project rows. Clicking one
	// creates your private copy immediately — no intermediate "here is what it
	// contains, now confirm" step.
	//
	// That step used to exist, and it was two things at once. As a DESCRIPTION it
	// duplicated `TemplateShowcase`, which already shows the preview, settings and
	// blurb on the login page, before sign-in — so it re-explained the template to
	// the one audience that had already read it. As a GUARD it was aimed at the
	// wrong cost: instantiating starts NO workflow and touches no data. It writes a
	// project row with a draft config. The 45 minutes and 3 GB sit behind a
	// separate confirmation on the project page, and that is the confirmation worth
	// having. A stray click here costs one row and one trash-can click, and the
	// name is editable afterwards in Settings → General.
	//
	// Templates instantiate WITHOUT LIMIT, as templates do. The guard against an
	// accidental second copy is that your existing projects are listed on the same
	// screen, above this catalog — not a rule in the server or a button that
	// changes shape.

	// No `estimated_runtime_minutes` / `estimated_storage_gb` here. They are
	// DECLARED, not measured (`ProjectTemplate` says so), and — more to the point —
	// they describe the wrong click: this one writes a project row and starts no
	// workflow. Quoting "45 minutes, 3 GB" next to it priced the free action and
	// left the expensive one, running the analysis, unpriced. They still appear on
	// `TemplateShowcase`, where an anonymous visitor sizing up the tool has no
	// other signal and they are rendered as approximate.
	type TemplateSummary = {
		id: string;
		version: string;
		name: string;
		config_hash: string;
		//  "Las Palmas de Gran Canaria" names a city, an island and a province.
		//  Country and year say which study this is, in two tokens.
		country_code: string | null;
		target_year: number | null;
	};

	type OwnedProject = { project_id: string; name: string; codename: string };

	let {
		pending = false,
		owned = {},
		deletingTemplateIds = [],
		onInstantiate,
		onOpen
	}: {
		pending?: boolean;
		/** Templates whose previous project is still being deleted. The server
		 *  refuses instantiation until the control-plane mirror row goes, so these
		 *  cards say so and wait rather than handing back a 409. */
		deletingTemplateIds?: string[];
		/** This user's existing project per template id. A template they already
		 *  hold OPENS rather than creates: one project per template per owner is
		 *  enforced by the server, and a card that still said "create" would just
		 *  be a button whose only outcome is a 409. */
		owned?: Record<string, OwnedProject>;
		/** Create a private project from this template. The caller owns navigation,
		 *  cache invalidation and reporting failure. */
		onInstantiate: (input: {
			templateId: string;
			templateVersion: string;
			templateHash: string;
			projectName: string;
			idempotencyKey: string;
		}) => void | Promise<void>;
		onOpen: (projectId: string, identity: { name: string; codename: string }) => void;
	} = $props();

	const query = templatesQuery();
	const templates = $derived((query.data ?? []) as TemplateSummary[]);

	// Which card is mid-flight, so only that one says "Creating…".
	let creatingId = $state<string | null>(null);

	// One key per template, minted on first click and REUSED while this component
	// lives. A retry after a failed or timed-out request therefore resolves to the
	// same project rather than a second one. Success navigates away and unmounts
	// us, so a later deliberate second copy starts from a fresh key — which is
	// what makes unlimited instantiation still work.
	// A plain record, not a Map: nothing reads this in markup — it is consulted
	// inside the click handler and nowhere else — so reactivity would buy
	// nothing, and `svelte/prefer-svelte-reactivity` is right that a mutable Map
	// sitting in a component is a trap waiting for someone to render from it.
	const keys: Record<string, string> = {};

	const deleting = $derived(new Set(deletingTemplateIds));

	// The button's own words are the same on every row ("Create a copy"), so the
	// accessible name has to carry which template it acts on — otherwise a screen
	// reader's button list is N identical entries.
	function actionLabel(template: TemplateSummary) {
		if (deleting.has(template.id)) return `Deleting your copy of ${template.name}`;
		if (creatingId === template.id) return `Creating your copy of ${template.name}`;
		if (owned[template.id]) return `Open your copy of ${template.name}`;
		return `Create a copy of ${template.name}`;
	}

	function activate(template: TemplateSummary) {
		if (deleting.has(template.id)) return;
		const mine = owned[template.id];
		if (mine) {
			onOpen(mine.project_id, { name: mine.name, codename: mine.codename });
			return;
		}
		void create(template);
	}

	async function create(template: TemplateSummary) {
		if (pending) return;
		let key = keys[template.id];
		if (key === undefined) {
			key = crypto.randomUUID();
			keys[template.id] = key;
		}
		creatingId = template.id;
		try {
			await onInstantiate({
				templateId: template.id,
				templateVersion: template.version,
				templateHash: template.config_hash,
				projectName: template.name,
				idempotencyKey: key
			});
		} catch {
			// Swallowed HERE only, and only so a rejecting callback is not also an
			// unhandled rejection in the console. The failure is still reported: the
			// caller owns that, and renders it as the alert above this catalog.
		} finally {
			creatingId = null;
		}
	}

	// "I clicked Run before signing in." Restoring the intent FOCUSES the card and
	// creates nothing — a project materializing on page load, with no click on this
	// page at all, is precisely the stray creation worth refusing. One-shot by
	// construction: `takeTemplateIntent` clears as it reads.
	$effect(() => {
		if (templates.length === 0) return;
		const intent = takeTemplateIntent();
		if (!intent) return;
		// A template that vanished or moved on while they signed in: drop the intent
		// rather than point at something stale.
		const remembered = templates.find(
			(t) => t.id === intent.templateId && t.version === intent.templateVersion
		);
		if (remembered) document.getElementById(`template-${remembered.id}`)?.focus();
	});
</script>

{#if query.isLoading}
	<LoadingState size="inline" message="Loading templates…" />
{:else if templates.length === 0}
	<!-- Nothing to show rather than an error: a deployment may ship no templates. -->
{:else}
	<section class="space-y-2" aria-labelledby="templates-heading">
		<h2 id="templates-heading" class="text-sm font-semibold tracking-tight">
			Or start from a template
		</h2>
		<div class="bg-card text-card-foreground rounded-2xl border px-6 py-3 shadow-sm">
			<ul class="divide-border divide-y">
				{#each templates as template (template.id)}
					<li class="flex items-center justify-between gap-4 py-3">
						<div class="min-w-0">
							<p class="truncate font-medium">{template.name}</p>
							{#if template.country_code || template.target_year}
								<p class="text-muted-foreground truncate text-xs">
									{[template.country_code, template.target_year].filter(Boolean).join(' · ')}
								</p>
							{/if}
						</div>
						<Button
							id="template-{template.id}"
							variant="outline"
							size="sm"
							class="shrink-0"
							disabled={deleting.has(template.id) || (pending && !owned[template.id])}
							aria-busy={creatingId === template.id || deleting.has(template.id)}
							aria-label={actionLabel(template)}
							onclick={() => activate(template)}
						>
							{#if deleting.has(template.id)}
								<Loader2 class="size-4 animate-spin" aria-hidden="true" />
								Deleting your copy…
							{:else if creatingId === template.id}
								<Loader2 class="size-4 animate-spin" aria-hidden="true" />
								Creating…
							{:else if owned[template.id]}
								<!-- Says what the click DOES, not what you own. "You already have
									 one" would be a label the button then contradicts. -->
								Open your copy
							{:else}
								Create a copy
							{/if}
						</Button>
					</li>
				{/each}
			</ul>
		</div>
	</section>
{/if}
