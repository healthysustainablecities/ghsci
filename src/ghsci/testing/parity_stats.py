"""Agreement statistics with spatial block bootstrap (PROTOCOL.md). numpy only."""
import numpy as np

B = 2000
BLOCK_M = 2000.0


def blocks(x, y, size=BLOCK_M):
    bx, by = np.floor(np.asarray(x) / size).astype(np.int64), np.floor(np.asarray(y) / size).astype(np.int64)
    _, inv = np.unique(bx * 1_000_003 + by, return_inverse=True)
    return inv


def boot(fn, block_id, *arrays, n=B, seed=20261017):
    """Percentile CI of fn(*arrays) by resampling whole blocks with replacement."""
    rng = np.random.default_rng(seed)
    ids = np.unique(block_id)
    members = [np.flatnonzero(block_id == b) for b in ids]
    est = fn(*arrays)
    stats = []
    for _ in range(n):
        pick = rng.integers(0, len(ids), len(ids))
        idx = np.concatenate([members[p] for p in pick])
        try:
            stats.append(fn(*[a[idx] for a in arrays]))
        except Exception:
            continue
    stats = np.array(stats, dtype=float)
    stats = stats[np.isfinite(stats)]
    lo, hi = (np.percentile(stats, [2.5, 97.5]) if stats.size else (np.nan, np.nan))
    return float(est), float(lo), float(hi), len(ids)


def bias(o, r): return float(np.mean(o - r))
def rmse(o, r): return float(np.sqrt(np.mean((o - r) ** 2)))
def ccc(o, r):
    mo, mr = o.mean(), r.mean(); vo, vr = o.var(), r.var(); cov = np.mean((o - mo) * (r - mr))
    scale = max(abs(mo), abs(mr), 1.0)
    if vo <= (1e-9 * scale) ** 2 and vr <= (1e-9 * scale) ** 2:      # both constant: agreement is equality of the constants
        return 1.0 if abs(mo - mr) <= 1e-9 * scale else 0.0
    den = vo + vr + (mo - mr) ** 2
    return float(2 * cov / den) if den > 0 else 1.0
def loa(o, r):
    d = o - r; return float(d.mean() - 1.96 * d.std(ddof=1)), float(d.mean() + 1.96 * d.std(ddof=1))
def kappa(a, b):
    a = a.astype(bool); b = b.astype(bool); po = np.mean(a == b)
    pe = a.mean() * b.mean() + (1 - a.mean()) * (1 - b.mean())
    return float((po - pe) / (1 - pe)) if pe < 1 else 1.0
def jaccard(a, b):
    a = a.astype(bool); b = b.astype(bool); u = (a | b).sum()
    return float((a & b).sum() / u) if u else 1.0
def kappa_w(a, b, k=5):
    a = a.astype(int) - 1; b = b.astype(int) - 1
    O = np.zeros((k, k)); np.add.at(O, (a, b), 1); O /= O.sum()
    E = np.outer(O.sum(1), O.sum(0)); W = np.array([[(i - j) ** 2 for j in range(k)] for i in range(k)]) / (k - 1) ** 2
    return float(1 - (W * O).sum() / (W * E).sum()) if (W * E).sum() > 0 else 1.0
def exact(a, b): return float(np.mean(a == b) * 100)
def within1(a, b): return float(np.mean(np.abs(a - b) <= 1) * 100)


def decide(ci, lo_ok=None, hi_ok=None, absmax=None):
    """PASS if the CI lies inside the margin, FAIL if entirely outside, else INCONCLUSIVE."""
    lo, hi = ci
    if not np.isfinite(lo):
        return 'n/a'
    if absmax is not None:
        if -absmax <= lo and hi <= absmax: return 'PASS'
        if hi < -absmax or lo > absmax: return 'FAIL'
        return 'INCONCLUSIVE'
    if lo_ok is not None:   # metric must be >= lo_ok
        if lo >= lo_ok: return 'PASS'
        if hi < lo_ok: return 'FAIL'
        return 'INCONCLUSIVE'
    if hi_ok is not None:   # metric must be <= hi_ok
        if hi <= hi_ok: return 'PASS'
        if lo > hi_ok: return 'FAIL'
        return 'INCONCLUSIVE'


def continuous(o, r, x, y, bias_max=None, ccc_min=None, rmse_max=None):
    ok = np.isfinite(o) & np.isfinite(r)
    o, r, x, y = o[ok], r[ok], x[ok], y[ok]
    bid = blocks(x, y)
    out = dict(n=int(ok.sum()))
    b = boot(bias, bid, o, r); out['bias'] = b[:3]; out['blocks'] = b[3]
    c = boot(ccc, bid, o, r); out['ccc'] = c[:3]
    m = boot(rmse, bid, o, r); out['rmse'] = m[:3]
    out['loa'] = loa(o, r) if len(o) > 2 else (np.nan, np.nan)
    d = []
    if bias_max is not None: d.append(decide(out['bias'][1:], absmax=bias_max))
    if ccc_min is not None: d.append(decide(out['ccc'][1:], lo_ok=ccc_min))
    if rmse_max is not None: d.append(decide(out['rmse'][1:], hi_ok=rmse_max))
    out['decision'] = 'FAIL' if 'FAIL' in d else ('INCONCLUSIVE' if 'INCONCLUSIVE' in d else ('PASS' if d else 'n/a'))
    return out


def classes(o, r, x, y):
    ok = np.isfinite(o) & np.isfinite(r)
    o, r, x, y = o[ok], r[ok], x[ok], y[ok]
    bid = blocks(x, y)
    out = dict(n=int(ok.sum()), kw=boot(kappa_w, bid, o, r)[:3], exact=boot(exact, bid, o, r)[:3], within1=boot(within1, bid, o, r)[:3])
    d = [decide(out['kw'][1:], lo_ok=0.80), decide(out['exact'][1:], lo_ok=70), decide(out['within1'][1:], lo_ok=95)]
    out['decision'] = 'FAIL' if 'FAIL' in d else ('INCONCLUSIVE' if 'INCONCLUSIVE' in d else 'PASS')
    return out


if __name__ == '__main__':   # self-check
    rng = np.random.default_rng(1); x = rng.uniform(0, 20000, 500); y = rng.uniform(0, 20000, 500)
    r = rng.normal(0.3, 0.1, 500); o = r + rng.normal(0.0, 0.005, 500)
    res = continuous(o, r, x, y, bias_max=0.02, ccc_min=0.95)
    assert res['decision'] == 'PASS', res
    res = continuous(r + 0.1, r, x, y, bias_max=0.02)
    assert res['decision'] == 'FAIL', res
    a = rng.integers(1, 6, 500).astype(float)
    assert classes(a, a, x, y)['decision'] == 'PASS'
    assert abs(kappa(np.array([1, 0, 1, 0]), np.array([1, 0, 1, 0])) - 1) < 1e-12
    print('stats self-check OK')
