#!/usr/bin/env node
// Open your own static pages at phone width, name what is too wide and find dead internal links.
//   node scripts/run-layout.mjs --project /abs/site [--page-path index.html ...] [--out dir]
// Needs Node and Chrome only, no installed package. Writes layout-<page>.json into a new run directory (lib/output.mjs).
// Exit: 0 no fault, 2 faults found, 1 scan error.
import fs from 'node:fs';
import path from 'node:path';
import { parseArgs } from 'node:util';
import { connect, launchChrome, pageTarget } from './lib/chrome.mjs';
import { runDirFor, within, writeNew } from './lib/output.mjs';
import { PROJECT_OPTIONS, projectArgs, projectTarget } from './lib/project.mjs';
import { startServer } from './lib/server.mjs';
import { layoutLines, scanErrorLine } from './lib/status.mjs';
import { assertLoopbackTarget } from './lib/target.mjs';
import { style } from './lib/term-style.mjs';

export const WIDTHS = [320, 390];

// Runs in the page. Names the outermost element that leaves the screen, or the one whose text does.
async function measure(limit) {
  await document.fonts.ready;
  await new Promise((done) => { requestAnimationFrame(() => requestAnimationFrame(done)); });
  const root = document.documentElement;
  const screen = root.clientWidth;
  const name = (el) => {
    const parts = [];
    for (let e = el; e && e !== document.body && parts.length < 4; e = e.parentElement) {
      parts.unshift(e.id ? `#${e.id}` : [e.localName, ...[...e.classList].slice(0, 2)].join('.'));
      if (e.id) break;
    }
    return parts.join(' > ') || 'body';
  };
  // A box that scrolls or cuts its own content keeps the page narrow.
  const held = (el) => {
    for (let e = el.parentElement; e && e !== document.body && e !== root; e = e.parentElement) {
      if (getComputedStyle(e).overflowX !== 'visible') return true;
    }
    return false;
  };
  const right = (el) => {
    let edge = el.getBoundingClientRect().right;
    if (getComputedStyle(el).overflowX !== 'visible') return edge;
    for (const node of el.childNodes) {
      if (node.nodeType !== Node.TEXT_NODE || !node.data.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      edge = Math.max(edge, range.getBoundingClientRect().right);
    }
    return edge;
  };
  const wide = [];
  if (root.scrollWidth > screen) {
    for (const el of document.body.querySelectorAll('*')) {
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height || right(el) <= screen + 1 || wide.some((w) => w.el.contains(el))) continue;
      if (getComputedStyle(el).position !== 'fixed' && !held(el)) wide.push({ el, element: name(el), right: Math.round(right(el)) });
    }
    if (!wide.length) wide.push({ el: root, element: 'the page itself', right: root.scrollWidth });
  }
  const links = [...document.querySelectorAll('a[href]')].map((a) => {
    const url = new URL(a.href, location.href);
    const here = url.origin === location.origin && url.pathname === location.pathname;
    const id = decodeURIComponent(url.hash.slice(1));
    const target = !here || !id || id === 'top' || id.startsWith('/') || !!document.getElementById(id) || document.getElementsByName(id).length > 0;
    return { href: a.getAttribute('href'), pathname: url.origin === location.origin ? url.pathname : null, target };
  });
  return { screen, wide: wide.slice(0, limit).map(({ element, right: edge }) => ({ element, right: edge })), links };
}

/** Whether a static host would find this path: the file, the folder's index.html or the name without .html. */
export function served(root, pathname) {
  let rel;
  try { rel = decodeURIComponent(pathname); } catch { return false; }
  return [rel, `${rel}.html`, `${rel}/index.html`].some((candidate) => {
    try {
      const real = fs.realpathSync(path.join(root, candidate));
      return within(real, root) && fs.statSync(real).isFile();
    } catch { return false; }
  });
}

export async function checkPage(page, { chrome, allowed, root }) {
  const url = assertLoopbackTarget(page.url, allowed);
  const cdp = await connect((await pageTarget(chrome.port)).webSocketDebuggerUrl);
  const faults = [];
  const dead = new Set();
  try {
    await cdp.send('Page.enable');
    for (const width of WIDTHS) {
      await cdp.send('Emulation.setDeviceMetricsOverride', { width, height: 800, deviceScaleFactor: 1, mobile: true });
      // A busy computer can need long, and both are awaited together so that a timeout is reported as a scan error.
      const [nav] = await Promise.all([cdp.send('Page.navigate', { url }), cdp.waitFor('Page.loadEventFired', 45000)]);
      if (nav.errorText) throw new Error(`navigation failed: ${nav.errorText}`);
      const res = await cdp.send('Runtime.evaluate', { expression: `(${measure})(10)`, awaitPromise: true, returnByValue: true });
      if (res.exceptionDetails) throw new Error(`measuring failed: ${res.exceptionDetails.exception?.description || res.exceptionDetails.text}`);
      const { screen, wide, links } = res.result.value;
      if (screen > width) faults.push({ kind: 'viewport', width, text: `a phone shows the page ${screen} px wide, check <meta name="viewport">` });
      for (const w of wide) faults.push({ kind: 'too-wide', width, element: w.element, text: `${w.element} reaches ${w.right} px on a ${screen} px screen` });
      for (const link of links) {
        if (link.pathname !== null && !(link.target && served(root, link.pathname))) dead.add(link.href);
      }
    }
  } finally {
    cdp.close();
  }
  for (const href of dead) faults.push({ kind: 'dead-link', href, text: `dead link ${href}` });
  return { tool: 'layout', page: page.name, path: page.rel, widths: WIDTHS, faults };
}

async function main() {
  const { values } = parseArgs({ options: { out: { type: 'string' }, ...PROJECT_OPTIONS } });
  const project = projectArgs(values);
  if (!project) throw new Error('--project /absolute/path/to/static/site is required');
  const outDir = runDirFor(values, project);
  const srv = await startServer(project.root);
  let chrome;
  let count = 0;
  try {
    const { pages, allowed } = projectTarget(srv, project.pages);
    chrome = await launchChrome();
    for (const page of pages) {
      const report = await checkPage(page, { chrome, allowed, root: project.root });
      const file = path.join(outDir, `layout-${page.name}.json`);
      writeNew(file, JSON.stringify(report, null, 2));
      count += report.faults.length;
      for (const line of layoutLines(style(process.stdout), report, file)) console.log(line);
    }
  } finally {
    if (chrome) await chrome.close();
    await srv.close();
  }
  return count ? 2 : 0;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().then((c) => { process.exitCode = c; }, (e) => { console.error(scanErrorLine(style(process.stderr), 'layout', e.message)); process.exitCode = 1; });
}
