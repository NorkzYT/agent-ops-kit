// Terminal colour for the runners' human status lines. Synthetic fixtures and
// refusal paths only: no browser, no network, no tool run, no report written.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import test from 'node:test';
import { minimalEnv } from '../scripts/lib/env.mjs';
import { mkTmp, ROOT } from '../scripts/lib/paths.mjs';
import { run } from '../scripts/lib/proc.mjs';
import {
  axeNote, axePageLine, axeRequestWarnings, impeccableAdvisoryNote, impeccableHeader, impeccableScanLine, lhciPageLine, scanErrorLine,
} from '../scripts/lib/status.mjs';
import { TOKENS, paint, stripAnsi, style, wantColor } from '../scripts/lib/term-style.mjs';
import { isolatedHome, runScript } from './helpers.mjs';

const ON = style(null, {}, true);
const OFF = style(null, {}, false);
const ESC = '\x1b[';
const tty = { isTTY: true };
const pipe = { isTTY: false };
const sgr = (name) => `${ESC}${TOKENS[name]}m`;

// --- the rule -----------------------------------------------------------------

test('colour rule: COLOR forces either way, then NO_COLOR / TERM=dumb, then isTTY', () => {
  assert.equal(wantColor(pipe, { COLOR: '1' }), true);
  assert.equal(wantColor(pipe, { COLOR: '1', NO_COLOR: '1' }), true, 'COLOR=1 overrides NO_COLOR');
  assert.equal(wantColor(tty, { COLOR: '0' }), false);
  assert.equal(wantColor(tty, { COLOR: '0', NO_COLOR: '' }), false);
  assert.equal(wantColor(tty, { NO_COLOR: '1' }), false);
  assert.equal(wantColor(tty, { NO_COLOR: '0' }), false, 'any non-empty NO_COLOR');
  assert.equal(wantColor(tty, { TERM: 'dumb' }), false);
  assert.equal(wantColor(tty, { COLOR: 'yes' }), true, 'unknown COLOR falls through to isTTY');
  assert.equal(wantColor(pipe, {}), false);
  assert.equal(wantColor(tty, {}), true);
  assert.equal(wantColor(undefined, {}), false);
  assert.equal(paint('', TOKENS.ok, true), '', 'empty text is never wrapped');
});

// --- pure status lines: plain text is byte-identical to the previous output ----

const axeReport = () => ({
  tool: 'axe-core', axeVersion: '4.14.1', page: 'bad', url: 'http://127.0.0.1:9/queue-bad.html',
  violations: [{ id: 'label' }, { id: 'color-contrast' }], needsManualReview: [{ id: 'color-contrast' }], passCount: 17,
  nonLoopbackRequests: ['https://cdn.example/x.js'], otherLoopbackRequests: ['http://127.0.0.1:5555/y'],
});
const cleanAxe = () => ({ ...axeReport(), page: 'clean', violations: [], needsManualReview: [], nonLoopbackRequests: [], otherLoopbackRequests: [] });
const file = path.join(process.cwd(), 'reports', 'r1', 'axe-bad.json');
const relFile = path.relative(process.cwd(), file);

