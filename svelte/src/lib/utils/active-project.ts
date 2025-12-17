/**
 * Resolves the active project name by calling the backend helper endpoint.
 * Accepts a fetch implementation so it can be reused in both server and client loads.
 */
export async function resolveActiveProject(fetchFn: typeof fetch): Promise<string | null> {
	try {
		const response = await fetchFn('/api/v1/projects/active');

		if (!response.ok) {
			return null;
		}

		const payload = (await response.json().catch(() => null)) as { message?: string } | null;
		const name = payload?.message?.trim();

		return name ? name : null;
	} catch {
		return null;
	}
}
