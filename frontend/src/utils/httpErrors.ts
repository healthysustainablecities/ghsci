export interface ValidationDetailItem {
  loc?: Array<string | number>;
  msg?: string;
  type?: string;
}

export interface ParsedHttpError {
  status?: number;
  detail?: string;
  details?: ValidationDetailItem[];
}

export function parseHttpError(e: unknown): ParsedHttpError {
  const err = e as { response?: { status?: number; data?: any } };
  const status = err?.response?.status;
  let detail: string | undefined;
  let details: ValidationDetailItem[] | undefined;
  const data = err?.response?.data;
  if (data) {
    if (typeof data.detail === 'string') {
      detail = data.detail as string;
    } else if (Array.isArray(data.detail)) {
      details = data.detail as ValidationDetailItem[];
      detail = details.map((d: any) => (typeof d?.msg === 'string' ? d.msg : JSON.stringify(d))).join('; ');
    } else if (typeof data === 'object') {
      detail = JSON.stringify(data);
    }
  }
  return { status, detail, details };
}

export function mapValidationDetailsToFields(details?: ValidationDetailItem[]): Record<string, string> {
  const fieldErrors: Record<string, string> = {};
  if (!details) return fieldErrors;
  for (const d of details) {
    const loc = (d.loc || []) as Array<string | number>;
    // Heuristic mapping for FastAPI: ["body", "name"] or ["body","initialSettings","region", ...]
    const idxBody = loc.findIndex(seg => seg === 'body');
    const path = idxBody >= 0 ? loc.slice(idxBody + 1).map(String) : loc.map(String);
    const top = path[0];
    if (!top) continue;
    if (top === 'name') {
      fieldErrors.name = d.msg || 'Invalid name';
    } else if (top === 'initialSettings') {
      const sub = path[1];
      if (sub === 'region') fieldErrors.region = d.msg || 'Invalid region settings';
      else if (sub === 'osm') fieldErrors.osm = d.msg || 'Invalid OSM settings';
      else if (sub === 'population') fieldErrors.population = d.msg || 'Invalid population settings';
      else fieldErrors.initialSettings = d.msg || 'Invalid settings';
    } else if (top === 'region') {
      fieldErrors.region = d.msg || 'Invalid region';
    } else {
      // Fallback: attach to top-level field name
      fieldErrors[top] = d.msg || 'Invalid value';
    }
  }
  return fieldErrors;
}