test('axe lines: plain text unchanged; colour only wraps labels', () => {
  const r = axeReport();
  const plain = `axe 4.14.1 bad: 2 violation rule(s) [label, color-contrast], 1 needs-manual-review [color-contrast], 17 passed -> ${relFile}`;
  assert.equal(axePageLine(OFF, r, file), plain);
  const col = axePageLine(ON, r, file);
  assert.equal(stripAnsi(col), plain);
  assert.ok(col.startsWith(`${sgr('head')}axe 4.14.1 bad`));
  assert.ok(col.includes(`${sgr('warn')}2 violation rule(s)`));
  assert.ok(col.includes(`${sgr('warn')}1 needs-manual-review`));

  const c = cleanAxe();
  const cPlain = `axe 4.14.1 clean: 0 violation rule(s) [], 0 needs-manual-review [], 17 passed -> ${relFile}`;
  assert.equal(stripAnsi(axePageLine(ON, c, file)), cPlain);
  assert.ok(axePageLine(ON, c, file).includes(`${sgr('ok')}0 violation rule(s)`));
  assert.ok(!axePageLine(ON, c, file).includes(`${sgr('warn')}`));

  assert.deepEqual(axeRequestWarnings(OFF, 'bad', r), [
    'WARNING bad: non-loopback requests attempted: https://cdn.example/x.js',
    'WARNING bad: requests to other 127.0.0.1 ports (not blocked): http://127.0.0.1:5555/y',
  ]);
  assert.deepEqual(axeRequestWarnings(ON, 'bad', r).map(stripAnsi), axeRequestWarnings(OFF, 'bad', r));
  assert.ok(axeRequestWarnings(ON, 'bad', r).every((l) => l.startsWith(`${sgr('warn')}WARNING`)));
  assert.deepEqual(axeRequestWarnings(ON, 'clean', c), []);
  assert.equal(axeNote(OFF), 'Note: a clean axe scan is not accessibility sign-off; check keyboard use and accessible names manually.');
  assert.equal(stripAnsi(axeNote(ON)), axeNote(OFF));
});

const lhciResult = (status, extra = {}) => ({
  page: 'clean', dir: path.join(process.cwd(), 'reports', 'r1', 'lhci', 'clean'), status,
  steps: { collect: { code: 0 }, assert: { code: status === 'pass' ? 0 : 1 }, upload: { code: status === 'error' ? 1 : 0 } }, ...extra,
});

test('lhci line: status coloured by meaning, plain text unchanged', () => {
  const dir = path.relative(process.cwd(), lhciResult('pass').dir);
  const failedAssertions = [{ level: 'error', auditId: 'label' }, { level: 'warn', auditId: 'cls' }];
  const cases = [
    [lhciResult('pass'), `lhci clean: pass (collect=0 assert=0 upload=0) -> ${dir}/upload`, 'ok'],
    [lhciResult('assertion-failed', { failedAssertions }), `lhci clean: assertion-failed (collect=0 assert=1 upload=0) failed [error:label, warn:cls] -> ${dir}/upload`, 'warn'],
    [lhciResult('error'), `lhci clean: error (collect=0 assert=1 upload=1) -> ${dir}/upload`, 'fail'],
  ];
  for (const [r, plain, tok] of cases) {
    assert.equal(lhciPageLine(OFF, 'clean', r), plain);
    const col = lhciPageLine(ON, 'clean', r);
    assert.equal(stripAnsi(col), plain);
    assert.ok(col.includes(`${sgr(tok)}${r.status}`), `${r.status} uses ${tok}`);
  }
  // A collect failure has no assert/upload step; unknown statuses stay plain.
  const early = { page: 'x', dir: '/r/x', status: 'weird', steps: { collect: { code: 1 } } };
  assert.equal(stripAnsi(lhciPageLine(ON, 'x', early)), `lhci x: weird (collect=1 assert=undefined upload=undefined) -> ${path.relative(process.cwd(), '/r/x')}/upload`);
  assert.ok(!lhciPageLine(ON, 'x', early).includes('m' + 'weird' + '\x1b'));
});

