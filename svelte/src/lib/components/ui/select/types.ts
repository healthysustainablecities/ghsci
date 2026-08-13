/** One row of a `<Select>`. `label` is what the person reads, `value` is what is
 *  stored — keeping them a pair is what lets a call site declare a dropdown as
 *  data rather than as five lines of `<option>` markup. */
export type SelectOption<V extends string = string> = {
	value: V;
	label: string;
	disabled?: boolean;
};
