<script lang="ts">
	// Password login, then the §4.9 TOTP challenge for administrators. Errors
	// render in-page — the 401 middleware excludes /auth/* so a wrong password
	// does not bounce us away mid-attempt.
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api } from '$lib/api/client';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import ProviderButtons from '$lib/components/auth/ProviderButtons.svelte';
	import RequestAccessForm from '$lib/components/auth/RequestAccessForm.svelte';
	import TemplateShowcase from '$lib/components/auth/TemplateShowcase.svelte';
	import { encode } from 'uqr';

	let email = $state('');
	let password = $state('');
	let code = $state('');
	let recoveryCode = $state('');
	let useRecovery = $state(false);
	let step = $state<'password' | 'totp'>('password');
	let error = $state<string | null>(null);
	let busy = $state(false);

	// Enrollment material, shown exactly once when this administrator has no
	// authenticator yet (§4.9). `null` means "already enrolled — just verify".
	let enrollSecret = $state<string | null>(null);
	let enrollQr = $state<{ size: number; data: boolean[][] } | null>(null);
	let recoveryCodes = $state<string[]>([]);

	// The landing page has two jobs: sign in the people who have an account, and
	// tell everybody else what this is and how to get one. `panel` is which of
	// the two the visitor is looking at.
	let panel = $state<'sign-in' | 'request-access'>('sign-in');

	// Arriving already mid-challenge — e.g. straight from accepting an invite,
	// which leaves a pending_mfa session in the cookie jar. Skip the password
	// step rather than making the user retype what they just set.
	onMount(() => {
		if (authStore.phase === 'pending_mfa') void beginTotp();
	});

	/** Entering the TOTP step: try to enroll. 200 = this admin has no
	 *  authenticator yet, so show the secret + recovery codes; 409 = already
	 *  confirmed, so go straight to code entry. */
	async function beginTotp() {
		step = 'totp';
		const { data, response } = await api.POST('/api/v1/auth/totp/enroll');
		if (response.status === 200 && data) {
			// The provisioning URI carries the shared secret; surfacing it as text
			// (rather than pulling in a QR dependency) keeps this to zero new
			// packages — every authenticator app accepts manual entry.
			enrollSecret = new URL(data.provisioning_uri).searchParams.get('secret');
			// Scanning is the flow every authenticator app is built around;
			// typing a 32-character base32 key by hand is the fallback, not the
			// instruction. Rendered from the SAME provisioning URI the server
			// issued, in the browser — the secret is never sent anywhere to be
			// turned into an image.
			enrollQr = encode(data.provisioning_uri, { border: 2 });
			recoveryCodes = data.recovery_codes;
		}
	}

	function nextTarget(): string {
		const next = page.url.searchParams.get('next');
		return next && next.startsWith('/') && !next.startsWith('//') ? next : '/';
	}

	async function submitPassword(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/auth/login', {
			body: { email, password }
		});
		busy = false;
		if (err || !data) {
			error = 'Incorrect email or password.';
			return;
		}
		authStore.setUser(data);
		if (data.mfa_required) {
			await beginTotp();
			return;
		}
		await goto(nextTarget());
	}

	async function submitTotp(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/auth/totp/verify', {
			body: useRecovery ? { recovery_code: recoveryCode } : { code }
		});
		busy = false;
		if (err || !data) {
			error = useRecovery ? 'Invalid recovery code.' : 'Invalid authentication code.';
			return;
		}
		authStore.setUser(data);
		await goto(nextTarget());
	}
</script>