test('impeccable lines: advisory/clean/findings coloured; scan error to stderr with the child tail unpainted', () => {
  const eng = { shimVersion: '4.10.0', version: '0.1.27', sha256: 'ab'.repeat(32) };
  const outDir = path.join(process.cwd(), 'reports', 'r1');
  const hPlain = `impeccable 4.10.0 (engine 0.1.27, sha256 abababababab...) ADVISORY -> ${path.relative(process.cwd(), outDir) || '.'}:`;
  assert.equal(impeccableHeader(OFF, eng, outDir), hPlain);
  assert.equal(stripAnsi(impeccableHeader(ON, eng, outDir)), hPlain);
  assert.ok(impeccableHeader(ON, eng, outDir).includes(`${sgr('warn')}ADVISORY`));
  assert.equal(impeccableHeader(OFF, eng, process.cwd()).endsWith('-> .:'), true);

  const both = (styles) => ({ out: styles, err: styles });
  const files = ['fixtures/queue-bad.html'];
  const findings = { kind: 'file', outcome: 'findings', code: 2, findings: [{ ruleId: 'low-contrast' }, { ruleId: 'low-contrast' }], stderr: '' };
  assert.deepEqual(impeccableScanLine(both(OFF), findings, files), { stream: 'stdout', line: '  file scan [fixtures/queue-bad.html]: findings, 2 finding(s) [low-contrast]' });
  const fc = impeccableScanLine(both(ON), findings, files);
  assert.equal(stripAnsi(fc.line), '  file scan [fixtures/queue-bad.html]: findings, 2 finding(s) [low-contrast]');
  assert.ok(fc.line.includes(`${sgr('warn')}findings`));

  const clean = { kind: 'rendered', page: 'clean', outcome: 'clean', code: 0, findings: [], stderr: '' };
  assert.equal(impeccableScanLine(both(OFF), clean, files).line, '  rendered clean: clean, 0 finding(s)');
  assert.ok(impeccableScanLine(both(ON), clean, files).line.includes(`${sgr('ok')}clean`));

  // Child stderr may itself carry escapes or text resembling labels: passed through verbatim.
  const childTail = 'boot\nline a\n\x1b[31mraw child red\x1b[0m\nlast SCAN ERROR line';
  const bad = { kind: 'rendered', page: 'bad', outcome: 'unexpected-exit', code: 139, findings: [], stderr: childTail };
  const plainErr = `  SCAN ERROR rendered bad: detector exit 139 (unexpected-exit); this is not a clean result. line a | \x1b[31mraw child red\x1b[0m | last SCAN ERROR line`;
  assert.deepEqual(impeccableScanLine(both(OFF), bad, files), { stream: 'stderr', line: plainErr });
  const ec = impeccableScanLine({ out: OFF, err: ON }, bad, files);
  assert.equal(ec.stream, 'stderr');
  assert.ok(ec.line.startsWith(`  ${sgr('fail')}SCAN ERROR\x1b[0m rendered bad`));
  assert.ok(ec.line.endsWith('line a | \x1b[31mraw child red\x1b[0m | last SCAN ERROR line'), 'tail is byte-identical');
  assert.equal(ec.line.replace(`${sgr('fail')}SCAN ERROR\x1b[0m`, 'SCAN ERROR'), plainErr);
  // The stderr painter decides the error line, not the stdout one.
  assert.equal(impeccableScanLine({ out: ON, err: OFF }, bad, files).line, plainErr);

  assert.equal(impeccableAdvisoryNote(OFF), '  Findings are advisory and do not fail this run.');
  assert.equal(stripAnsi(impeccableAdvisoryNote(ON)), impeccableAdvisoryNote(OFF));
  assert.equal(scanErrorLine(OFF, 'axe', 'refused target: x'), 'axe SCAN ERROR: refused target: x');
  assert.equal(scanErrorLine(ON, 'axe', 'refused target: x'), `${sgr('fail')}axe SCAN ERROR\x1b[0m: refused target: x`);
});

