<script lang="ts">
	// Confirm an account created on /login (spec §5). Like /invite, the token
	// rides in the URL FRAGMENT and is stripped at once. Unlike /invite there is
	// NO request on load: mail scanners that open links must not consume it —
	// only the button POSTs. The password chosen at sign-up is asked again
	// (owner decision 2026-12-18): knowing an approved address must not be
	// enough to plant an account. A wrong one does not use up the link.
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { api } from '#lib/api/client.js';
	import { settled } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { PasswordInput } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';

	const INVALID =
		'This link has expired or was already used. If you already confirmed, sign in with your email and password. Otherwise, create your account again.';
	// The server answers a wrong password and a dead link alike (one 404).
	const REFUSED =
		"The password doesn't match the one you chose, or this link has expired or was already used. If you already confirmed, sign in with your email and password. Otherwise, create your account again.";

	const match = /token=([^&]+)/.exec(window.location.hash);
	const token = match ? decodeURIComponent(match[1]) : null;
	history.replaceState(null, '', window.location.pathname + window.location.search);

	let password = $state('');
	let error = $state<string | null>(null);
	let refused = $state(false);
	let busy = $state(false);

	async function confirm(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		refused = false;
		if (!password) {
			error = 'Enter your password.';
			return;
		}
		busy = true;
		const { data, response } = await settled(
			api.POST('/api/v1/auth/signup/confirm', {
				body: { token: token as string, password }
			})
		);
		busy = false;
		if (!data) {
			if (response?.status === 404) refused = true;
			else if (response?.status === 429)
				error = 'Too many attempts just now. Please try again a little later.';
			else error = 'Could not confirm your account. Please try again.';
			return;
		}
		authStore.setUser(data);
		if (data.mfa_required) {
			// Not signed in yet: the second factor comes first.
			await goto('/login');
			return;
		}
		toast.success('Welcome to GHSCI', {
			description: `Your account is ready. You're signed in as ${data.email}.`
		});
		await goto('/');
	}
</script>

<svelte:head><title>{m.signup_confirm_page_title()}</title></svelte:head>

<div class="mx-auto w-full max-w-sm space-y-6">
	{#if token === null}
		<InlineMessage variant="error" title={INVALID} />
		{@render links()}
	{:else}
		<div class="space-y-1">
			<h1 class="text-xl font-semibold">{m.signup_confirm_title()}</h1>
			<p class="text-muted-foreground text-sm">
				{m.signup_confirm_body()}
			</p>
		</div>
		<form class="space-y-4" onsubmit={confirm} novalidate>
			<div class="space-y-2">
				<Label for="confirm-password">{m.signup_confirm_password()}</Label>
				<PasswordInput
					id="confirm-password"
					bind:value={password}
					autocomplete="current-password"
					required
				/>
			</div>
			{#if refused}
				<InlineMessage variant="error" title={REFUSED} />
				{@render links()}
			{:else if error}
				<InlineMessage variant="error" title={error} />
			{/if}
			<Button type="submit" class="w-full" disabled={busy}>{m.signup_confirm_button()}</Button>
		</form>
	{/if}
</div>

{#snippet links()}
	<p class="text-sm">
		<a class="underline" href="/login">{m.signup_sign_in()}</a>
		·
		<a class="underline" href="/login?tab=create-account">{m.signup_submit()}</a>
	</p>
{/snippet}
