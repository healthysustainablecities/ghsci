// Reads one setting's rule in the JSON Schema the server gives of a project's settings.

export type JsonSchema = Record<string, unknown>;

/** A property with its reference followed, and its own words over the shared type's. */
function follow(schema: JsonSchema, node: JsonSchema | undefined): JsonSchema {
	const { $ref: ref, ...own } = node ?? {};
	if (typeof ref !== 'string') return own;
	const defs = (schema.$defs ?? {}) as Record<string, JsonSchema>;
	return { ...follow(schema, defs[ref.split('/').pop()!]), ...own };
}

/** What can be there beside nothing, for a value that can be left out; the first of
 *  several forms, which share what the pages ask of them. */
function filled(schema: JsonSchema, node: JsonSchema): JsonSchema {
	const options = (node.anyOf ?? node.oneOf) as JsonSchema[] | undefined;
	const option = options?.find(({ type }) => type !== 'null');
	return option ? { ...follow(schema, option), ...node } : node;
}

/** The rule at `path`, its reference followed. */
export function ruleAt(schema: JsonSchema, path: string): JsonSchema {
	return path.split('.').reduce<JsonSchema>((node, key) => {
		const properties = filled(schema, node).properties as Record<string, JsonSchema> | undefined;
		return follow(schema, properties?.[key]);
	}, schema);
}

export const defaultAt = (schema: JsonSchema, path: string): unknown =>
	ruleAt(schema, path).default;

export type NumberRule = {
	min?: number;
	/** The number itself is not taken. */
	above?: number;
	max?: number;
	integer: boolean;
	optional: boolean;
};

export function numberRuleAt(schema: JsonSchema, path: string): NumberRule {
	const node = ruleAt(schema, path);
	const rule = filled(schema, node);
	return {
		min: rule.minimum as number | undefined,
		above: rule.exclusiveMinimum as number | undefined,
		max: rule.maximum as number | undefined,
		integer: rule.type === 'integer',
		optional: !!(node.anyOf as JsonSchema[] | undefined)?.some(({ type }) => type === 'null')
	};
}
