// Terminal colour for this pilot's own human status lines (display only).
//
// Self-contained copy of the kit rule (scripts/term_style.py), because this
// pilot is a standalone npm workspace that must not import from outside its
// directory. Decided per output stream: COLOR=1 forces colour, COLOR=0 turns
// it off; otherwise NO_COLOR (any non-empty value) or TERM=dumb turns it off;
// otherwise colour is on only when that stream is a terminal.
//
// Colour is only ever added around existing text, so removing the escapes
// gives the plain text exactly. Report files, JSON, and tool output passed
// through from a child process must never go through a style.

export const RESET = '\x1b[0m';
const BOLD = '1', DIM = '2', RED = '31', GREEN = '32', YELLOW = '33', CYAN = '36';

// Semantic tokens: one code per meaning, identical to term_style.py TOKENS.
export const TOKENS = Object.freeze({
  step: `${BOLD};${CYAN}`,
  ok: GREEN,
  warn: YELLOW,
  fail: `${BOLD};${RED}`,
  hint: DIM,
  head: BOLD,
});

export function wantColor(stream, env = process.env) {
  const forced = env.COLOR ?? '';
  if (forced === '0' || forced === '1') return forced === '1';
  if (env.NO_COLOR || (env.TERM ?? '') === 'dumb') return false;
  return stream?.isTTY === true;
}

export function paint(text, code, on) {
  return on && text ? `\x1b[${code}m${text}${RESET}` : text;
}

/** Painter bound to one stream's colour decision: s.ok('text'), s.warn(...), ... */
export function style(stream, env = process.env, on = undefined) {
  const enabled = on ?? wantColor(stream, env);
  const s = { on: enabled };
  for (const [name, code] of Object.entries(TOKENS)) s[name] = (text) => paint(text, code, enabled);
  return Object.freeze(s);
}

// SGR escapes only (all this module emits); used by tests and callers that
// need the plain text back.
export const stripAnsi = (text) => String(text).replace(/\x1b\[[0-9;]*m/g, '');
