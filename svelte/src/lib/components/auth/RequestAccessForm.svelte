<script lang="ts">
	import { api } from '#lib/api/client.js';
	import { settled } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { around } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';

	// "May I have an account?" — the one form here that anybody may submit.
	//
	// The server answers the same 202 to every outcome (stored, already queued,
	// honeypot, queue full), so this component must not invent distinctions it
	// was not told. Whatever happens, the user is thanked once.

	let email = $state('');
	let note = $state('');
	// Honeypot: hidden from people, filled by bots. Named plausibly on purpose —
	// anything reading the markup would skip a field called `honeypot`.
	let company = $state('');
	let busy = $state(false);
	let submitted = $state(false);
	let error = $state<string | null>(null);

	const [noteBefore, noteAfter] = around((optional) => m.request_access_note({ optional }));
	// Article 13: what happens to the address is said where it is asked for,
	// to someone who has no account and so no other way to have read it.
	const [noticeBefore, noticeAfter] = around((notice) => m.request_access_privacy({ notice }));

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		busy = true;
		const { error: err, response } = await settled(
			api.POST('/api/v1/auth/access-requests', {
				body: { email, note: note.trim() || null, company: company || null }
			})
		);
		busy = false;
		if (err) {
			// 429 is the only failure a normal person meets here, and it is the
			// one worth wording carefully: it is about volume, not about them.
			error = response?.status === 429 ? m.auth_too_many_requests() : m.request_access_failed();
			return;
		}
		submitted = true;
	}
</script>

{#if submitted}
	<InlineMessage
		variant="success"
		title={m.request_access_sent()}
		description={m.request_access_sent_body()}
	/>
{:else}
	<form class="space-y-4" onsubmit={submit}>
		<div class="space-y-2">
			<Label for="request-email">{m.request_access_email()}</Label>
			<Input
				id="request-email"
				type="email"
				bind:value={email}
				autocomplete="email"
				maxlength={320}
				required
			/>
		</div>
		<div class="space-y-2">
			<Label for="request-note">
				{noteBefore}<span class="text-muted-foreground">
					{m.request_access_optional()}
				</span>{noteAfter}
			</Label>
			<Textarea
				id="request-note"
				bind:value={note}
				maxlength={1000}
				rows={3}
				placeholder={m.request_access_note_placeholder()}
			/>
		</div>

		<!-- Hidden from people, not from bots. `aria-hidden` + `tabindex="-1"`
			 keeps it out of the keyboard order and off screen readers, so nobody
			 using assistive technology can fill it by accident and be silently
			 discarded. -->
		<div class="hidden" aria-hidden="true">
			<label for="request-company">{m.signup_honeypot()}</label>
			<input id="request-company" bind:value={company} tabindex="-1" autocomplete="off" />
		</div>

		<p class="text-muted-foreground text-xs">
			{noticeBefore}<a href="/privacy" class="text-foreground underline underline-offset-4">
				{m.privacy_notice_link()}
			</a>{noticeAfter}
		</p>

		{#if error}
			<InlineMessage variant="error" title={error} />
		{/if}

		<Button type="submit" class="w-full" disabled={busy}>
			{busy ? m.auth_sending() : m.request_access_submit()}
		</Button>
	</form>
{/if}
