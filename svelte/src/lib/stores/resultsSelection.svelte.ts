// Which indicator result the Analysis workspace is showing, as a small runes
// class. Instantiated per results controller (NOT a global singleton): it names
// the result_set the values query and the map paint, and survives a recompute
// that mints a new result_set id for the same slug.
export class ResultsSelection {
	/** The chosen indicator's slug, or `null` when nothing is selected. */
	selectedSlug = $state<string | null>(null);
	/** The chosen indicator's computed result_set id (the values-endpoint key). */
	selectedResultSetId = $state<string | null>(null);

	/** Pick an indicator to explore, or pass `null` for none. */
	selectMetric(slug: string | null, resultSetId: string | null): void {
		this.selectedSlug = slug;
		this.selectedResultSetId = resultSetId;
	}

	/** Reset everything (e.g. on project change). */
	clear(): void {
		this.selectedSlug = null;
		this.selectedResultSetId = null;
	}
}
