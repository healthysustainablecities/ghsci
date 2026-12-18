<script lang="ts">
	// Confirm an account created on /login (spec §5). Like /invite, the token
	// rides in the URL FRAGMENT and is stripped at once. Unlike /invite there is
	// NO request on load: mail scanners that open links must not consume it —
	// only the button POSTs.
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { api } from '#lib/api/client.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';

	const INVALID =
		'This link has expired or was already used. If you already confirmed, sign in with your email and password. Otherwise, create your account again.';

	const match = /token=([^&]+)/.exec(window.location.hash);
	const token = match ? decodeURIComponent(match[1]) : null;
	history.replaceState(null, '', window.location.pathname + window.location.search);

	let failed = $state(token === null);
	let error = $state<string | null>(null);
	let busy = $state(false);

	async function confirm() {
		error = null;
		busy = true;
		const { data, response } = await api.POST('/api/v1/auth/signup/confirm', {
			body: { token: token as string }
		});
		busy = false;
		if (!data) {
			if (response?.status === 404) failed = true;
			else error = 'Could not confirm your account. Please try again.';
			return;
		}
		authStore.setUser(data);
		toast.success('Welcome to GHSCI', {
			description: `Your account is ready. You're signed in as ${data.email}.`
		});
		await goto(data.mfa_required ? '/login' : '/');
	}
</script>

<svelte:head><title>{m.signup_confirm_page_title()}</title></svelte:head>

<div class="mx-auto w-full max-w-sm space-y-6">
	{#if failed}
		<InlineMessage variant="error" title={INVALID} />
		<p class="text-sm">
			<a class="underline" href="/login">{m.signup_sign_in()}</a>
			·
			<a class="underline" href="/login?tab=create-account">{m.signup_submit()}</a>
		</p>
	{:else}
		<div class="space-y-1">
			<h1 class="text-xl font-semibold">{m.signup_confirm_title()}</h1>
			<p class="text-muted-foreground text-sm">
				{m.signup_confirm_body()}
			</p>
		</div>
		{#if error}
			<InlineMessage variant="error" title={error} />
		{/if}
		<Button class="w-full" disabled={busy} onclick={confirm}>{m.signup_confirm_button()}</Button>
	{/if}
</div>
