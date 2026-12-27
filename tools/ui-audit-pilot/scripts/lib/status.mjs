// Human status lines printed by the runners. Pure: each takes a style from
// lib/term-style.mjs for the stream it will be written to and returns a
// string; with colour off (or the escapes removed) the text is exactly the
// runner's plain output. Nothing here is written to a report file, and child
// tool output (stderr tails) is appended unpainted.
import path from 'node:path';

const rel = (p) => path.relative(process.cwd(), p);

/** `<tool> SCAN ERROR: <message>` for a run that ended in an exception (stderr). */
export function scanErrorLine(s, tool, message) {
  return `${s.fail(`${tool} SCAN ERROR`)}: ${message}`;
}

// axe ------------------------------------------------------------------------

export function axePageLine(s, report, file) {
  const v = report.violations;
  const m = report.needsManualReview;
  const vText = `${v.length} violation rule(s)`;
  const mText = `${m.length} needs-manual-review`;
  return `${s.head(`axe ${report.axeVersion} ${report.page}`)}: ${v.length ? s.warn(vText) : s.ok(vText)} [${v.map((x) => x.id).join(', ')}], ` +
    `${m.length ? s.warn(mText) : mText} [${m.map((x) => x.id).join(', ')}], ${report.passCount} passed -> ${rel(file)}`;
}

/** WARNING lines for requests the runner saw but did not block (stderr). */
export function axeRequestWarnings(s, name, report) {
  const lines = [];
  if (report.nonLoopbackRequests.length) lines.push(`${s.warn('WARNING')} ${name}: non-loopback requests attempted: ${report.nonLoopbackRequests.join(' ')}`);
  if (report.otherLoopbackRequests.length) lines.push(`${s.warn('WARNING')} ${name}: requests to other 127.0.0.1 ports (not blocked): ${report.otherLoopbackRequests.join(' ')}`);
  return lines;
}

export const axeNote = (s) => `${s.hint('Note:')} a clean axe scan is not accessibility sign-off; check keyboard use and accessible names manually.`;

// layout ---------------------------------------------------------------------

/** One line per page and one per fault. A page can choose its names, so control characters are dropped. */
export function layoutLines(s, report, file) {
  const n = report.faults.length;
  const text = `${n} fault(s)`;
  return [`${s.head(`layout ${report.page}`)}: ${n ? s.warn(text) : s.ok(text)} at ${report.widths.join(' and ')} px -> ${rel(file)}`,
    ...report.faults.map((f) => `  ${f.width ? `${f.width} px: ` : ''}${f.text.replace(/\p{C}/gu, '?').slice(0, 300)}`)];
}

// lhci -----------------------------------------------------------------------

const LHCI_STATUS = { pass: 'ok', 'assertion-failed': 'warn', error: 'fail' };

export function lhciPageLine(s, name, r) {
  const failed = (r.failedAssertions || []).map((a) => `${a.level}:${a.auditId}`).join(', ');
  const status = s[LHCI_STATUS[r.status]]?.(r.status) ?? r.status;
  return `${s.head(`lhci ${name}`)}: ${status} (collect=${r.steps.collect.code} assert=${r.steps.assert?.code} upload=${r.steps.upload?.code})` +
    `${failed ? ` ${s.warn('failed')} [${failed}]` : ''} -> ${rel(r.dir)}/upload`;
}

// impeccable -----------------------------------------------------------------

export function impeccableHeader(s, eng, outDir) {
  return `${s.head(`impeccable ${eng.shimVersion}`)} (engine ${eng.version}, sha256 ${eng.sha256.slice(0, 12)}...) ${s.warn('ADVISORY')} -> ${rel(outDir) || '.'}:`;
}

export const isScanError = (scan) => scan.outcome === 'scan-error' || scan.outcome === 'unexpected-exit';

/** One scan's line. Scan errors go to stderr (style `err`), the rest to stdout (style `out`). */
export function impeccableScanLine({ out, err }, scan, files) {
  const label = scan.kind === 'file' ? `file scan [${files.join(' ')}]` : `rendered ${scan.page}`;
  if (isScanError(scan)) {
    const tail = scan.stderr.trim().split('\n').slice(-3).join(' | ');
    return { stream: 'stderr', line: `  ${err.fail('SCAN ERROR')} ${label}: detector exit ${scan.code} (${scan.outcome}); this is not a clean result. ${tail}` };
  }
  const ids = [...new Set(scan.findings.map((f) => f.ruleId))];
  const outcome = scan.outcome === 'clean' ? out.ok(scan.outcome) : scan.outcome === 'findings' ? out.warn(scan.outcome) : scan.outcome;
  return { stream: 'stdout', line: `  ${label}: ${outcome}, ${scan.findings.length} finding(s)${ids.length ? ` [${ids.join(', ')}]` : ''}` };
}

export const impeccableAdvisoryNote = (s) => `  ${s.hint('Findings are advisory and do not fail this run.')}`;