test('saved reports stay plain: formatters never mutate the report, and writeNew never sees a style', () => {
  const r = axeReport();
  const before = JSON.stringify(r);
  axePageLine(ON, r, file); axeRequestWarnings(ON, 'bad', r);
  const l = lhciResult('pass');
  const lBefore = JSON.stringify(l);
  lhciPageLine(ON, 'clean', l);
  assert.equal(JSON.stringify(r), before);
  assert.equal(JSON.stringify(l), lBefore);
  assert.ok(!before.includes('\x1b'));
  for (const f of ['run-axe.mjs', 'run-lhci.mjs', 'run-impeccable.mjs']) {
    const src = fs.readFileSync(path.join(ROOT, 'scripts', f), 'utf8');
    const writes = src.split('\n').filter((line) => line.includes('writeNew('));
    assert.ok(writes.length > 0, f);
    for (const w of writes) assert.doesNotMatch(w, /\bout\.|\berr\.|styles?\b|Line\(|Header\(|Note\(|stripAnsi/, `${f}: ${w.trim()}`);
  }
});

// --- child tool env: captured output is never forced into colour -------------

test('child env pins plain output even when the parent forces colour', async () => {
  const saved = { COLOR: process.env.COLOR, FORCE_COLOR: process.env.FORCE_COLOR, NO_COLOR: process.env.NO_COLOR, CLICOLOR_FORCE: process.env.CLICOLOR_FORCE };
  Object.assign(process.env, { COLOR: '1', FORCE_COLOR: '3', CLICOLOR_FORCE: '1' });
  delete process.env.NO_COLOR;
  let env;
  try { env = minimalEnv('/x/home'); } finally {
    for (const [k, v] of Object.entries(saved)) { if (v === undefined) delete process.env[k]; else process.env[k] = v; }
  }
  assert.equal(env.NO_COLOR, '1');
  assert.equal(env.COLOR, '0');
  assert.equal(env.FORCE_COLOR, '0');
  assert.equal(env.CLICOLOR_FORCE, undefined);
  // Why COLOR=0 is pinned: the kit rule lets COLOR=1 override NO_COLOR=1.
  assert.equal(wantColor(tty, { NO_COLOR: '1', COLOR: '1' }), true);
  assert.equal(wantColor(tty, env), false);

  // Trace a real child started the way the runners start tools (lib/proc.mjs,
  // stdout/stderr captured): its own view of colour, by the kit rule and by
  // Node's tty colour depth (which FORCE_COLOR drives), even if it were a TTY.
  const home = mkTmp('colour-child');
  try {
    const probe = `
      import(${JSON.stringify(path.join(ROOT, 'scripts', 'lib', 'term-style.mjs'))}).then((m) => {
        const tty = require('node:tty');
        process.stdout.write(JSON.stringify({
          kitRule: m.wantColor({ isTTY: true }, process.env),
          nodeDepth: tty.WriteStream.prototype.getColorDepth.call({}, process.env),
          stdoutIsTTY: process.stdout.isTTY === true,
          COLOR: process.env.COLOR, NO_COLOR: process.env.NO_COLOR, FORCE_COLOR: process.env.FORCE_COLOR,
        }));
        process.stderr.write(m.paint('would-be-red', m.TOKENS.fail, m.wantColor(process.stderr, process.env)));
      });`;
    const childEnv = minimalEnv(home);
    const r = await run(process.execPath, ['-e', probe], { env: childEnv, timeoutMs: 20000 });
    assert.equal(r.code, 0, r.stderr);
    const seen = JSON.parse(r.stdout);
    assert.deepEqual(seen, { kitRule: false, nodeDepth: 1, stdoutIsTTY: false, COLOR: '0', NO_COLOR: '1', FORCE_COLOR: '0' });
    assert.equal(r.stderr, 'would-be-red', 'captured child stderr carries no escapes');
    // Control: the same child with FORCE_COLOR forced shows the probe is live.
    const forced = await run(process.execPath, ['-e', probe], { env: { ...childEnv, FORCE_COLOR: '3', COLOR: '1' }, timeoutMs: 20000 });
    const f = JSON.parse(forced.stdout);
    assert.equal(f.kitRule, true);
    assert.equal(f.nodeDepth, 24);
    assert.ok(forced.stderr.includes('\x1b['));
  } finally { fs.rmSync(home, { recursive: true, force: true }); }
});

// --- runner refusal paths: no browser, server, tool or report ----------------

const depsInstalled = (() => {
  const req = createRequire(path.join(ROOT, 'package.json'));
  try { req.resolve('axe-core/package.json'); req.resolve('@lhci/cli/package.json'); return true; } catch { return false; }
})();
// CI sets UI_AUDIT_REQUIRE_DEPS=1 after npm ci: missing pinned deps then fail
// the run instead of silently skipping the axe/lhci refusal cases below.
const requireDeps = process.env.UI_AUDIT_REQUIRE_DEPS === '1';

test('pinned deps resolvable when UI_AUDIT_REQUIRE_DEPS=1 (no silent refusal skips)', { skip: requireDeps ? false : 'UI_AUDIT_REQUIRE_DEPS!=1' }, () => {
  assert.ok(depsInstalled, 'axe-core and @lhci/cli must resolve from tools/ui-audit-pilot (npm ci --ignore-scripts)');
});

const REFUSALS = [
  // script, args, plain stderr (first line), needs pinned deps resolvable at import
  ['run-impeccable.mjs', ['--page', 'nope'], /^impeccable SCAN ERROR: /, false],
  ['run-impeccable.mjs', ['--no-render', '--file', '/etc/passwd'], /^impeccable SCAN ERROR: refused file target outside fixtures\/: \/etc\/passwd$/, false],
  ['run-axe.mjs', ['--url', 'https://example.com/'], /^axe SCAN ERROR: refused target: protocol https: /, true],
  ['run-axe.mjs', ['--page', 'nope'], /^axe SCAN ERROR: /, true],
  ['run-lhci.mjs', ['--url', 'http://localhost:8080/queue-bad.html'], /^lhci SCAN ERROR: refused target: host localhost is not 127\.0\.0\.1$/, true],
];

for (const [script, args, plainRe, needsDeps] of REFUSALS) {
  const tool = script.replace(/^run-|\.mjs$/g, '');
  test(`${script} ${args.join(' ')}: refusal label coloured only on request, text and streams unchanged`, { skip: needsDeps && !depsInstalled && !requireDeps ? 'pinned deps not installed (make ui-audit-install)' : false }, () => {
    const home = isolatedHome();
    const out = mkTmp('colour-out');
    try {
      const base = [...args, '--out', out];
      // FORCE_COLOR unset: Node itself warns on stderr when FORCE_COLOR and NO_COLOR are both set.
      const env = (extra) => ({ HOME: home, NO_COLOR: '', FORCE_COLOR: undefined, TERM: 'xterm-256color', ...extra });
      const plain = runScript(script, base, env({ COLOR: '0' }), { timeoutMs: 20000 });
      const forced = runScript(script, base, env({ COLOR: '1', NO_COLOR: '1' }), { timeoutMs: 20000 });
      const noColor = runScript(script, base, env({ COLOR: '', NO_COLOR: '1' }), { timeoutMs: 20000 });
      const piped = runScript(script, base, env({ COLOR: '' }), { timeoutMs: 20000 });
      for (const r of [plain, forced, noColor, piped]) {
        assert.equal(r.code, 1, r.stdout + r.stderr);
        assert.equal(r.stdout, '', 'nothing on stdout');
      }
      assert.match(plain.stderr.trimEnd(), plainRe);
      assert.ok(!plain.stderr.includes('\x1b'));
      assert.equal(noColor.stderr, plain.stderr, 'NO_COLOR=1 is plain');
      assert.equal(piped.stderr, plain.stderr, 'not a TTY and no COLOR is plain');
      assert.ok(forced.stderr.startsWith(`${sgr('fail')}${tool} SCAN ERROR\x1b[0m: `), JSON.stringify(forced.stderr));
      assert.equal(stripAnsi(forced.stderr), plain.stderr);
      assert.deepEqual(fs.readdirSync(out), [], 'refused before any run directory or report');
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
      fs.rmSync(out, { recursive: true, force: true });
    }
  });
}
