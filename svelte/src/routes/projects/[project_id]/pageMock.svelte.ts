// A REACTIVE stand-in for `$app/state`. The other route tests mock it with a plain
// object because they read the address once; this layout's whole job is to react to
// the address CHANGING, so a plain object would make every assertion a no-op.
let pathname = $state('/projects/p1');

export const page = {
	get url() {
		return { pathname };
	},
	get params(): { project_id?: string } {
		const parts = pathname.split('/');
		return parts[1] === 'projects' && parts[2] ? { project_id: parts[2] } : {};
	}
};

/** Drive the mocked address — what goto() does in the real app. */
export function setPathname(next: string): void {
	pathname = next;
}
