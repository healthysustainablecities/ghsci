import { api } from '$lib/api/client';
import type { components } from '$lib/types/api';

type ProjectSummary = components['schemas']['ProjectSummary'];
type SettingsResponse = components['schemas']['SettingsResponse'];

export async function listProjects(): Promise<{
	data: ProjectSummary[] | null;
	error: string | null;
}> {
	try {
		const res = await api.GET('/api/v1/projects');
		return { data: res.data ?? null, error: (res as any).error?.message ?? null };
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to list projects' };
	}
}

export async function getActiveProject(): Promise<{ name: string | null; error: string | null }> {
	try {
		const res = await api.GET('/api/v1/projects/active');
		const name = res.data?.message ?? null;
		return { name, error: (res as any).error?.message ?? null };
	} catch (e) {
		return { name: null, error: e instanceof Error ? e.message : 'Failed to get active project' };
	}
}

export async function getProjectRegionBounds(projectName: string): Promise<{
	data: components['schemas']['BoundsResponse'] | null;
	error: string | null;
}> {
	try {
		const res = await api.GET('/api/v1/projects/{project_name}/region/bounds', {
			params: { path: { project_name: projectName } }
		});
		return {
			data: res.data ?? null,
			error: (res as any).error?.message ?? null
		};
	} catch (e) {
		return {
			data: null,
			error: e instanceof Error ? e.message : 'Failed to resolve region bounds'
		};
	}
}

export async function getSettings(): Promise<{
	data: SettingsResponse | null;
	error: string | null;
}> {
	try {
		const res = await api.GET('/api/v1/settings');
		return {
			data: (res.data as SettingsResponse) ?? null,
			error: (res as any).error?.message ?? null
		};
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to get settings' };
	}
}

export async function reloadSettings(): Promise<string | null> {
	try {
		const res = await api.POST('/api/v1/settings/reload');
		return (res as any).error?.message ?? null;
	} catch (e) {
		return e instanceof Error ? e.message : 'Failed to reload settings';
	}
}

export async function selectProject(name: string): Promise<string | null> {
	try {
		const res = await api.POST('/api/v1/projects/{project_name}/select', {
			params: { path: { project_name: name } }
		});
		return (res as any).error?.message ?? null;
	} catch (e) {
		return e instanceof Error ? e.message : 'Failed to select project';
	}
}

export async function closeActiveProject(): Promise<string | null> {
	try {
		const res = await api.DELETE('/api/v1/projects/active');
		return (res as any).error?.message ?? null;
	} catch (e) {
		return e instanceof Error ? e.message : 'Failed to close project';
	}
}

export async function deleteProject(name: string): Promise<string | null> {
	try {
		const res = await api.DELETE('/api/v1/projects/{project_name}', {
			params: { path: { project_name: name } }
		});
		return (res as any).error?.message ?? null;
	} catch (e) {
		return e instanceof Error ? e.message : 'Failed to delete project';
	}
}

type ProjectCreateInput = components['schemas']['ProjectCreateInput'];
type ProjectResponse = components['schemas']['ProjectResponse'];

export async function createProject(
	payload: ProjectCreateInput
): Promise<{ data: ProjectResponse | null; error: string | null }> {
	try {
		const res = await api.POST('/api/v1/projects', { body: payload });
		return { data: res.data ?? null, error: (res as any).error?.message ?? null };
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to create project' };
	}
}

export async function uploadProjectFile(
	projectName: string,
	kind: string,
	file: File,
	filename?: string
): Promise<{ data: unknown | null; error: string | null }> {
	try {
		const formData = new FormData();
		formData.append('kind', kind);
		formData.append('file', file);
		if (filename) {
			formData.append('filename', filename);
		}

		// Use fetch directly for FormData to avoid Content-Type header conflicts
		const baseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000';
		const url = `${baseUrl}/api/v1/projects/${encodeURIComponent(projectName)}/files/upload`;

		const response = await fetch(url, {
			method: 'POST',
			body: formData
			// Don't set Content-Type - let browser set it with boundary for multipart/form-data
		});

		if (!response.ok) {
			const errorData = await response.json().catch(() => ({ message: response.statusText }));
			return { data: null, error: errorData.message || `Upload failed: ${response.statusText}` };
		}

		const data = await response.json();
		return { data, error: null };
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to upload file' };
	}
}

export async function updateProjectSettings(
	settings: Record<string, unknown>
): Promise<{ data: unknown | null; error: string | null }> {
	try {
		const res = await api.PUT('/api/v1/settings', { body: settings });

		if (res.error) {
			// openapi-fetch structures errors with a message property
			// For 400/422 responses, the error contains the API error response
			const errorMessage = res.error.message || 'Failed to update settings';
			return { data: null, error: errorMessage };
		}

		return { data: res.data ?? null, error: null };
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to update settings' };
	}
}

export async function getSettingsRaw(): Promise<{
	data: { content: string } | null;
	error: string | null;
}> {
	try {
		const res = await api.GET('/api/v1/settings/raw');
		if (res.error) {
			const errorMessage = res.error.message || 'Failed to get raw settings';
			return { data: null, error: errorMessage };
		}
		// API returns { content: string }
		const content = (res.data as { content?: string } | undefined)?.content ?? '';
		return { data: { content }, error: null };
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to get raw settings' };
	}
}

export async function updateSettingsRaw(
	content: string
): Promise<{ data: unknown | null; error: string | null }> {
	try {
		const res = await api.PUT('/api/v1/settings/raw', { body: { content } });

		if (res.error) {
			const errorMessage = res.error.detail?.[0]?.msg || 'Failed to update raw settings';
			return { data: null, error: errorMessage };
		}

		return { data: res.data ?? null, error: null };
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to update raw settings' };
	}
}
