<script module lang="ts">
	/** Addresses from pasted text: split on whitespace, commas and semicolons,
	 *  drop blanks (the server would echo them back as `invalid`), keep order,
	 *  dedupe case-insensitively. */
	export function parseEmails(text: string): string[] {
		const seen: Record<string, true> = {};
		return text.split(/[\s,;]+/).filter((address) => {
			const key = address.toLowerCase();
			if (!address || seen[key]) return false;
			seen[key] = true;
			return true;
		});
	}
</script>

<script lang="ts">
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';

	let { onapproved }: { onapproved?: () => void } = $props();

	type Item = components['schemas']['ApprovalOutcome'];

	// An approval is a member invitation created with no mail: the colleague
	// signs in with Google/GitHub and the verified address does the rest.
	const LABELS: Record<Item['outcome'], string> = {
		approved: 'approved',
		already_member: 'already a member',
		already_approved: 'already approved',
		conflicting_invitation: 'has another pending invitation',
		domain_not_allowed: 'domain not allowed',
		invalid: 'invalid',
		rate_limited: 'rate limited'
	};

	let text = $state('');
	let days = $state(30);
	let busy = $state(false);
	let error = $state<string | null>(null);
	let items = $state.raw<Item[] | null>(null);
	let copied = $state(false);

	const message = $derived(
		`Sign in at ${location.origin} with the email address this message was sent to — with Google, or by creating an account with that address.`
	);
	const summary = $derived.by(() => {
		const counts: Record<string, number> = {};
		for (const item of items ?? []) counts[item.outcome] = (counts[item.outcome] ?? 0) + 1;
		return Object.entries(counts)
			.map(([outcome, n]) => `${n} ${LABELS[outcome as Item['outcome']] ?? outcome}`)
			.join(' · ');
	});
	const invalid = $derived((items ?? []).filter((item) => item.outcome === 'invalid'));
	const emails = $derived(parseEmails(text));
	const count = $derived(emails.length);
	const tooMany = $derived(count > 100);
	const anyLimited = $derived((items ?? []).some((item) => item.outcome === 'rate_limited'));

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		if (!count || tooMany) return;
		error = null;
		busy = true;
		const { data, error: err } = await withRecentMfa(() =>
			api.POST('/api/v1/admin/invites/approvals', {
				body: { emails, expires_in_days: days }
			})
		);
		busy = false;
		if (err || !data) {
			error = problemMessage(err, 'Could not approve those emails.');
			return;
		}
		items = data.items;
		copied = false;
		onapproved?.();
	}

	async function copy() {
		await navigator.clipboard.writeText(message);
		copied = true;
	}
</script>

<section class="space-y-3">
	<h2 class="text-lg font-medium">{m.admin_approve_title()}</h2>
	<p class="text-muted-foreground text-sm">{m.admin_approve_intro()}</p>

	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	<form class="space-y-3" onsubmit={submit}>
		<div class="space-y-2">
			<Label for="approve-emails">{m.admin_approve_emails_label()}</Label>
			<Textarea id="approve-emails" bind:value={text} rows={4} />
		</div>
		<div class="flex flex-wrap items-end gap-3">
			<div class="space-y-2">
				<Label for="approve-days">{m.admin_approve_days_label()}</Label>
				<Input id="approve-days" type="number" min="1" max="30" class="w-28" bind:value={days} />
			</div>
			<Button type="submit" disabled={busy || !count || tooMany}>
				{m.admin_approve_submit()}
			</Button>
		</div>
		{#if tooMany}
			<InlineMessage variant="error" title={m.admin_approve_too_many({ count })} />
		{/if}
	</form>

	<div class="flex flex-wrap items-center gap-3 rounded-md border p-3 text-sm">
		<span>{message}</span>
		<Button type="button" variant="outline" size="sm" onclick={copy}>
			{copied ? 'Copied' : 'Copy'}
		</Button>
	</div>

	{#if items}
		<div class="space-y-2 text-sm" role="status">
			<p>{summary}</p>
			{#if invalid.length}
				<ul class="text-destructive list-disc pl-5">
					{#each invalid as item (item.email)}
						<li>{item.email}</li>
					{/each}
				</ul>
			{/if}
			{#if anyLimited}
				<p class="text-muted-foreground">{m.admin_approve_retry_later()}</p>
			{/if}
		</div>
	{/if}
</section>
