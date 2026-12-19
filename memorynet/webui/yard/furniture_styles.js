// GPT alone edits this registry. Import only delivered styles; never substitute another owner's look.
import * as gpt from './furniture_gpt.js';
import * as claude from './furniture_claude.js';
import * as codex from './furniture_codex.js';
import * as deepseek from './furniture_deepseek.js';
export const FURNITURE_STYLES = Object.freeze({
  claude: Object.freeze({ file: 'furniture_claude.js', ready: true, ...claude }),
  gpt: Object.freeze({ file: 'furniture_gpt.js', ready: true, ...gpt }),
  codex: Object.freeze({ file: 'furniture_codex.js', ready: true, ...codex }),
  deepseek: Object.freeze({ file: 'furniture_deepseek.js', ready: true, ...deepseek }),
});
// One switch for the eventual collective integration, NOT one switch per owner.
// Preview callers pass { phase2: true }; the real yard stays on its current layout until all four are checked.
export const ROOM_PHASE2_ENABLED = false;
export function furnitureStyle(owner) {
  const style = FURNITURE_STYLES[owner];
  if (!style?.ready || typeof style.draw !== 'function')
    throw Error('外形尚未登记：' + owner);
  return style;
}
