import type { JobResponse } from '../../../generated/api';

export interface JobFilterContext {
	index: number;
	jobs: JobResponse[];
}

export type JobFilter = (job: JobResponse, context: JobFilterContext) => boolean;

export function createLatestPerIndicatorFilter(): JobFilter {
	return (job, { index, jobs }) => {
		for (let i = 0; i < index; i++) {
			if (jobs[i].indicator_id === job.indicator_id) {
				return false;
			}
		}
		return true;
	};
}
