<script lang="ts">
	// The signed-in user's menu (21_MULTI_USER.md §9.3): identity, an admin link
	// for administrators, and sign-out. Shown only when authenticated — in
	// `disabled`-mode deployments the auth store stays anonymous and this renders
	// nothing, so the legacy shared UI is unchanged.
	import { DropdownMenu } from 'bits-ui';
	import { goto } from '$app/navigation';
	import { CircleUser, LogOut, ShieldCheck } from '@lucide/svelte';
	import { api } from '$lib/api/client';
	import { authStore } from '$lib/stores/auth.svelte';

	async function signOut() {
		await api.POST('/api/v1/auth/logout', {});
		authStore.clear();
		await goto('/login');
	}
</script>

{#if authStore.phase === 'authenticated' && authStore.user}
	<DropdownMenu.Root>
		<DropdownMenu.Trigger
			aria-label="Account"
			title={authStore.user.email}
			class="text-muted-foreground hover:bg-muted hover:text-foreground inline-flex size-7 items-center justify-center rounded-md"
		>
			<CircleUser class="size-4" />
		</DropdownMenu.Trigger>
		<DropdownMenu.Portal>
			<DropdownMenu.Content
				align="end"
				sideOffset={6}
				class="bg-popover text-popover-foreground z-50 min-w-[14rem] rounded-lg border p-1 shadow-md outline-none"
			>
				<div class="text-muted-foreground px-2 py-1.5 text-xs">
					<div class="text-foreground truncate font-medium">{authStore.user.email}</div>
					<div class="capitalize">{authStore.user.role}</div>
				</div>
				<DropdownMenu.Separator class="bg-border my-1 h-px" />
				{#if authStore.isAdmin}
					<DropdownMenu.Item
						onSelect={() => goto('/admin')}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
					>
						<ShieldCheck class="size-3.5" />
						<span>Administration</span>
					</DropdownMenu.Item>
				{/if}
				<DropdownMenu.Item
					onSelect={signOut}
					class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
				>
					<LogOut class="size-3.5" />
					<span>Sign out</span>
				</DropdownMenu.Item>
			</DropdownMenu.Content>
		</DropdownMenu.Portal>
	</DropdownMenu.Root>
{/if}
