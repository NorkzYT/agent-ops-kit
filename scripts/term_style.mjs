// term_style.mjs — the kit's terminal colour rule for Node scripts (display only).
//
// The same rule as scripts/term_style.py and make-ui.py, decided per output
// stream: COLOR=1 forces colour, COLOR=0 turns it off; otherwise NO_COLOR (any
// non-empty value, including "0" or whitespace) or TERM=dumb turns it off;
// otherwise it is on only when the stream written to is a terminal.
//
// Colour is only ever added around existing text, so removing the escapes
// gives the plain text exactly. Machine output (JSON, files, third-party log
// bytes) must never go through a style; callers paint only human labels.
// No dependencies.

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
  const s = {on: enabled};
  for (const [name, code] of Object.entries(TOKENS)) s[name] = (text) => paint(text, code, enabled);
  return Object.freeze(s);
}
