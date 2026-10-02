<script lang="ts">
	import { page } from '$app/state';
	import UserDetail from '#lib/components/admin/UserDetail.svelte';
</script>

<UserDetail userId={page.params.user_id ?? ''} />
