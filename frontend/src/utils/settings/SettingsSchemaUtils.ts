type JsonSchema = any;

// Selects a subset of top-level properties from the schema
export function filterSchema(schema: JsonSchema, includeKeys: string[]): JsonSchema {
  if (!schema || typeof schema !== 'object') return schema;
  const properties = (schema as any).properties ?? {};
  const filteredProps: Record<string, unknown> = {};
  includeKeys.forEach((key) => {
    if (properties[key] != null) filteredProps[key] = properties[key];
  });
  const required = Array.isArray((schema as any).required)
    ? ((schema as any).required as string[]).filter((r) => includeKeys.includes(r))
    : undefined;
  return {
    ...schema,
    properties: filteredProps,
    required,
  };
}

export function pickFormData(formData: Record<string, unknown> | null | undefined, includeKeys: string[]) {
  const src = formData ?? {};
  return includeKeys.reduce<Record<string, unknown>>((acc, key) => {
    if (key in src) acc[key] = (src as any)[key];
    return acc;
  }, {});
}

export function mergeFormData(base: Record<string, unknown>, partial: Record<string, unknown>) {
  return { ...base, ...partial };
}
