export type WorkflowPhaseAction = {
	label: string;
	disabled?: boolean;
	title?: string;
};

export type WorkflowPhaseView = {
	key: string;
	label: string;
	status: string;
	freshness?: string;
	tasksTotal?: number;
	tasksSucceeded?: number;
	warningCount?: number;
	error?: string | null;
	tasks?: ReadonlyArray<WorkflowTaskView>;
	action?: WorkflowPhaseAction | null;
};

export type WorkflowTaskView = {
	key: string;
	label: string;
	status: string;
	kind?: string;
	attempt?: number;
	required?: boolean;
	error?: string | null;
};

export function workflowStatusLabel(status: string): string {
	return (
		{
			not_started: 'Not started',
			current: 'Current',
			pending: 'Planned',
			blocked: 'Waiting',
			ready: 'Starting',
			running: 'Running',
			cancelling: 'Cancelling',
			succeeded: 'Complete',
			failed: 'Failed',
			cancelled: 'Cancelled',
			skipped: 'Skipped',
			unavailable: 'Not available'
		}[status] ?? status
	);
}

export function workflowStatusDotClass(status: string): string {
	if (status === 'succeeded' || status === 'current') return 'bg-emerald-500';
	if (status === 'running' || status === 'ready') return 'bg-blue-500';
	if (status === 'failed') return 'bg-destructive';
	if (status === 'cancelled' || status === 'cancelling') return 'bg-amber-500';
	return 'bg-muted-foreground/35';
}

export function workflowStatusTextClass(status: string): string {
	if (status === 'failed') return 'text-destructive';
	if (status === 'running' || status === 'ready') return 'text-blue-600 dark:text-blue-400';
	if (status === 'succeeded' || status === 'current')
		return 'text-emerald-600 dark:text-emerald-400';
	return 'text-muted-foreground';
}