<div class="mx-auto grid w-full max-w-5xl gap-8 lg:grid-cols-[minmax(0,1fr)_21rem] lg:items-start">
	<!-- What this is, and what it would produce. A logged-out visitor can read
		 the whole of this side and inspect a template; running one is what needs
		 an account. -->
	<section class="space-y-5">
		<div class="space-y-2">
			<h1
				class="bg-gradient-to-r from-emerald-400 via-teal-500 to-indigo-500 bg-clip-text text-3xl font-black tracking-tight text-transparent"
			>
				GHSCI
			</h1>
			<p class="text-base font-medium">Global Healthy &amp; Sustainable City Indicators</p>
			<p class="text-muted-foreground max-w-prose text-sm leading-relaxed">
				Measure walkability, transit access and population exposure for a city, from published
				boundaries, open population rasters and GTFS feeds. Projects are private to the account that
				creates them.
			</p>
		</div>

		<div class="border-primary/30 bg-primary/[0.04] rounded-xl border px-4 py-3">
			<p class="text-sm font-medium">This deployment is invitation-only</p>
			<p class="text-muted-foreground mt-0.5 text-sm">
				You need an account to run an analysis. If you do not have one, you can ask for access — an
				administrator reviews every request.
			</p>
		</div>

		<TemplateShowcase />
	</section>

	<!-- First on a phone, second on a wide screen. Stacked, the pitch is a long
		 scroll, and somebody who already has an account should not have to read
		 it to find the form. `order-first` only until the grid kicks in. -->
	<section
		class="bg-card order-first space-y-5 rounded-2xl border p-5 shadow-sm lg:order-none lg:sticky lg:top-6"
	>
		{#if step === 'password'}
			<div class="flex gap-1 text-sm" role="tablist" aria-label="Sign in or request access">
				<button
					type="button"
					role="tab"
					aria-selected={panel === 'sign-in'}
					class={panel === 'sign-in'
						? 'bg-muted rounded-md px-3 py-1.5 font-medium'
						: 'text-muted-foreground hover:text-foreground rounded-md px-3 py-1.5'}
					onclick={() => (panel = 'sign-in')}
				>
					Sign in
				</button>
				<button
					type="button"
					role="tab"
					aria-selected={panel === 'request-access'}
					class={panel === 'request-access'
						? 'bg-muted rounded-md px-3 py-1.5 font-medium'
						: 'text-muted-foreground hover:text-foreground rounded-md px-3 py-1.5'}
					onclick={() => (panel = 'request-access')}
				>
					Request access
				</button>
			</div>
		{/if}

		{#if error}
			<InlineMessage variant="error" title={error} />
		{/if}

		{#if step === 'password' && panel === 'request-access'}
			<RequestAccessForm />
		{:else if step === 'password'}
			<form class="space-y-4" onsubmit={submitPassword}>
				<div class="space-y-2">
					<Label for="email">Email</Label>
					<Input id="email" type="email" bind:value={email} autocomplete="username" required />
				</div>
				<div class="space-y-2">
					<Label for="password">Password</Label>
					<Input
						id="password"
						type="password"
						bind:value={password}
						autocomplete="current-password"
						required
					/>
				</div>
				<Button type="submit" class="w-full" disabled={busy}>Sign in</Button>
			</form>
			<ProviderButtons next={nextTarget()} />
		{:else}
			{#if enrollSecret}
				<!-- First sign-in for this administrator: the authenticator secret and
				 recovery codes are shown exactly once (§4.9). -->
				<div class="space-y-3 rounded-md border p-3">
					<p class="text-sm font-medium">Set up your authenticator</p>
					<p class="text-muted-foreground text-xs">
						Scan this with your authenticator app (1Password, Apple Passwords, Bitwarden, Google
						Authenticator…), then enter the 6-digit code it shows.
					</p>
					{#if enrollQr}
						<!-- Drawn from uqr's module matrix rather than its SVG string, so
					     there is no `{@html}` here to justify. Always black on white,
					     never themed: a QR needs real contrast in the light the camera
					     sees, and a dark-mode inversion is a scan that silently fails. -->
						<svg
							class="mx-auto block h-40 w-40 rounded bg-white p-2"
							viewBox="0 0 {enrollQr.size} {enrollQr.size}"
							role="img"
							aria-label="Authenticator setup QR code"
						>
							{#each enrollQr.data as row, y (y)}
								{#each row as filled, x (x)}
									{#if filled}
										<rect {x} {y} width="1" height="1" fill="#000" />
									{/if}
								{/each}
							{/each}
						</svg>
					{/if}
					<details class="text-xs">
						<summary class="text-muted-foreground cursor-pointer">
							Can't scan? Enter this key by hand
						</summary>
						<code class="bg-muted mt-2 block rounded px-2 py-1 font-mono text-xs break-all">
							{enrollSecret}
						</code>
					</details>
					{#if recoveryCodes.length}
						<p class="text-xs font-medium">Recovery codes — save these now, shown once:</p>
						<code class="bg-muted block rounded px-2 py-1 font-mono text-xs break-all">
							{recoveryCodes.join('  ')}
						</code>
					{/if}
				</div>
			{/if}
			<form class="space-y-4" onsubmit={submitTotp}>
				{#if useRecovery}
					<div class="space-y-2">
						<Label for="recovery">Recovery code</Label>
						<Input id="recovery" bind:value={recoveryCode} autocomplete="one-time-code" required />
					</div>
				{:else}
					<div class="space-y-2">
						<Label for="code">Authentication code</Label>
						<Input
							id="code"
							inputmode="numeric"
							bind:value={code}
							autocomplete="one-time-code"
							required
						/>
					</div>
				{/if}
				<Button type="submit" class="w-full" disabled={busy}>Verify</Button>
				<button
					type="button"
					class="text-muted-foreground hover:text-foreground text-xs underline"
					onclick={() => {
						useRecovery = !useRecovery;
						error = null;
					}}
				>
					{useRecovery ? 'Use an authenticator code' : 'Use a recovery code instead'}
				</button>
			</form>
		{/if}
	</section>
</div>
