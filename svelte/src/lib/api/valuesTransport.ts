// The binary values transport for the Results choropleth.
//
// At metro scale the JSON values map is unbounded in the wrong constant: Rome's
// 268k-cell grid costs ~10.5 MB of JSON (5.6 MB gzipped) PER METRIC SWITCH,
// most of it uuid keys resent every time — measured in
// reports/VALUES_TRANSPORT_BENCH_2026-08-17.md. `format=arrays` splits that
// into two parts with different lifetimes:
//
// - `/indicator-results/feature-ids?grain=…&v=<generation>`: the canonical
//   feature-id order, ~16 B/feature, immutable-cached by generation — the
//   browser fetches it once per generation, not once per metric.
// - `/…/values?format=arrays`: float64 values positional against that order,
//   8 B/feature, NaN = no value. Zero parse: the bytes ARE the Float64Array.
//
// Both share one framing: u32le header-length + header JSON + payload. The
// values header's `ids_digest` pins which id list the array is positional
// against; on mismatch (a rebuild published between the two fetches) the id
// list is refetched once, bypassing the cache.

/** One metric's values in canonical (server-sorted) feature order. */
export type ValueColumns = {
	resultSetId: string;
	indicatorSlug: string;
	grain: string;
	/** Feature uuids in the server's canonical order (shared per generation), or
	 *  `null` when the caller did not ask for them.
	 *
	 *  Nullable rather than empty on purpose: the sidecar exists ONLY to join
	 *  values onto features by id, and a metric baked into the tiles never does
	 *  that. Handing back `[]` would let a join silently paint nothing; `null`
	 *  makes the caller handle it. At London scale it is 365,175 x 16 B = 5.8 MB. */
	ids: string[] | null;
	/** Aligned values; NaN = this feature has no value for this metric. */
	values: Float64Array;
	/** How many entries are finite — gates painting and the distribution. */
	finiteCount: number;
};

type FramedHeader = Record<string, unknown>;

export function decodeFramed(buf: ArrayBuffer): { header: FramedHeader; payload: Uint8Array } {
	const view = new DataView(buf);
	const hlen = view.getUint32(0, true);
	const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, hlen)));
	return { header, payload: new Uint8Array(buf, 4 + hlen) };
}

const HEX = Array.from({ length: 256 }, (_, i) => i.toString(16).padStart(2, '0'));

/** 16-byte uuids → canonical lowercase string form. */
export function decodeUuidList(bytes: Uint8Array): string[] {
	const n = Math.floor(bytes.length / 16);
	const out = new Array<string>(n);
	for (let i = 0; i < n; i++) {
		const o = i * 16;
		out[i] =
			HEX[bytes[o]] +
			HEX[bytes[o + 1]] +
			HEX[bytes[o + 2]] +
			HEX[bytes[o + 3]] +
			'-' +
			HEX[bytes[o + 4]] +
			HEX[bytes[o + 5]] +
			'-' +
			HEX[bytes[o + 6]] +
			HEX[bytes[o + 7]] +
			'-' +
			HEX[bytes[o + 8]] +
			HEX[bytes[o + 9]] +
			'-' +
			HEX[bytes[o + 10]] +
			HEX[bytes[o + 11]] +
			HEX[bytes[o + 12]] +
			HEX[bytes[o + 13]] +
			HEX[bytes[o + 14]] +
			HEX[bytes[o + 15]];
	}
	return out;
}

async function fetchOctets(url: string): Promise<{ header: FramedHeader; payload: Uint8Array }> {
	const resp = await fetch(url); // same-origin: session cookie rides along
	if (!resp.ok) {
		let code = `http_${resp.status}`;
		try {
			code = ((await resp.json()) as { code?: string }).code ?? code;
		} catch {
			// non-JSON error body; the status code is the message
		}
		throw new Error(`values transport: ${url} → ${resp.status} (${code})`);
	}
	return decodeFramed(await resp.arrayBuffer());
}

// Decoded id lists are memoized per (project, grain, digest): the HTTP cache
// dedupes the bytes across sessions, this dedupes the uuid-string decode
// (~25 ms for 200k ids) across metric switches. Bounded by generations seen
// in one page lifetime (a handful).
const idListCache = new Map<string, string[]>();

async function fetchIdList(
	projectId: string,
	grain: string,
	generation: string | null,
	expectedDigest: string
): Promise<string[]> {
	const cacheKey = `${projectId}:${grain}:${expectedDigest}`;
	const hit = idListCache.get(cacheKey);
	if (hit) return hit;

	const base = `/api/v1/projects/${projectId}/indicator-results/feature-ids?grain=${encodeURIComponent(grain)}`;
	const versioned = generation ? `${base}&v=${encodeURIComponent(generation)}` : base;
	let { header, payload } = await fetchOctets(versioned);
	if (header.digest !== expectedDigest) {
		// A rebuild published between the values fetch and this one, or the browser
		// held a stale immutable entry for a URL the server refused to pin. One
		// fresh fetch past the cache; a second mismatch is a real inconsistency.
		({ header, payload } = await fetchOctets(`${base}&fresh=${Date.now()}`));
		if (header.digest !== expectedDigest) {
			throw new Error(
				`values transport: feature-ids digest ${String(header.digest)} != values ids_digest ${expectedDigest}`
			);
		}
	}
	const ids = decodeUuidList(payload);
	idListCache.set(cacheKey, ids);
	return ids;
}

/** Fetch one result_set's values as columns (see module docs for the shape). */
export async function fetchValueColumns(
	projectId: string,
	resultSetId: string,
	withIds: boolean
): Promise<ValueColumns> {
	const { header, payload } = await fetchOctets(
		`/api/v1/projects/${projectId}/indicator-results/${resultSetId}/values?format=arrays`
	);
	const grain = String(header.grain);
	const ids = withIds
		? await fetchIdList(
				projectId,
				grain,
				(header.generation as string | null) ?? null,
				String(header.ids_digest)
			)
		: null;
	// The payload's byteOffset is 4 + header length — not 8-aligned in general,
	// and Float64Array demands alignment. Copy into an owned buffer.
	const aligned = new Uint8Array(payload.length);
	aligned.set(payload);
	const values = new Float64Array(aligned.buffer);
	// Length is checked against the HEADER's count, which the server writes from the
	// same id list the payload is positional against — so the integrity check holds
	// whether or not the sidecar was fetched. It used to compare against
	// `ids.length`, which meant skipping the sidecar would have dropped the check.
	const count = Number(header.count);
	if (values.length !== count) {
		throw new Error(
			`values transport: ${values.length} values against a declared count of ${count} for ${resultSetId}`
		);
	}
	if (ids !== null && ids.length !== count) {
		throw new Error(
			`values transport: ${ids.length} ids against a declared count of ${count} for ${resultSetId}`
		);
	}
	let finiteCount = 0;
	for (let i = 0; i < values.length; i++) if (Number.isFinite(values[i])) finiteCount++;
	return {
		resultSetId: String(header.result_set_id),
		indicatorSlug: String(header.indicator_slug),
		grain,
		ids,
		values,
		finiteCount
	};
}
