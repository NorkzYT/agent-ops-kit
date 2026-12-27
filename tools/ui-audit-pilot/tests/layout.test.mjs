import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { mkTmp } from '../scripts/lib/paths.mjs';
import { isolatedHome, runDirs, runScript } from './helpers.mjs';

const HEAD = '<!doctype html><html lang="en"><head><title>Page</title><meta name="viewport" content="width=device-width"><style>body{margin:0}</style></head>';

// Runs the check on a throwaway site and returns its exit code, output and reports by page.
function check(files, pages = ['index.html']) {
  const [root, out, home] = [mkTmp('layout-site'), mkTmp('layout-out'), isolatedHome()];
  try {
    for (const [name, html] of Object.entries(files)) {
      fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
      fs.writeFileSync(path.join(root, name), html);
    }
    const r = runScript('run-layout.mjs', ['--project', root, '--out', out, ...pages.flatMap((p) => ['--page-path', p])], { HOME: home });
    const reports = runDirs(out).flatMap((d) => fs.readdirSync(d).map((f) => JSON.parse(fs.readFileSync(path.join(d, f), 'utf8'))));
    return { ...r, reports: Object.fromEntries(reports.map((p) => [p.path, p.faults])) };
  } finally { for (const d of [root, out, home]) fs.rmSync(d, { recursive: true, force: true }); }
}

test('the outermost element that is too wide is named at each width', () => {
  const r = check({ 'index.html': `${HEAD}<body><main id="shop"><p>Fine</p><div class="offer big x" style="width:360px"><p>Inside</p></div>
    <div style="overflow-x:auto"><table style="width:900px"><tr><td>Scrolls</td></tr></table></div></main></body></html>` });
  assert.equal(r.code, 2, r.stderr);
  assert.deepEqual(r.reports['index.html'].map((f) => [f.width, f.element]), [[320, '#shop > div.offer.big']]);
  assert.match(r.stdout, /320 px: #shop > div\.offer\.big reaches 360 px on a 320 px screen/);
});

test('text that leaves its box is found, and so is a missing viewport', () => {
  const r = check({ 'index.html': `${HEAD}<body><h1>${'W'.repeat(80)}</h1></body></html>`, 'old.html': '<!doctype html><title>Old</title><p>Hello</p>' }, ['index.html', 'old.html']);
  assert.equal(r.code, 2, r.stderr);
  assert.deepEqual(r.reports['index.html'].map((f) => [f.width, f.element]), [[320, 'h1'], [390, 'h1']]);
  assert.deepEqual(r.reports['old.html'].map((f) => f.kind), ['viewport', 'viewport']);
});

test('dead internal links are found, living and outside ones are not', () => {
  const links = ['docs/', '/docs', 'about', 'about.html?x=1#team', 'file.pdf', '#here', '#', 'https://example.org/gone', 'mailto:a@example.org',
    'gone.html', '/docs/gone', '#nowhere', '../../etc/passwd'];
  const r = check({
    'index.html': `${HEAD}<body><h2 id="here">Here</h2>${links.map((l) => `<p><a href="${l}">x</a></p>`).join('')}</body></html>`,
    'docs/index.html': 'x', 'about.html': 'x', 'file.pdf': 'x',
  });
  assert.equal(r.code, 2, r.stderr);
  assert.deepEqual(r.reports['index.html'].map((f) => f.href), ['gone.html', '/docs/gone', '#nowhere', '../../etc/passwd']);
});

test('a clean page exits 0 and a refused project exits 1', () => {
  const r = check({ 'index.html': `${HEAD}<body><p>Hello</p><nav style="position:fixed;left:100%;width:200px">Menu</nav></body></html>` });
  assert.equal(r.code, 0, r.stdout + r.stderr);
  assert.deepEqual(r.reports['index.html'], []);
  assert.equal(runScript('run-layout.mjs', []).code, 1);
  assert.equal(runScript('run-layout.mjs', ['--project', '/etc']).code, 1);
});
