<script lang="ts">
	import { page } from '$app/state';
	import UserDetail from '#lib/components/admin/UserDetail.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.admin_user_page() })}</title>
</svelte:head>

<UserDetail userId={page.params.user_id ?? ''} />
