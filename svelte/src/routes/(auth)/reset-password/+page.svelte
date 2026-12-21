<script lang="ts">
	// Forgotten password (21_MULTI_USER.md §4.5). Without a token: ask for the
	// link. With one, from the mail: choose the new password. As on
	// /signup/confirm the token rides in the URL FRAGMENT, is stripped at once,
	// and nothing is requested on load, so mail scanners cannot use the link up.
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { api } from '#lib/api/client.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input, PasswordInput } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';

	let token = $state<string | null>(null);
	let email = $state('');
	let password = $state('');
	let sentTo = $state<string | null>(null);
	let error = $state<string | null>(null);
	let busy = $state(false);

	// Also on `hashchange`: opening the mailed link in the tab that asked for
	// it changes only the fragment, so the page does not load again.
	function readToken() {
		const match = /token=([^&]+)/.exec(window.location.hash);
		if (!match) return;
		history.replaceState(null, '', window.location.pathname + window.location.search);
		token = match[1];
		sentTo = null;
		error = null;
	}

	onMount(() => {
		readToken();
		window.addEventListener('hashchange', readToken);
		return () => window.removeEventListener('hashchange', readToken);
	});

	async function request(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		const address = email.trim();
		if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
			error = m.reset_invalid_email();
			return;
		}
		busy = true;
		const { error: err, response } = await settled(
			api.POST('/api/v1/auth/password-reset', {
				body: { email: address }
			})
		);
		busy = false;
		if (err) {
			error = response?.status === 429 ? m.login_too_many_attempts() : m.reset_failed();
			return;
		}
		sentTo = address;
	}

	async function choose(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		if (password.length < 15) {
			error = m.reset_password_too_short();
			return;
		}
		busy = true;
		const {
			data,
			error: err,
			response
		} = await settled(
			api.POST('/api/v1/auth/password-reset/confirm', {
				body: { token: token as string, password }
			})
		);
		busy = false;
		if (!data) {
			if (response?.status === 404) {
				// Back to the first form: a new link is one step away.
				token = null;
				password = '';
				error = m.reset_link_invalid();
			} else if (response?.status === 429) error = m.login_too_many_attempts();
			else error = problemMessage(err, m.reset_failed());
			return;
		}
		authStore.setUser(data);
		if (data.mfa_required) {
			await goto('/login');
			return;
		}
		toast.success(m.reset_done());
		await goto('/');
	}
</script>

<svelte:head><title>{m.reset_page_title()}</title></svelte:head>

<div class="mx-auto w-full max-w-sm space-y-6">
	{#if sentTo}
		<InlineMessage
			variant="success"
			title={m.signup_check_title()}
			description={m.reset_check_body({ email: sentTo })}
		/>
	{:else if token}
		<h1 class="text-xl font-semibold">{m.reset_choose_title()}</h1>
		<form class="space-y-4" onsubmit={choose} novalidate>
			<div class="space-y-2">
				<Label for="new-password">{m.reset_new_password()}</Label>
				<PasswordInput
					id="new-password"
					bind:value={password}
					autocomplete="new-password"
					required
				/>
				<p class="text-muted-foreground text-xs">{m.signup_password_hint()}</p>
			</div>
			{#if error}
				<InlineMessage variant="error" title={error} />
			{/if}
			<Button type="submit" class="w-full" disabled={busy}>{m.reset_choose_submit()}</Button>
		</form>
	{:else}
		<div class="space-y-1">
			<h1 class="text-xl font-semibold">{m.reset_title()}</h1>
			<p class="text-muted-foreground text-sm">{m.reset_body()}</p>
		</div>
		<form class="space-y-4" onsubmit={request} novalidate>
			<div class="space-y-2">
				<Label for="reset-email">{m.signup_email()}</Label>
				<Input
					id="reset-email"
					type="email"
					bind:value={email}
					autocomplete="username"
					maxlength={320}
					required
				/>
			</div>
			{#if error}
				<InlineMessage variant="error" title={error} />
			{/if}
			<Button type="submit" class="w-full" disabled={busy}>{m.reset_submit()}</Button>
		</form>
	{/if}
	{#if !token}
		<p class="text-sm"><a class="underline" href="/login">{m.reset_back()}</a></p>
	{/if}
</div>
